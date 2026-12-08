"""Ephemeral Just-In-Time (JIT) capability token issuer and verifier."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import BaseModel, ConfigDict


class CapabilityError(PermissionError):
    """Raised when a JIT capability token is missing, invalid, expired, or revoked."""


class JITCapabilityToken(BaseModel):
    """Short-lived, single-tool capability grant."""

    model_config = ConfigDict(frozen=True)

    token_id: str
    run_id: str
    tool_name: str
    scope: str
    expires_at: datetime
    signature: str


class JITCapabilityIssuer:
    """Issues and revokes HMAC-signed ephemeral tokens scoped to one tool invocation."""

    def __init__(self, secret: str, default_ttl_seconds: int = 30) -> None:
        if len(secret) < 16:
            raise ValueError("JIT signing secret must be at least 16 characters.")
        self._secret = secret.encode("utf-8")
        self._default_ttl = timedelta(seconds=default_ttl_seconds)
        self._revoked: set[str] = set()

    def _sign(self, token_id: str, run_id: str, tool_name: str, scope: str, exp_iso: str) -> str:
        msg = f"{token_id}:{run_id}:{tool_name}:{scope}:{exp_iso}".encode()
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()

    def issue(
        self,
        *,
        run_id: str,
        tool_name: str,
        scope: str,
        now: datetime | None = None,
    ) -> JITCapabilityToken:
        """Issue an ephemeral capability token for a single verified operation."""
        current = (now or datetime.now(UTC)).astimezone(UTC)
        expires_at = current + self._default_ttl
        token_id = uuid4().hex
        signature = self._sign(token_id, run_id, tool_name, scope, expires_at.isoformat())
        return JITCapabilityToken(
            token_id=token_id,
            run_id=run_id,
            tool_name=tool_name,
            scope=scope,
            expires_at=expires_at,
            signature=signature,
        )

    def verify(
        self,
        token: JITCapabilityToken,
        *,
        expected_run_id: str,
        expected_tool: str,
        now: datetime | None = None,
    ) -> None:
        """Validate signature, scope, expiration, and revocation status."""
        if token.token_id in self._revoked:
            raise CapabilityError("JIT capability token has been revoked.")
        if token.run_id != expected_run_id or token.tool_name != expected_tool:
            raise CapabilityError("JIT capability token scope mismatch.")
        current = (now or datetime.now(UTC)).astimezone(UTC)
        if current > token.expires_at:
            raise CapabilityError("JIT capability token has expired.")

        expected_sig = self._sign(
            token.token_id,
            token.run_id,
            token.tool_name,
            token.scope,
            token.expires_at.isoformat(),
        )
        if not hmac.compare_digest(expected_sig, token.signature):
            raise CapabilityError("JIT capability token signature is invalid.")

    def revoke(self, token_id: str) -> None:
        """Immediately revoke a capability token upon completion or failure."""
        self._revoked.add(token_id)
