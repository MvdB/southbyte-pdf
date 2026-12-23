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


def _principal_client(auth_module) -> TestClient:
    app = FastAPI()

    @app.get("/whoami")
    async def whoami(principal: Any = Depends(auth_module.require_auth)) -> dict[str, Any]:
        return {"subject": principal.subject, "scopes": sorted(principal.scopes)}

    return TestClient(app)


def _whoami(monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes], **claims: Any) -> Any:
    private_key, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem)
    token = _mint(private_key, **claims)
    return _principal_client(auth_module).get("/whoami", headers={"Authorization": f"Bearer {token}"})


def test_noop_principal_may_do_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    from southbyte_pdf.web import auth as auth_module
    monkeypatch.setattr(auth_module, "KEYCLOAK_JWKS_URL", None)
    body = _principal_client(auth_module).get("/whoami").json()
    assert body == {"subject": None, "scopes": ["pdf:admin"]}


def test_principal_carries_subject_and_scopes(
    monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]
) -> None:
    body = _whoami(monkeypatch, rsa_keypair, scope="openid pdf:read pdf:write profile").json()
    assert body == {"subject": "user@example.com", "scopes": ["pdf:read", "pdf:write"]}


@pytest.mark.parametrize(
    "claims",
    [
        {"scope": "", "scp": "pdf:write"},
        {"scope": "", "scp": ["pdf:write"]},
        {"scope": "", "roles": ["pdf:write"]},
        {"scope": "", "realm_access": {"roles": ["pdf:write"]}},
        {"scope": "", "resource_access": {"southbyte-pdf": {"roles": ["pdf:write"]}}},
    ],
)
def test_scopes_are_read_from_the_usual_claims(
    monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes], claims: dict[str, Any]
) -> None:
    assert _whoami(monkeypatch, rsa_keypair, **claims).json()["scopes"] == ["pdf:write"]


@pytest.mark.parametrize(
    "claims",
    [
        # Eine gleichnamige Rolle an einem fremden Client schaltet hier nichts frei.
        {"scope": "", "resource_access": {"fremder-dienst": {"roles": ["pdf:admin"]}}},
        # Verformte Claims ergeben keine Rechte und keinen Absturz.
        {"scope": "", "roles": "pdf:admin-leser"},
        {"scope": "", "roles": {"pdf:admin": True}},
        {"scope": "", "realm_access": ["pdf:admin"]},
        {"scope": "", "resource_access": "pdf:admin"},
        {"scope": "", "scp": 7},
        {"scope": "pdf:adminx xpdf:admin PDF:ADMIN"},
    ],
)
def test_claims_that_grant_nothing(
    monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes], claims: dict[str, Any]
) -> None:
    r = _whoami(monkeypatch, rsa_keypair, **claims)
    assert r.status_code == 200, r.text
    assert r.json()["scopes"] == []


@pytest.mark.parametrize(
    ("audience", "issuer", "named"),
    [
        (None, "https://kc.example/realms/test", ["KEYCLOAK_AUDIENCE"]),
        ("southbyte-pdf", None, ["KEYCLOAK_ISSUER"]),
        (None, None, ["KEYCLOAK_AUDIENCE", "KEYCLOAK_ISSUER"]),
    ],
)
def test_auth_without_audience_or_issuer_stays_closed(
    monkeypatch: pytest.MonkeyPatch,
    rsa_keypair: tuple[Any, bytes],
    audience: str | None,
    issuer: str | None,
    named: list[str],
) -> None:
    # Ein Token desselben Anbieters für einen fremden Client darf hier nicht gelten —
    # auch dann nicht, wenn es die Admin-Rolle trägt.
    private_key, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem, audience=audience, issuer=issuer)
    error = auth_module._config_error()
    assert error is not None and all(name in error for name in named)
    token = _mint(private_key, aud="fremder-dienst", scope="pdf:admin")
    r = _client_with(auth_module).get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 503
    assert r.json()["detail"] == "authentication is misconfigured"


