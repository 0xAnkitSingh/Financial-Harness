"""JWT/Bearer authentication, API-key verification, and RBAC principal context."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Role(StrEnum):
    VIEWER = "viewer"
    ANALYST = "analyst"
    RISK_APPROVER = "risk_approver"
    ADMIN = "admin"


_ROLE_RANK: dict[Role, int] = {
    Role.VIEWER: 1,
    Role.ANALYST: 2,
    Role.RISK_APPROVER: 3,
    Role.ADMIN: 4,
}


class AuthenticationError(PermissionError):
    """Raised when credentials are missing, malformed, expired, or invalid."""


class AuthorizationError(PermissionError):
    """Raised when an authenticated principal lacks the required RBAC role."""


class PrincipalContext(BaseModel):
    """Authenticated caller identity propagated to gateway, ledger, and audit logs."""

    model_config = ConfigDict(frozen=True)

    principal: str
    tenant_id: str = "default"
    role: Role

    def has_at_least(self, required: Role) -> bool:
        return _ROLE_RANK[self.role] >= _ROLE_RANK[required]


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


class AuthTokenManager:
    """Issues and validates HMAC-SHA256 JWTs and scoped service API keys."""

    def __init__(
        self,
        *,
        jwt_secret: str,
        api_keys: dict[str, PrincipalContext] | None = None,
    ) -> None:
        if len(jwt_secret) < 16:
            raise ValueError("jwt_secret must be at least 16 characters.")
        self._secret = jwt_secret.encode("utf-8")
        self._api_keys: dict[str, PrincipalContext] = dict(api_keys or {})

    def register_api_key(self, raw_key: str, context: PrincipalContext) -> None:
        self._api_keys[raw_key] = context

    def issue_jwt(
        self,
        context: PrincipalContext,
        *,
        ttl_seconds: int = 3600,
        now: datetime | None = None,
    ) -> str:
        """Issue an HS256 JWT carrying principal, tenant_id, and role claims."""
        current = (now or datetime.now(UTC)).astimezone(UTC)
        exp = current + timedelta(seconds=ttl_seconds)
        header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
        payload = _b64url_encode(
            json.dumps(
                {
                    "sub": context.principal,
                    "tenant_id": context.tenant_id,
                    "role": context.role.value,
                    "iat": int(current.timestamp()),
                    "exp": int(exp.timestamp()),
                },
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        )
        signing_input = f"{header}.{payload}".encode("ascii")
        sig = _b64url_encode(hmac.new(self._secret, signing_input, hashlib.sha256).digest())
        return f"{header}.{payload}.{sig}"

    def authenticate_bearer(
        self,
        token: str,
        *,
        now: datetime | None = None,
    ) -> PrincipalContext:
        """Validate an HS256 Bearer JWT and return the authenticated PrincipalContext."""
        parts = token.split(".")
        if len(parts) != 3:
            raise AuthenticationError("Malformed Bearer token.")

        header_b64, payload_b64, sig_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = _b64url_encode(
            hmac.new(self._secret, signing_input, hashlib.sha256).digest()
        )
        if not hmac.compare_digest(expected_sig, sig_b64):
            raise AuthenticationError("Invalid Bearer token signature.")

        try:
            claims = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except Exception as exc:
            raise AuthenticationError("Invalid Bearer token payload.") from exc

        current_ts = int((now or datetime.now(UTC)).astimezone(UTC).timestamp())
        if int(claims.get("exp", 0)) < current_ts:
            raise AuthenticationError("Bearer token has expired.")

        return PrincipalContext(
            principal=str(claims["sub"]),
            tenant_id=str(claims.get("tenant_id", "default")),
            role=Role(claims["role"]),
        )

    def authenticate_api_key(self, api_key: str) -> PrincipalContext:
        """Authenticate an explicit service API key using constant-time lookup."""
        for candidate, ctx in self._api_keys.items():
            if hmac.compare_digest(candidate, api_key):
                return ctx
        raise AuthenticationError("Invalid API key.")
