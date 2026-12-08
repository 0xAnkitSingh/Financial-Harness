"""Bitemporal fact storage and lookahead-bias-free state proxy.

Separates `valid_time` (when a market event or accounting period occurred)
from `known_time` (when the fact became publicly known/ingested).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fh_core.money import parse_decimal


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("Timestamps in bitemporal records must be timezone-aware.")
    return dt.astimezone(UTC)


class BitemporalFact(BaseModel):
    """An immutable fact tagged with both valid_time and known_time."""

    model_config = ConfigDict(frozen=True)

    entity_id: str = Field(min_length=1)
    metric_name: str = Field(min_length=1)
    value: Decimal | str
    currency: str | None = None
    source_uri: str = Field(min_length=1)
    valid_time: datetime
    known_time: datetime

    @field_validator("entity_id", "metric_name")
    @classmethod
    def _normalize_key(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("value", mode="before")
    @classmethod
    def _validate_value(cls, v: Any) -> Decimal | str:
        if isinstance(v, str):
            return v
        return parse_decimal(v)

    @field_validator("valid_time", "known_time")
    @classmethod
    def _validate_tz(cls, dt: datetime) -> datetime:
        return _ensure_utc(dt)

    @model_validator(mode="after")
    def _validate_causal_order(self) -> BitemporalFact:
        if self.known_time < self.valid_time:
            raise ValueError(
                f"known_time ({self.known_time}) cannot precede valid_time ({self.valid_time})."
            )
        return self


class BitemporalStore:
    """In-memory bitemporal fact store supporting revision-safe point-in-time queries."""

    def __init__(self) -> None:
        self._facts: list[BitemporalFact] = []

    def append(self, fact: BitemporalFact) -> None:
        """Append a new fact or restatement."""
        self._facts.append(fact)

    def query(
        self,
        entity_id: str,
        metric_name: str,
        *,
        as_of_known_time: datetime,
        as_of_valid_time: datetime | None = None,
    ) -> BitemporalFact | None:
        """Return the latest known fact up to the given bitemporal cutoff."""
        cutoff_known = _ensure_utc(as_of_known_time)
        cutoff_valid = _ensure_utc(as_of_valid_time) if as_of_valid_time else cutoff_known
        norm_entity = entity_id.strip().upper()
        norm_metric = metric_name.strip().upper()

        eligible = [
            f
            for f in self._facts
            if f.entity_id == norm_entity
            and f.metric_name == norm_metric
            and f.known_time <= cutoff_known
            and f.valid_time <= cutoff_valid
        ]
        if not eligible:
            return None

        # Prefer the most recent valid_time, then the latest known_time (restatements).
        return max(eligible, key=lambda f: (f.valid_time, f.known_time))

    def proxy(self, decision_time: datetime) -> BitemporalStateProxy:
        """Create a read-only proxy pinned to `decision_time` to prevent lookahead bias."""
        return BitemporalStateProxy(store=self, decision_time=decision_time)


class BitemporalStateProxy:
    """Point-in-time read proxy that structurally prevents future-data leakage."""

    def __init__(self, store: BitemporalStore, decision_time: datetime) -> None:
        self._store = store
        self._decision_time = _ensure_utc(decision_time)

    @property
    def decision_time(self) -> datetime:
        return self._decision_time

    def get_metric(
        self,
        entity_id: str,
        metric_name: str,
        valid_time: datetime | None = None,
    ) -> BitemporalFact | None:
        """Query a metric without ever seeing facts published after `decision_time`."""
        if valid_time is not None and _ensure_utc(valid_time) > self._decision_time:
            raise PermissionError(
                "Lookahead violation: cannot request valid_time after decision_time."
            )
        return self._store.query(
            entity_id=entity_id,
            metric_name=metric_name,
            as_of_known_time=self._decision_time,
            as_of_valid_time=valid_time,
        )