@pytest.mark.parametrize(
    ("extra_env", "starts"),
    [
        ({}, True),
        ({"KEYCLOAK_JWKS_URL": "http://jwks.invalid/certs"}, False),
        ({"KEYCLOAK_JWKS_URL": "http://jwks.invalid/certs", "KEYCLOAK_AUDIENCE": "a"}, False),
        (
            {
                "KEYCLOAK_JWKS_URL": "http://jwks.invalid/certs",
                "KEYCLOAK_AUDIENCE": "a",
                "KEYCLOAK_ISSUER": "https://idp.invalid",
            },
            True,
        ),
    ],
)
def test_service_refuses_to_start_with_half_configured_auth(extra_env: dict[str, str], starts: bool) -> None:
    import os
    import subprocess
    import sys
    from pathlib import Path

    env = {k: v for k, v in os.environ.items() if not k.startswith("KEYCLOAK_")}
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env.update(extra_env)
    done = subprocess.run(
        [sys.executable, "-c", "import southbyte_pdf.web.auth"], env=env, capture_output=True, text=True
    )
    assert (done.returncode == 0) is starts, done.stderr
    if not starts:
        assert "must be set as well" in done.stderr


def _mint_raw(private_key: Any, claims: dict[str, Any]) -> str:
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(claims, private_pem, algorithm="RS256")


@pytest.mark.parametrize("missing", ["exp", "sub"])
def test_token_without_expiry_or_subject_rejected(
    monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes], missing: str
) -> None:
    private_key, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem)
    claims = {
        "aud": "southbyte-pdf",
        "iss": "https://kc.example/realms/test",
        "sub": "user@example.com",
        "scope": "pdf:admin",
        "exp": int(time.time()) + 60,
    }
    del claims[missing]
    r = _client_with(auth_module).get(
        "/protected", headers={"Authorization": f"Bearer {_mint_raw(private_key, claims)}"}
    )
    assert r.status_code == 401
    assert missing in r.json()["detail"]


def test_blank_subject_rejected(monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]) -> None:
    r = _whoami(monkeypatch, rsa_keypair, sub="  ")
    assert r.status_code == 401


def test_token_signed_with_another_key_rejected(
    monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]
) -> None:
    _, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem)
    foreign_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = _mint(foreign_key, scope="pdf:admin")
    r = _client_with(auth_module).get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


@pytest.mark.parametrize("algorithm", ["none", "HS256"])
def test_other_algorithms_rejected(
    monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes], algorithm: str
) -> None:
    # HS256 mit dem öffentlichen Schlüssel als Geheimnis ist die klassische Verwechslung;
    # PyJWT weigert sich, damit zu signieren, deshalb entsteht das Token von Hand.
    import base64
    import hashlib
    import hmac
    import json

    _, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem)

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    claims = {
        "aud": "southbyte-pdf",
        "iss": "https://kc.example/realms/test",
        "sub": "angreifer",
        "scope": "pdf:admin",
        "exp": int(time.time()) + 60,
    }
    signing_input = f"{b64(json.dumps({'alg': algorithm, 'typ': 'JWT'}).encode())}.{b64(json.dumps(claims).encode())}"
    signature = b"" if algorithm == "none" else hmac.new(public_pem, signing_input.encode(), hashlib.sha256).digest()
    token = f"{signing_input}.{b64(signature)}"
    r = _client_with(auth_module).get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_jwks_failures_do_not_leak_the_jwks_address(
    monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]
) -> None:
    private_key, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem)
    token = _mint(private_key)

    def failing(error: Exception) -> Any:
        class _Client:
            def get_signing_key_from_jwt(self, _token: str) -> Any:
                raise error
        return _Client()

    client = _client_with(auth_module)
    address = "http://fake-jwks.invalid/certs"

    monkeypatch.setattr(
        auth_module, "_jwks_client", failing(jwt.PyJWKClientConnectionError(f"Fail to fetch data from {address}"))
    )
    r = client.get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 503
    assert address not in r.text

    monkeypatch.setattr(auth_module, "_jwks_client", failing(jwt.PyJWKClientError(f"no kid at {address}")))
    r = client.get("/protected", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    assert address not in r.text


def test_require_scope_checks_the_permission(
    monkeypatch: pytest.MonkeyPatch, rsa_keypair: tuple[Any, bytes]
) -> None:
    private_key, public_pem = rsa_keypair
    auth_module = _configured_auth_module(monkeypatch, public_pem)
    app = FastAPI()

    @app.get("/write")
    async def write(_: Any = Depends(auth_module.require_scope("pdf:write"))) -> dict[str, str]:
        return {"ok": "yes"}

    client = TestClient(app)

    def status(scope: str) -> int:
        token = _mint(private_key, scope=scope)
        return client.get("/write", headers={"Authorization": f"Bearer {token}"}).status_code

    assert status("pdf:read") == 403
    assert status("pdf:write") == 200
    assert status("pdf:admin") == 200
