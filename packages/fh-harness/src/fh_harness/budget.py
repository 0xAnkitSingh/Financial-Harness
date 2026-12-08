"""Run budget governor enforcing token, USD spend, and wall-clock limits."""

from __future__ import annotations

import time
from collections.abc import Callable
from decimal import Decimal

from fh_core.money import StrictDecimal
from pydantic import BaseModel, ConfigDict


class BudgetExceededError(RuntimeError):
    """Raised when an agent run exceeds its token, cost, or wall-clock budget."""


class RunBudget(BaseModel):
    """Hard resource limits for a single agent harness execution."""

    model_config = ConfigDict(frozen=True)

    max_tokens: int = 100_000
    max_cost_usd: StrictDecimal = Decimal("2.00")
    max_wall_clock_seconds: float = 120.0


class BudgetTracker:
    """Tracks cumulative tokens, USD cost, and elapsed time for a run."""

    def __init__(self, budget: RunBudget, *, clock: Callable[[], float] | None = None) -> None:
        self._budget = budget
        self._clock = clock or time.monotonic
        self._start = self._clock()
        self.tokens_used = 0
        self.cost_usd = Decimal("0")

    def check_available(self) -> None:
        """Fail fast before starting a turn if any budget limit is exhausted."""
        elapsed = self._clock() - self._start
        if elapsed > self._budget.max_wall_clock_seconds:
            raise BudgetExceededError(
                f"Wall-clock budget exceeded ({elapsed:.2f}s > "
                f"{self._budget.max_wall_clock_seconds}s)."
            )
        if self.tokens_used >= self._budget.max_tokens:
            raise BudgetExceededError(
                f"Token budget exceeded ({self.tokens_used} >= {self._budget.max_tokens})."
            )
        if self.cost_usd >= self._budget.max_cost_usd:
            raise BudgetExceededError(
                f"USD cost budget exceeded (${self.cost_usd} >= ${self._budget.max_cost_usd})."
            )

    def record_usage(self, *, tokens: int, cost_usd: Decimal) -> None:
        """Record LLM usage and verify budgets are not breached."""
        self.tokens_used += tokens
        self.cost_usd += cost_usd
        self.check_available()
