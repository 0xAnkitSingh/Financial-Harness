"""Tests for fh-harness self-correction loop, Decimal REPL, context offloading, and grounding."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from fh_core import AuditLedger
from fh_gateway import JITCapabilityIssuer, MCPControlGateway, MCPToolDefinition, ToolAccess
from fh_harness import (
    AgentStepProposal,
    CircuitBreaker,
    DecimalSandboxREPL,
    DurableRunner,
    FinancialHarnessRuntime,
    InMemoryCheckpointStore,
    PlannedCalculation,
    PlannedToolCall,
    SandboxSecurityError,
    SkillLibrary,
    WorkspaceContextManager,
)


class _SelfCorrectingPlanner:
    """Attempt 1 hallucinates a number & uses float; Attempt 2 fixes grounding via REPL."""

    async def plan(
        self,
        *,
        objective: str,
        skill_summaries: list[dict[str, str]],
        feedback: str | None = None,
    ) -> AgentStepProposal:
        assert any(s["name"] == "xbrl-fundamental-check" for s in skill_summaries)
        if feedback is None:
            return AgentStepProposal(
                selected_skills=["xbrl-fundamental-check"],
                tool_calls=[
                    PlannedToolCall(tool_name="sec_edgar_query", arguments={"ticker": "AAPL"})
                ],
                calculations=[
                    PlannedCalculation(name="margin", expression="0.25 * 100")  # banned float!
                ],
                draft_answer="AAPL revenue was $999999 with 25% margin.",
            )
        return AgentStepProposal(
            selected_skills=["xbrl-fundamental-check"],
            tool_calls=[
                PlannedToolCall(tool_name="sec_edgar_query", arguments={"ticker": "AAPL"})
            ],
            calculations=[
                PlannedCalculation(
                    name="margin_pct",
                    expression="(Decimal(net_income) / Decimal(revenue)) * Decimal('100')",
                    variables={"net_income": "250", "revenue": "1000"},
                )
            ],
            draft_answer="AAPL revenue is $1000 with net income $250 and margin 25%.",
        )


def test_decimal_sandbox_repl_blocks_floats_and_imports() -> None:
    repl = DecimalSandboxREPL()
    res = repl.evaluate("(Decimal(a) + Decimal(b))", {"a": "0.1", "b": "0.2"})
    assert res == Decimal("0.3")

    with pytest.raises(SandboxSecurityError, match="Float literal"):
        repl.evaluate("0.1 + 0.2")

    with pytest.raises(SandboxSecurityError):
        repl.evaluate("__import__('os').system('echo hi')")


async def test_harness_self_corrects_and_offloads_large_context(tmp_path: Path) -> None:
    audit = AuditLedger()
    jit = JITCapabilityIssuer(secret="test-signing-secret-012345")
    gw = MCPControlGateway(audit_ledger=audit, jit_issuer=jit)
    large_notes = "X" * 2000
    gw.register_tool(
        MCPToolDefinition(
            name="sec_edgar_query",
            access=ToolAccess.READ,
            handler=lambda _args: {
                "revenue": "1000",
                "net_income": "250",
                "filing_excerpt": large_notes,
            },
        )
    )

    skills_dir = tmp_path / "skills"
    SkillLibrary(skills_dir).upsert_skill(
        "xbrl-fundamental-check", "Verify XBRL metrics", "1.0.0", "Use Decimal REPL."
    )
    ctx = WorkspaceContextManager(tmp_path / "runs", max_inline_chars=200)
    offloaded = ctx.offload_if_large("run-ctx", "edgar", {"text": large_notes})
    assert offloaded["inline"] is False
    assert Path(offloaded["artifact_path"]).exists()

    runtime = FinancialHarnessRuntime(
        planner=_SelfCorrectingPlanner(),
        gateway=gw,
        durable_runner=DurableRunner(InMemoryCheckpointStore()),
        circuit_breaker=CircuitBreaker(gateway=gw, max_consecutive_failures=3),
        context_manager=ctx,
        skill_library=SkillLibrary(skills_dir),
        audit_ledger=audit,
        max_correction_attempts=3,
    )

    result = await runtime.run(
        run_id="run-self-correct",
        principal="analyst",
        objective="Analyze AAPL margin",
    )
    assert result.attempts == 2
    assert result.grounding.passed is True
    assert result.computed_values["margin_pct"] == "25.00"
    assert Path(result.handoff_path).exists()
    assert any(e.event_type == "self_correction_triggered" for e in audit.events)
