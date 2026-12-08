"""Offline self-evolution loop: TraceMiner, SkillPatchProposer, and GRASP AdmissionGate."""

from __future__ import annotations

import shutil
import tempfile
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from fh_harness.loop import HarnessRunResult
from fh_harness.skills import SkillLibrary


class TraceClusterSummary(BaseModel):
    """Aggregated failure patterns mined from execution traces."""

    model_config = ConfigDict(frozen=True)

    total_runs: int
    failure_counts: dict[str, int]
    dominant_failure: str | None


class SkillPatchProposal(BaseModel):
    """Proposed update to a procedural skill markdown file."""

    model_config = ConfigDict(frozen=True)

    skill_name: str
    description: str
    new_version: str
    body: str
    rationale: str


class EvolutionEvalOutcome(BaseModel):
    """Score report produced by running a regression suite against a skill library."""

    model_config = ConfigDict(frozen=True)

    total_cases: int
    passed_case_ids: set[str] = Field(default_factory=set)

    @property
    def score(self) -> float:
        return len(self.passed_case_ids) / self.total_cases if self.total_cases else 0.0


class AdmissionDecision(BaseModel):
    """Decision from the GRASP regression-budget admission gate."""

    model_config = ConfigDict(frozen=True)

    admitted: bool
    baseline_score: float
    candidate_score: float
    regressions: list[str] = Field(default_factory=list)
    improvements: list[str] = Field(default_factory=list)
    reason: str


class TraceMiner:
    """Mines execution traces to identify persistent failure clusters."""

    def mine(self, traces: list[HarnessRunResult]) -> TraceClusterSummary:
        counts: Counter[str] = Counter()
        for trace in traces:
            for tag in trace.failure_tags:
                counts[tag] += 1
        dominant = counts.most_common(1)[0][0] if counts else None
        return TraceClusterSummary(
            total_runs=len(traces),
            failure_counts=dict(counts),
            dominant_failure=dominant,
        )


EvaluatorFn = Callable[[SkillLibrary], Awaitable[EvolutionEvalOutcome]]


class AdmissionGate:
    """Decouples skill proposal generation from production retention via a regression budget."""

    def __init__(self, max_regressions: int = 0) -> None:
        self._max_regressions = max_regressions

    async def evaluate_and_promote(
        self,
        *,
        production_skills_dir: Path,
        proposal: SkillPatchProposal,
        evaluator: EvaluatorFn,
    ) -> AdmissionDecision:
        """Test `proposal` in an isolated copy; promote only if it passes regression budget."""
        prod_library = SkillLibrary(production_skills_dir)
        baseline = await evaluator(prod_library)

        with tempfile.TemporaryDirectory(prefix="fh_admission_") as tmp:
            candidate_dir = Path(tmp) / "skills"
            if production_skills_dir.exists():
                shutil.copytree(production_skills_dir, candidate_dir)
            candidate_lib = SkillLibrary(candidate_dir)
            candidate_lib.upsert_skill(
                name=proposal.skill_name,
                description=proposal.description,
                version=proposal.new_version,
                body=proposal.body,
            )
            candidate = await evaluator(candidate_lib)

        regressions = sorted(baseline.passed_case_ids - candidate.passed_case_ids)
        improvements = sorted(candidate.passed_case_ids - baseline.passed_case_ids)

        if len(regressions) > self._max_regressions:
            return AdmissionDecision(
                admitted=False,
                baseline_score=baseline.score,
                candidate_score=candidate.score,
                regressions=regressions,
                improvements=improvements,
                reason=(
                    f"Rejected: {len(regressions)} regression(s) exceed budget "
                    f"({self._max_regressions})."
                ),
            )

        if candidate.score <= baseline.score:
            return AdmissionDecision(
                admitted=False,
                baseline_score=baseline.score,
                candidate_score=candidate.score,
                regressions=regressions,
                improvements=improvements,
                reason="Rejected: candidate did not strictly improve baseline eval score.",
            )

        prod_library.upsert_skill(
            name=proposal.skill_name,
            description=proposal.description,
            version=proposal.new_version,
            body=proposal.body,
        )
        return AdmissionDecision(
            admitted=True,
            baseline_score=baseline.score,
            candidate_score=candidate.score,
            regressions=regressions,
            improvements=improvements,
            reason=f"Admitted skill {proposal.skill_name!r} v{proposal.new_version}.",
        )
