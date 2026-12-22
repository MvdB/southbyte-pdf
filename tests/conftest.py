# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def web_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """TestClient mit eigenen INPUT-/OUTPUT-Verzeichnissen und wirkungslosem convert und enrich."""
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    out_dir.mkdir()

    # Vorsorglich: die Auth-Naht auf "wirkungslos" zwingen, gleich was frühere Tests der
    # Sitzung (vor allem test_auth) mit dem Modul gemacht haben. In CI blieb einmal das
    # modulweite KEYCLOAK_JWKS_URL aus test_auth zwischen den Testmodulen stehen, und die
    # Anfragen aus test_web_api bekamen 401.
    from southbyte_pdf.web import auth as auth_module
    monkeypatch.setattr(auth_module, "KEYCLOAK_JWKS_URL", None)
    monkeypatch.setattr(auth_module, "KEYCLOAK_AUDIENCE", None)
    monkeypatch.setattr(auth_module, "KEYCLOAK_ISSUER", None)
    monkeypatch.setattr(auth_module, "KEYCLOAK_REQUIRED_SCOPE", None)

    # Umgebung vor dem Import setzen, damit die Modulkonstanten sie übernehmen.
    monkeypatch.setenv("INPUT_DIR", str(in_dir))
    monkeypatch.setenv("OUTPUT_DIR", str(out_dir))

    # Mit der neuen Umgebung per importlib neu laden.
    import importlib
    import southbyte_pdf.web.app as app_module
    importlib.reload(app_module)

    # convert (Java) und enrich (LLM) ersetzen, damit kein Test eine fremde Laufzeit
    # anspricht. Die Aufrufe werden für die Prüfungen mitgeschrieben.
    call_log: dict[str, list] = {"convert": [], "enrich": []}

    def fake_convert(inputs, output, opts):
        call_log["convert"].append((list(inputs), Path(output), opts))
        Path(output).mkdir(parents=True, exist_ok=True)
        # Die Hauptausgabe von opendataloader nachbilden — das Enrichment setzt darauf auf.
        (Path(output) / "fake.json").write_text('{"kids": []}', encoding="utf-8")

    def fake_enrich(json_path, opts, config=None):
        call_log["enrich"].append((Path(json_path), opts))
        return Path(json_path)

    monkeypatch.setattr(app_module, "convert", fake_convert)
    # `enrich_document` wird erst in `_run_job` importiert. Der Patch muss deshalb das
    # Pipeline-Modul selbst treffen — dort bindet `from ..enrich.pipeline import enrich
    # as enrich_document` zur Aufrufzeit.
    import southbyte_pdf.enrich.pipeline as _pipeline
    monkeypatch.setattr(_pipeline, "enrich", fake_enrich)

    client = TestClient(app_module.app)
    client.input_dir = in_dir  # type: ignore[attr-defined]
    client.output_dir = out_dir  # type: ignore[attr-defined]
    client.call_log = call_log  # type: ignore[attr-defined]
    return client


@pytest.fixture(scope="session")
def signing_keys() -> tuple[bytes, bytes]:
    """Ein RSA-Schlüsselpaar für die ganze Sitzung als (privates PEM, öffentliches PEM)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


@pytest.fixture
def bearer(
    web_client: TestClient, monkeypatch: pytest.MonkeyPatch, signing_keys: tuple[bytes, bytes]
) -> Callable[..., dict[str, str]]:
    """Schaltet die Auth für `web_client` ein und stellt Kopfzeilen mit Token aus.

    `bearer("anna", "pdf:read")` ergibt die Kopfzeile für die Nutzerin anna mit diesem
    Scope; weitere Claims kommen als Schlüsselwortargumente und überschreiben die Vorgaben.
    """
    import jwt

    from southbyte_pdf.web import auth as auth_module

    private_pem, public_pem = signing_keys

    class _Key:
        key = public_pem

    class _JWKSClient:
        def get_signing_key_from_jwt(self, _token: str) -> _Key:
            return _Key()

    monkeypatch.setattr(auth_module, "KEYCLOAK_JWKS_URL", "http://jwks.invalid/certs")
    monkeypatch.setattr(auth_module, "KEYCLOAK_AUDIENCE", "southbyte-pdf")
    monkeypatch.setattr(auth_module, "KEYCLOAK_ISSUER", "https://idp.invalid/realms/test")
    monkeypatch.setattr(auth_module, "_jwks_client", _JWKSClient())

    def make(subject: str, *scopes: str, **claims: Any) -> dict[str, str]:
        payload: dict[str, Any] = {
            "aud": "southbyte-pdf",
            "iss": "https://idp.invalid/realms/test",
            "sub": subject,
            "scope": " ".join(scopes),
            "exp": int(time.time()) + 60,
        }
        payload.update(claims)
        payload = {key: value for key, value in payload.items() if value is not None}
        return {"Authorization": "Bearer " + jwt.encode(payload, private_pem, algorithm="RS256")}

    return make
