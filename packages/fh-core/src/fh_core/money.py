"""Strict arbitrary-precision monetary and quantity types.

IEEE-754 floats are explicitly rejected across all monetary constructors and arithmetic.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator


def parse_decimal(value: Any) -> Decimal:
    """Parse an exact numeric representation into a finite Decimal, banning floats."""
    if isinstance(value, bool):
        raise TypeError("Boolean values are not valid financial numbers.")
    if isinstance(value, float):
        raise TypeError(
            "IEEE-754 float values are banned in financial calculations; use Decimal, str, or int."
        )
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str)):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal literal: {value!r}") from exc
    else:
        raise TypeError(f"Unsupported type for financial Decimal: {type(value).__name__}")

    if not result.is_finite():
        raise ValueError(f"Non-finite decimal value is not permitted: {result!r}")
    return result


StrictDecimal = Annotated[Decimal, BeforeValidator(parse_decimal)]


class Money(BaseModel):
    """Immutable currency-tagged monetary amount using exact Decimal arithmetic."""

    model_config = ConfigDict(frozen=True)

    amount: StrictDecimal
    currency: str = Field(min_length=3, max_length=3)

    @field_validator("currency")
    @classmethod
    def _normalize_currency(cls, value: str) -> str:
        normalized = value.strip().upper()
        if len(normalized) != 3 or not normalized.isalpha():
            raise ValueError(f"Currency must be a 3-letter ISO code, got {value!r}")
        return normalized

    def quantize(self, places: int = 2) -> Money:
        """Round to the specified decimal places using banker's rounding (HALF_EVEN)."""
        quantum = Decimal(10) ** -places
        return Money(
            amount=self.amount.quantize(quantum, rounding=ROUND_HALF_EVEN),
            currency=self.currency,
        )

    def _require_same_currency(self, other: Money) -> None:
        if self.currency != other.currency:
            raise ValueError(
                f"Currency mismatch: cannot combine {self.currency} with {other.currency}"
            )

    def __add__(self, other: Money) -> Money:
        self._require_same_currency(other)
        return Money(amount=self.amount + other.amount, currency=self.currency)

    def __sub__(self, other: Money) -> Money:
        self._require_same_currency(other)
        return Money(amount=self.amount - other.amount, currency=self.currency)

    def __mul__(self, factor: Decimal | int | str) -> Money:
        parsed = parse_decimal(factor)
        return Money(amount=self.amount * parsed, currency=self.currency)

    def __neg__(self) -> Money:
        return Money(amount=-self.amount, currency=self.currency)


class Quantity(BaseModel):
    """Immutable asset quantity (shares, contracts, units) using exact Decimal precision."""

    model_config = ConfigDict(frozen=True)

    units: StrictDecimal
    asset: str = Field(min_length=1, max_length=32)

    @field_validator("asset")
    @classmethod
    def _normalize_asset(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("Asset identifier cannot be empty.")
        return cleaned
