"""Tests for fh-harness self-healing: SQLite durable crash replay and circuit breakers."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from fh_core import AuditLedger
from fh_gateway import JITCapabilityIssuer, MCPControlGateway
from fh_harness import CircuitBreaker, DurableRunner, SQLiteCheckpointStore


async def test_sqlite_durable_runner_replays_across_restarts(tmp_path: Path) -> None:
    db_path = tmp_path / "checkpoints.sqlite3"
    calls = 0

    async def side_effect_step() -> dict[str, str]:
        nonlocal calls
        calls += 1
        return {"order_id": "ord-123", "status": "submitted"}

    runner_1 = DurableRunner(SQLiteCheckpointStore(db_path))
    val_1, replayed_1 = await runner_1.run_step(
        run_id="run-crash-1",
        step_index=0,
        step_name="submit_order",
        fn=side_effect_step,
    )
    assert replayed_1 is False
    assert calls == 1

    # Simulate process crash & restart with a fresh runner reading the same SQLite journal
    runner_2 = DurableRunner(SQLiteCheckpointStore(db_path))
    val_2, replayed_2 = await runner_2.run_step(
        run_id="run-crash-1",
        step_index=0,
        step_name="submit_order",
        fn=side_effect_step,
    )
    assert replayed_2 is True
    assert val_2 == val_1
    assert calls == 1  # side effect was never executed twice!


def test_circuit_breaker_trips_gateway_kill_switch() -> None:
    audit = AuditLedger()
    gw = MCPControlGateway(
        audit_ledger=audit,
        jit_issuer=JITCapabilityIssuer(secret="breaker-secret-01234567"),
    )
    breaker = CircuitBreaker(
        gateway=gw,
        max_consecutive_failures=2,
        max_cumulative_spend_usd=Decimal("1000"),
    )

    breaker.record_failure("timeout")
    assert gw.kill_switch_active is False
    breaker.record_failure("timeout")
    assert gw.kill_switch_active is True

    # Reset and test spend velocity trip
    gw.set_kill_switch(False, principal="admin", reason="reset")
    breaker.record_success(Decimal("600"))
    assert gw.kill_switch_active is False
    breaker.record_success(Decimal("500"))
    assert gw.kill_switch_active is True
