"""Deterministic idempotency key derivation and execution-once store."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any, TypeVar

T = TypeVar("T")


class IdempotencyConflictError(Exception):
    """Raised when an idempotency key is reused with a different canonical payload."""


def canonical_json(data: Any) -> str:
    """Serialize arbitrary structured payloads deterministically, preserving Decimal exactness."""

    def _default(obj: Any) -> Any:
        if isinstance(obj, Decimal):
            return format(obj.normalize(), "f")
        if hasattr(obj, "model_dump"):
            return obj.model_dump(mode="json")
        if hasattr(obj, "isoformat"):
            return obj.isoformat()
        raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")

    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=_default)


def payload_digest(payload: Any) -> str:
    """Compute a SHA-256 hex digest of a canonicalized payload."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def derive_idempotency_key(
    namespace: str,
    run_id: str,
    step_id: str,
    payload: Any,
) -> str:
    """Derive a deterministic idempotency key for a side-effecting agent action."""
    envelope = {
        "namespace": namespace,
        "run_id": run_id,
        "step_id": step_id,
        "payload": payload,
    }
    return hashlib.sha256(canonical_json(envelope).encode("utf-8")).hexdigest()


class InMemoryIdempotencyStore:
    """Atomic in-memory idempotency store guarding side effects against duplicate retries."""

    def __init__(self) -> None:
        self._records: dict[str, tuple[str, Any]] = {}

    def execute_once(self, key: str, payload: Any, fn: Callable[[], T]) -> T:
        """Execute `fn` strictly once per `(key, payload_digest)`."""
        digest = payload_digest(payload)
        if key in self._records:
            recorded_digest, recorded_result = self._records[key]
            if recorded_digest != digest:
                raise IdempotencyConflictError(
                    f"Idempotency key {key!r} already committed with a different payload."
                )
            return recorded_result  # type: ignore[no-any-return]

        result = fn()
        self._records[key] = (digest, result)
        return result
