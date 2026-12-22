# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def rsa_keypair() -> tuple[Any, bytes]:
    """Erzeugt ein einmaliges RSA-Schlüsselpaar; gibt (privates Schlüsselobjekt, öffentliches PEM) zurück."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_key, public_pem


def _mint(private_key: Any, **overrides: Any) -> str:
    claims: dict[str, Any] = {
        "aud": "southbyte-pdf",
        "iss": "https://kc.example/realms/test",
        "sub": "user@example.com",
        "scope": "pdf:read",
        "exp": int(time.time()) + 60,
        "iat": int(time.time()),
    }
    claims.update(overrides)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(claims, private_pem, algorithm="RS256")


def _configured_auth_module(
    monkeypatch: pytest.MonkeyPatch,
    public_pem: bytes,
    *,
    audience: str | None = "southbyte-pdf",
    issuer: str | None = "https://kc.example/realms/test",
    required_scope: str | None = None,
):
    # Die Modulkonstanten direkt patchen — monkeypatch.setattr nimmt das beim Abbau des
    # Tests zurück, importlib.reload() täte das NICHT. Liegengebliebener Modulzustand
    # hat test_web_api schon einmal gebrochen.
    from southbyte_pdf.web import auth as auth_module
    monkeypatch.setattr(auth_module, "KEYCLOAK_JWKS_URL", "http://fake-jwks.invalid/certs")
    monkeypatch.setattr(auth_module, "KEYCLOAK_AUDIENCE", audience)
    monkeypatch.setattr(auth_module, "KEYCLOAK_ISSUER", issuer)
    monkeypatch.setattr(auth_module, "KEYCLOAK_REQUIRED_SCOPE", required_scope)

    class _FakeKey:
        def __init__(self, key: bytes) -> None:
            self.key = key

    class _FakeJWKSClient:
        def get_signing_key_from_jwt(self, _token: str) -> _FakeKey:
            return _FakeKey(public_pem)

    monkeypatch.setattr(auth_module, "_jwks_client", _FakeJWKSClient())
    return auth_module


def _client_with(auth_module) -> TestClient:
    app = FastAPI()

    @app.get("/protected")
    async def protected(_: None = Depends(auth_module.require_auth)) -> dict[str, str]:
        return {"ok": "yes"}

    return TestClient(app)


def test_noop_when_jwks_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    from southbyte_pdf.web import auth as auth_module
    monkeypatch.setattr(auth_module, "KEYCLOAK_JWKS_URL", None)
    client = _client_with(auth_module)
    # Ohne konfigurierte Auth ist kein Header nötig.
    r = client.get("/protected")
    assert r.status_code == 200


def test_valid_token_accepted(monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]) -> None:
    private_key, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem)
    client = _client_with(auth_module)
    token = _mint(private_key)
    r = client.get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200


def test_missing_header_rejected(monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]) -> None:
    _, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem)
    client = _client_with(auth_module)
    r = client.get("/protected")
    assert r.status_code == 401
    assert r.json()["detail"] == "missing bearer token"


def test_wrong_audience_rejected(monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]) -> None:
    private_key, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem, audience="southbyte-pdf")
    client = _client_with(auth_module)
    token = _mint(private_key, aud="something-else")
    r = client.get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    assert "invalid token" in r.json()["detail"]


def test_expired_token_rejected(monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]) -> None:
    private_key, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem)
    client = _client_with(auth_module)
    token = _mint(private_key, exp=int(time.time()) - 10)
    r = client.get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_required_scope_enforced(monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]) -> None:
    private_key, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem, required_scope="pdf:admin")
    client = _client_with(auth_module)
    # Das Token trägt "pdf:read", verlangt wird "pdf:admin"
    token = _mint(private_key)
    r = client.get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403
    assert r.json()["detail"] == "insufficient scope"


def test_required_scope_satisfied(monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]) -> None:
    private_key, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem, required_scope="pdf:read")
    client = _client_with(auth_module)
    token = _mint(private_key)
    r = client.get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
