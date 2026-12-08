"""Tests for fh-harness offline self-evolution: TraceMiner & GRASP AdmissionGate."""

from __future__ import annotations

from pathlib import Path

from fh_evals import EvalCase, RegressionSuite
from fh_harness import (
    AdmissionGate,
    GroundingReport,
    HarnessRunResult,
    SkillLibrary,
    SkillPatchProposal,
    TraceMiner,
)


def test_trace_miner_clusters_dominant_failures() -> None:
    traces = [
        HarnessRunResult(
            run_id="r1",
            objective="o1",
            answer="a1",
            grounding=GroundingReport(passed=True),
            attempts=2,
            replayed_steps=0,
            loaded_skills=[],
            computed_values={},
            citations=[],
            handoff_path="/tmp/h1",
            failure_tags=["grounding_mismatch"],
        ),
        HarnessRunResult(
            run_id="r2",
            objective="o2",
            answer="a2",
            grounding=GroundingReport(passed=True),
            attempts=2,
            replayed_steps=0,
            loaded_skills=[],
            computed_values={},
            citations=[],
            handoff_path="/tmp/h2",
            failure_tags=["grounding_mismatch", "execution_error:ValueError"],
        ),
    ]
    summary = TraceMiner().mine(traces)
    assert summary.total_runs == 2
    assert summary.dominant_failure == "grounding_mismatch"
    assert summary.failure_counts["grounding_mismatch"] == 2


async def test_admission_gate_blocks_regressions_and_promotes_clean_patches(
    tmp_path: Path,
) -> None:
    skills_dir = tmp_path / "skills"
    lib = SkillLibrary(skills_dir)
    lib.upsert_skill(
        "xbrl-fundamental-check",
        "Verify XBRL",
        "1.0.0",
        "ALWAYS_KEEP_BASELINE_RULE",
    )

    async def check_baseline(skill_lib: SkillLibrary) -> bool:
        doc = skill_lib.load_skill("xbrl-fundamental-check")
        return "ALWAYS_KEEP_BASELINE_RULE" in doc.body

    async def check_new_edge_case(skill_lib: SkillLibrary) -> bool:
        doc = skill_lib.load_skill("xbrl-fundamental-check")
        return "HANDLE_RESTATEMENTS" in doc.body

    suite = RegressionSuite(
        cases=[
            EvalCase(case_id="baseline_1", description="Baseline check", check=check_baseline),
            EvalCase(case_id="edge_1", description="Restatement check", check=check_new_edge_case),
        ]
    )
    gate = AdmissionGate(max_regressions=0)

    # Bad proposal fixes edge_1 but breaks baseline_1 -> rejected!
    bad_proposal = SkillPatchProposal(
        skill_name="xbrl-fundamental-check",
        description="Verify XBRL",
        new_version="1.1.0",
        body="HANDLE_RESTATEMENTS only",
        rationale="Fix restatements",
    )
    rejected = await gate.evaluate_and_promote(
        production_skills_dir=skills_dir,
        proposal=bad_proposal,
        evaluator=suite.evaluate,
    )
    assert rejected.admitted is False
    assert rejected.regressions == ["baseline_1"]
    assert lib.load_skill("xbrl-fundamental-check").version == "1.0.0"

    # Good proposal keeps baseline_1 AND adds HANDLE_RESTATEMENTS -> promoted!
    good_proposal = SkillPatchProposal(
        skill_name="xbrl-fundamental-check",
        description="Verify XBRL",
        new_version="1.1.0",
        body="ALWAYS_KEEP_BASELINE_RULE\nHANDLE_RESTATEMENTS",
        rationale="Preserve baseline while handling restatements",
    )
    admitted = await gate.evaluate_and_promote(
        production_skills_dir=skills_dir,
        proposal=good_proposal,
        evaluator=suite.evaluate,
    )
    assert admitted.admitted is True
    assert admitted.improvements == ["edge_1"]
    assert lib.load_skill("xbrl-fundamental-check").version == "1.1.0"
