# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request

from . import audit

# Konfiguration — alles wird beim Import gelesen. Bleiben die Variablen leer, tut die
# Prüfung nichts; das ist die Voreinstellung.
KEYCLOAK_JWKS_URL = os.environ.get("KEYCLOAK_JWKS_URL") or None
KEYCLOAK_AUDIENCE = os.environ.get("KEYCLOAK_AUDIENCE") or None
KEYCLOAK_ISSUER = os.environ.get("KEYCLOAK_ISSUER") or None
KEYCLOAK_REQUIRED_SCOPE = os.environ.get("KEYCLOAK_REQUIRED_SCOPE") or None



def _config_error() -> str | None:
    """Nennt, was an einer eingeschalteten Auth fehlt.

    Ohne Audience gälte ein Token, das derselbe Anbieter für einen fremden Client
    ausgestellt hat — samt dessen Rollen. Ohne Issuer gälte bei Anbietern, die ihre
    Schlüssel über Mandanten hinweg teilen, das Token eines fremden Mandanten.
    """
    if KEYCLOAK_JWKS_URL is None:
        return None
    missing = [
        name
        for name, value in (("KEYCLOAK_AUDIENCE", KEYCLOAK_AUDIENCE), ("KEYCLOAK_ISSUER", KEYCLOAK_ISSUER))
        if value is None
    ]
    if missing:
        return f"KEYCLOAK_JWKS_URL is set, so {' and '.join(missing)} must be set as well"
    return None


# Beim Start scheitern statt mit einer halben Prüfung zu laufen.
if (_startup_error := _config_error()) is not None:
    raise RuntimeError(_startup_error)

SCOPE_READ = "pdf:read"
SCOPE_WRITE = "pdf:write"
SCOPE_ADMIN = "pdf:admin"
KNOWN_SCOPES = frozenset({SCOPE_READ, SCOPE_WRITE, SCOPE_ADMIN})


@dataclass(frozen=True)
class Principal:
    """Wer eine Anfrage stellt und was er darf.

    `subject` ist das `sub` des Tokens. Ohne eingeschaltete Auth gibt es keine Identität:
    `subject` ist dann `None`, und der Aufrufer darf alles — so wie vor der Auth.
    """

    subject: str | None
    scopes: frozenset[str]

    @property
    def is_admin(self) -> bool:
        return SCOPE_ADMIN in self.scopes

    def has(self, scope: str) -> bool:
        return self.is_admin or scope in self.scopes

    def may_access(self, owner: str | None) -> bool:
        """Eigene Jobs, für Admins alle. Ein Job ohne Eigentümer gehört nur den Admins."""
        if self.is_admin:
            return True
        return owner is not None and owner == self.subject


ANONYMOUS = Principal(subject=None, scopes=frozenset({SCOPE_ADMIN}))


# Wird erst bei Bedarf angelegt, damit PyJWT ohne das Extra [auth] nicht importiert
# wird. Die Tests ersetzen den Wert per monkeypatch durch eine Attrappe.
_jwks_client: Any = None


def _signing_key(token: str) -> Any:
    global _jwks_client
    if _jwks_client is None:
        if KEYCLOAK_JWKS_URL is None:  # pragma: no cover — weiter oben abgefangen
            raise RuntimeError("KEYCLOAK_JWKS_URL is not configured")
        from jwt import PyJWKClient  # pyjwt[crypto]; kommt über die Extras [auth]/[dev]
        _jwks_client = PyJWKClient(KEYCLOAK_JWKS_URL)
    return _jwks_client.get_signing_key_from_jwt(token).key


