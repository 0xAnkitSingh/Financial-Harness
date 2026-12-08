"""Double-entry accounting ledger enforcing deterministic conservation invariants."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fh_core.idempotency import InMemoryIdempotencyStore
from fh_core.money import Money


class InvariantViolationError(Exception):
    """Raised when a financial conservation law or ledger invariant is violated."""


class Side(StrEnum):
    DEBIT = "DEBIT"
    CREDIT = "CREDIT"


class Posting(BaseModel):
    """A single positive leg of a double-entry journal."""

    model_config = ConfigDict(frozen=True)

    account_id: str = Field(min_length=1)
    side: Side
    money: Money

    @field_validator("money")
    @classmethod
    def _require_positive_amount(cls, value: Money) -> Money:
        if value.amount <= Decimal("0"):
            raise ValueError(f"Posting amount must be strictly positive, got {value.amount}")
        return value


class JournalEntry(BaseModel):
    """Balanced multi-leg journal entry committed atomically."""

    model_config = ConfigDict(frozen=True)

    idempotency_key: str = Field(min_length=8)
    description: str = Field(min_length=1)
    postings: tuple[Posting, ...]
    posted_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class DoubleEntryLedger:
    """Deterministic double-entry ledger verifying sum(Debits) == sum(Credits) per currency."""

    def __init__(self) -> None:
        self._journals: list[JournalEntry] = []
        self._idempotency = InMemoryIdempotencyStore()
        self._balances: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))

    @staticmethod
    def verify_balanced(postings: tuple[Posting, ...]) -> None:
        """Assert at least two postings and exact debit/credit conservation per currency."""
        if len(postings) < 2:
            raise InvariantViolationError(
                "A double-entry journal requires at least 2 postings."
            )

        net_by_currency: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        for posting in postings:
            signed = (
                posting.money.amount
                if posting.side == Side.DEBIT
                else -posting.money.amount
            )
            net_by_currency[posting.money.currency] += signed

        imbalanced = {ccy: net for ccy, net in net_by_currency.items() if net != Decimal("0")}
        if imbalanced:
            raise InvariantViolationError(
                f"Double-entry conservation violated (Debits != Credits): {imbalanced}"
            )

    def post(
        self,
        *,
        idempotency_key: str,
        description: str,
        postings: tuple[Posting, ...],
    ) -> JournalEntry:
        """Validate conservation laws and commit the journal entry idempotently."""
        self.verify_balanced(postings)
        canonical_spec = {
            "description": description,
            "postings": [
                {
                    "account_id": p.account_id,
                    "side": p.side.value,
                    "amount": str(p.money.amount),
                    "currency": p.money.currency,
                }
                for p in postings
            ],
        }

        def _commit() -> JournalEntry:
            entry = JournalEntry(
                idempotency_key=idempotency_key,
                description=description,
                postings=postings,
            )
            for p in postings:
                delta = p.money.amount if p.side == Side.DEBIT else -p.money.amount
                self._balances[(p.account_id, p.money.currency)] += delta
            self._journals.append(entry)
            return entry

        return self._idempotency.execute_once(idempotency_key, canonical_spec, _commit)

    def balance_of(self, account_id: str, currency: str) -> Money:
        """Return the net debit balance for an account in a currency."""
        ccy = currency.strip().upper()
        return Money(amount=self._balances[(account_id, ccy)], currency=ccy)

    @property
    def journals(self) -> tuple[JournalEntry, ...]:
        return tuple(self._journals)
