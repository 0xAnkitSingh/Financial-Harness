"""Evaluation suite runner integrating with the AdmissionGate."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fh_harness.evolution import EvolutionEvalOutcome
from fh_harness.skills import SkillLibrary
from pydantic import BaseModel, ConfigDict


class EvalCase(BaseModel):
    """Single deterministic or harness-level evaluation case."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    case_id: str
    description: str
    check: Callable[[SkillLibrary], Awaitable[bool]]


class RegressionSuite:
    """Runs golden + production regression eval cases against a SkillLibrary."""

    def __init__(self, cases: list[EvalCase]) -> None:
        self._cases = cases

    async def evaluate(self, library: SkillLibrary) -> EvolutionEvalOutcome:
        passed: set[str] = set()
        for case in self._cases:
            if await case.check(library):
                passed.add(case.case_id)
        return EvolutionEvalOutcome(
            total_cases=len(self._cases),
            passed_case_ids=passed,
        )
