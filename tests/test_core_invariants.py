"""Tests for fh-core invariants: Decimal strictness, bitemporal proxy, ledger, and audit."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fh_core import (
    AuditLedger,
    BitemporalFact,
    BitemporalStore,
    DoubleEntryLedger,
    IdempotencyConflictError,
    InvariantViolationError,
    Money,
    Posting,
    Side,
    derive_idempotency_key,
)


def test_money_bans_float_and_preserves_exact_decimal() -> None:
    with pytest.raises(TypeError, match="float"):
        Money(amount=0.1, currency="USD")  # type: ignore[arg-type]

    a = Money(amount=Decimal("0.1"), currency="usd")
    b = Money(amount=Decimal("0.2"), currency="USD")
    assert (a + b) == Money(amount=Decimal("0.3"), currency="USD")

    with pytest.raises(ValueError, match="Currency mismatch"):
        _ = a + Money(amount=Decimal("1.0"), currency="EUR")


def test_bitemporal_proxy_prevents_lookahead_and_handles_restatements() -> None:
    store = BitemporalStore()
    t1 = datetime(2026, 1, 31, tzinfo=UTC)
    k1 = datetime(2026, 2, 10, tzinfo=UTC)
    k2_restate = datetime(2026, 3, 5, tzinfo=UTC)
    t_future = datetime(2026, 4, 30, tzinfo=UTC)
    k_future = datetime(2026, 5, 10, tzinfo=UTC)

    store.append(
        BitemporalFact(
            entity_id="AAPL",
            metric_name="REVENUE",
            value=Decimal("100.00"),
            currency="USD",
            source_uri="edgar://10q/v1",
            valid_time=t1,
            known_time=k1,
        )
    )
    store.append(
        BitemporalFact(
            entity_id="AAPL",
            metric_name="REVENUE",
            value=Decimal("102.50"),
            currency="USD",
            source_uri="edgar://10q/restatement",
            valid_time=t1,
            known_time=k2_restate,
        )
    )
    store.append(
        BitemporalFact(
            entity_id="AAPL",
            metric_name="REVENUE",
            value=Decimal("120.00"),
            currency="USD",
            source_uri="edgar://10q/q2",
            valid_time=t_future,
            known_time=k_future,
        )
    )

    # Before first filing is known: invisible
    assert store.proxy(datetime(2026, 2, 1, tzinfo=UTC)).get_metric("AAPL", "REVENUE") is None

    # After initial filing, before restatement: sees 100.00
    fact_feb = store.proxy(datetime(2026, 2, 20, tzinfo=UTC)).get_metric("AAPL", "REVENUE")
    assert fact_feb is not None and fact_feb.value == Decimal("100.00")

    # After restatement, before Q2: sees 102.50 (never sees 120.00)
    fact_mar = store.proxy(datetime(2026, 4, 15, tzinfo=UTC)).get_metric("AAPL", "REVENUE")
    assert fact_mar is not None and fact_mar.value == Decimal("102.50")

    with pytest.raises(PermissionError, match="Lookahead violation"):
        store.proxy(datetime(2026, 4, 15, tzinfo=UTC)).get_metric(
            "AAPL", "REVENUE", valid_time=t_future
        )


def test_double_entry_ledger_conservation_and_idempotency() -> None:
    ledger = DoubleEntryLedger()
    key = derive_idempotency_key("ledger", "run-1", "step-1", {"trade": "buy-aapl"})

    # Imbalanced entry rejected
    with pytest.raises(InvariantViolationError):
        ledger.post(
            idempotency_key=key,
            description="Imbalanced",
            postings=(
                Posting(
                    account_id="cash",
                    side=Side.CREDIT,
                    money=Money(amount=Decimal("100"), currency="USD"),
                ),
                Posting(
                    account_id="aapl",
                    side=Side.DEBIT,
                    money=Money(amount=Decimal("99"), currency="USD"),
                ),
            ),
        )

    balanced = (
        Posting(
            account_id="aapl",
            side=Side.DEBIT,
            money=Money(amount=Decimal("100.00"), currency="USD"),
        ),
        Posting(
            account_id="cash",
            side=Side.CREDIT,
            money=Money(amount=Decimal("100.00"), currency="USD"),
        ),
    )
    first = ledger.post(idempotency_key=key, description="Buy AAPL", postings=balanced)
    # Replay same key + payload is idempotent
    replayed = ledger.post(idempotency_key=key, description="Buy AAPL", postings=balanced)
    assert first.idempotency_key == replayed.idempotency_key
    assert len(ledger.journals) == 1
    assert ledger.balance_of("aapl", "USD") == Money(amount=Decimal("100.00"), currency="USD")
    assert ledger.balance_of("cash", "USD") == Money(amount=Decimal("-100.00"), currency="USD")

    # Reusing key with mutated payload raises conflict
    with pytest.raises(IdempotencyConflictError):
        ledger.post(idempotency_key=key, description="Different description", postings=balanced)


def test_audit_ledger_hash_chain_and_tamper_detection() -> None:
    audit = AuditLedger()
    audit.append(run_id="r1", principal="alice", event_type="start", payload={"ok": True})
    audit.append(run_id="r1", principal="alice", event_type="tool", payload={"amount": "10.00"})
    assert audit.verify_chain() is True

    # Tamper with event payload directly inside internal list
    tampered = audit._events[0].model_copy(update={"payload": {"ok": False}})
    audit._events[0] = tampered
    assert audit.verify_chain() is False