def _verify_token(token: str) -> dict[str, Any]:
    import jwt  # lokaler Import, damit das Modul auch ohne [auth] lädt
    options = {
        "verify_aud": True,
        "verify_iss": True,
        # PyJWT prüft `exp` nur, wenn es da ist. Ein Token ohne Ablauf gälte sonst für
        # immer; ohne `sub` gäbe es keinen Eigentümer für die Jobs.
        "require": ["exp", "sub"],
    }
    try:
        claims = jwt.decode(
            token,
            _signing_key(token),
            algorithms=["RS256"],
            audience=KEYCLOAK_AUDIENCE,
            issuer=KEYCLOAK_ISSUER,
            options=options,
        )
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=401,
            detail=f"invalid token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.PyJWKClientConnectionError as exc:
        # Ohne den Text der Ausnahme: Er nennt die JWKS-Adresse, und die geht einen
        # unangemeldeten Aufrufer nichts an.
        raise HTTPException(status_code=503, detail="identity provider unreachable") from exc
    except jwt.PyJWTError as exc:
        # Bleibt der JWKS-Client: unbekanntes `kid`, kein brauchbarer Schlüssel.
        raise HTTPException(
            status_code=401,
            detail="invalid token: no matching signing key",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        raise HTTPException(
            status_code=401,
            detail="invalid token: empty subject",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if KEYCLOAK_REQUIRED_SCOPE is not None:
        if KEYCLOAK_REQUIRED_SCOPE not in _words(claims.get("scope")):
            raise HTTPException(status_code=403, detail="insufficient scope")
    return claims


def _words(value: Any) -> list[str]:
    """Liest eine Rechteliste, gleich ob als Leerzeichen-Kette oder als JSON-Liste."""
    if isinstance(value, str):
        return value.split()
    if isinstance(value, Iterable) and not isinstance(value, (bytes, dict)):
        return [item for item in value if isinstance(item, str)]
    return []


def _roles(container: Any) -> list[str]:
    return _words(container.get("roles")) if isinstance(container, dict) else []


def _granted_scopes(claims: dict[str, Any]) -> frozenset[str]:
    """Sammelt die drei bekannten Rechte aus den üblichen Claims.

    `scope`/`scp` sind OAuth-Scopes, `roles` und `realm_access.roles` Rollen (Entra,
    Keycloak). Client-Rollen zählen nur für den eigenen Client (`KEYCLOAK_AUDIENCE`): Eine
    gleichnamige Rolle an einem fremden Client darf hier nichts freischalten.
    """
    found: list[str] = []
    found += _words(claims.get("scope"))
    found += _words(claims.get("scp"))
    found += _words(claims.get("roles"))
    found += _roles(claims.get("realm_access"))
    resource_access = claims.get("resource_access")
    if KEYCLOAK_AUDIENCE is not None and isinstance(resource_access, dict):
        found += _roles(resource_access.get(KEYCLOAK_AUDIENCE))
    return frozenset(found) & KNOWN_SCOPES


def _client_of(request: Request) -> str | None:
    return request.client.host if request.client else None


async def require_auth(request: Request) -> Principal:
    """Auth-Naht — ohne KEYCLOAK_JWKS_URL wirkungslos, mit ihr eine OIDC-Prüfung.

    Erwartet `Authorization: Bearer <token>` an jeder geschützten Anfrage und gibt den
    Aufrufer mit seinen Rechten zurück. Andere Identity-Provider lassen sich anschließen,
    indem JWKS, Audience und Issuer auf deren Werte gesetzt werden; Keycloak steht nur im
    Namen.
    """
    if KEYCLOAK_JWKS_URL is None:
        return ANONYMOUS
    if _config_error() is not None:
        # Der Start fängt das ab; hier bleibt die Tür auch dann zu, wenn die Konstanten
        # später verändert wurden.
        raise HTTPException(status_code=503, detail="authentication is misconfigured")
    try:
        auth_header = request.headers.get("authorization")
        if not auth_header or not auth_header.lower().startswith("bearer "):
            raise HTTPException(
                status_code=401,
                detail="missing bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        token = auth_header.split(None, 1)[1].strip()
        claims = _verify_token(token)
    except HTTPException as exc:
        # Nur der Grund, nie das Token: Die Prüfspur darf keine Zugangsdaten enthalten.
        audit.record(
            "auth.rejected",
            subject=None,
            client=_client_of(request),
            outcome="denied",
            status=exc.status_code,
            reason=str(exc.detail),
            method=request.method,
            path=audit.safe_path(request.url.path),
        )
        raise
    return Principal(subject=claims["sub"], scopes=_granted_scopes(claims))


def require_scope(scope: str) -> Callable[[Request], Awaitable[Principal]]:
    """Abhängigkeit für eine Route: angemeldet und mit dem Recht `scope` (oder Admin)."""

    async def dependency(request: Request) -> Principal:
        principal = await require_auth(request)
        if not principal.has(scope):
            audit.record(
                "access.denied",
                subject=principal.subject,
                client=_client_of(request),
                outcome="denied",
                required=scope,
                method=request.method,
                path=audit.safe_path(request.url.path),
            )
            raise HTTPException(status_code=403, detail=f"missing permission: {scope}")
        return principal

    return dependency
