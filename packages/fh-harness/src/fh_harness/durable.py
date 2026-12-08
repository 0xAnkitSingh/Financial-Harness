"""Durable step checkpointing (DBOS-compatible journal) and circuit-breaker self-healing."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol, TypeVar

from fh_core.idempotency import canonical_json
from fh_gateway.gateway import MCPControlGateway
from pydantic import BaseModel, ConfigDict

T = TypeVar("T")


class CheckpointRecord(BaseModel):
    """Persisted step execution record for deterministic crash replay."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    step_index: int
    step_name: str
    status: str
    result_json: str
    created_at: datetime


class CheckpointStore(Protocol):
    """Persistence interface for durable workflow steps."""

    def get(self, run_id: str, step_index: int) -> CheckpointRecord | None: ...
    def put(self, record: CheckpointRecord) -> None: ...


class InMemoryCheckpointStore:
    """In-memory checkpoint store for fast unit tests."""

    def __init__(self) -> None:
        self._store: dict[tuple[str, int], CheckpointRecord] = {}

    def get(self, run_id: str, step_index: int) -> CheckpointRecord | None:
        return self._store.get((run_id, step_index))

    def put(self, record: CheckpointRecord) -> None:
        self._store[(record.run_id, record.step_index)] = record


class SQLiteCheckpointStore:
    """Disk-backed durable checkpoint store surviving process restarts."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS durable_checkpoints (
                    run_id TEXT NOT NULL,
                    step_index INTEGER NOT NULL,
                    step_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, step_index)
                )
                """
            )

    def get(self, run_id: str, step_index: int) -> CheckpointRecord | None:
        with sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                """
                SELECT run_id, step_index, step_name, status, result_json, created_at
                FROM durable_checkpoints
                WHERE run_id = ? AND step_index = ?
                """,
                (run_id, step_index),
            ).fetchone()
        if row is None:
            return None
        return CheckpointRecord(
            run_id=row[0],
            step_index=row[1],
            step_name=row[2],
            status=row[3],
            result_json=row[4],
            created_at=datetime.fromisoformat(row[5]),
        )

    def put(self, record: CheckpointRecord) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO durable_checkpoints
                (run_id, step_index, step_name, status, result_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.run_id,
                    record.step_index,
                    record.step_name,
                    record.status,
                    record.result_json,
                    record.created_at.isoformat(),
                ),
            )


class DurableRunner:
    """Replays completed steps from the journal instead of re-executing side effects."""

    def __init__(self, store: CheckpointStore) -> None:
        self._store = store

    async def run_step(
        self,
        *,
        run_id: str,
        step_index: int,
        step_name: str,
        fn: Callable[[], Awaitable[T]],
    ) -> tuple[T, bool]:
        """Execute `fn` or replay its persisted JSON result; returns `(value, replayed)`."""
        existing = self._store.get(run_id, step_index)
        if existing is not None and existing.status == "completed":
            return json.loads(existing.result_json), True

        value = await fn()
        self._store.put(
            CheckpointRecord(
                run_id=run_id,
                step_index=step_index,
                step_name=step_name,
                status="completed",
                result_json=canonical_json(value),
                created_at=datetime.now(UTC),
            )
        )
        return value, False


class CircuitBreaker:
    """Monitors consecutive errors and spend velocity, tripping the gateway kill switch."""

    def __init__(
        self,
        *,
        gateway: MCPControlGateway,
        max_consecutive_failures: int = 3,
        max_cumulative_spend_usd: Decimal = Decimal("50000.00"),
    ) -> None:
        self._gateway = gateway
        self._max_failures = max_consecutive_failures
        self._max_spend = max_cumulative_spend_usd
        self._consecutive_failures = 0
        self._cumulative_spend = Decimal("0")

    def record_success(self, spend_usd: Decimal = Decimal("0")) -> None:
        """Reset failure streak and accumulate spend; trip kill switch if velocity breached."""
        self._consecutive_failures = 0
        self._cumulative_spend += spend_usd
        if self._cumulative_spend > self._max_spend:
            self._gateway.set_kill_switch(
                True,
                principal="circuit_breaker",
                reason=f"Cumulative spend {self._cumulative_spend} exceeded {self._max_spend}",
            )

    def record_failure(self, reason: str) -> None:
        """Increment failure streak and trip kill switch when threshold is reached."""
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._max_failures:
            self._gateway.set_kill_switch(
                True,
                principal="circuit_breaker",
                reason=(
                    f"Circuit breaker tripped after {self._consecutive_failures} "
                    f"consecutive failures: {reason}"
                ),
            )
