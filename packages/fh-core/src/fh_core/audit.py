"""Append-only cryptographic hash-chained audit ledger."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from fh_core.idempotency import canonical_json

GENESIS_HASH = "0" * 64


class AuditEvent(BaseModel):
    """Immutable tamper-evident audit record."""

    model_config = ConfigDict(frozen=True)

    seq: int
    run_id: str
    principal: str
    event_type: str
    payload: dict[str, Any]
    timestamp: datetime
    prev_hash: str
    event_hash: str


def _compute_event_hash(
    *,
    seq: int,
    run_id: str,
    principal: str,
    event_type: str,
    payload: dict[str, Any],
    timestamp: datetime,
    prev_hash: str,
) -> str:
    body = canonical_json(
        {
            "seq": seq,
            "run_id": run_id,
            "principal": principal,
            "event_type": event_type,
            "payload": payload,
            "timestamp": timestamp.isoformat(),
            "prev_hash": prev_hash,
        }
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class AuditLedger:
    """Append-only hash-chained audit log for agent actions, tool calls, and approvals."""

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []

    def append(
        self,
        *,
        run_id: str,
        principal: str,
        event_type: str,
        payload: dict[str, Any],
        timestamp: datetime | None = None,
    ) -> AuditEvent:
        """Append a new event linked cryptographically to the previous event hash."""
        ts = (timestamp or datetime.now(UTC)).astimezone(UTC)
        seq = len(self._events) + 1
        prev_hash = self._events[-1].event_hash if self._events else GENESIS_HASH
        event_hash = _compute_event_hash(
            seq=seq,
            run_id=run_id,
            principal=principal,
            event_type=event_type,
            payload=payload,
            timestamp=ts,
            prev_hash=prev_hash,
        )
        event = AuditEvent(
            seq=seq,
            run_id=run_id,
            principal=principal,
            event_type=event_type,
            payload=payload,
            timestamp=ts,
            prev_hash=prev_hash,
            event_hash=event_hash,
        )
        self._events.append(event)
        return event

    def verify_chain(self) -> bool:
        """Verify structural integrity of the entire audit hash chain."""
        expected_prev = GENESIS_HASH
        for idx, event in enumerate(self._events, start=1):
            if event.seq != idx or event.prev_hash != expected_prev:
                return False
            recomputed = _compute_event_hash(
                seq=event.seq,
                run_id=event.run_id,
                principal=event.principal,
                event_type=event.event_type,
                payload=event.payload,
                timestamp=event.timestamp,
                prev_hash=event.prev_hash,
            )
            if recomputed != event.event_hash:
                return False
            expected_prev = event.event_hash
        return True

    @property
    def events(self) -> tuple[AuditEvent, ...]:
        return tuple(self._events)
