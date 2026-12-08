"""Planner-Executor-Verifier self-correcting financial harness loop."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Protocol

from fh_core.audit import AuditLedger
from fh_gateway.gateway import MCPControlGateway, MCPToolCallRequest, MCPToolResponse
from fh_gateway.policy import EnvironmentMode
from pydantic import BaseModel, ConfigDict, Field

from fh_harness.budget import BudgetTracker
from fh_harness.context import WorkspaceContextManager
from fh_harness.durable import CircuitBreaker, DurableRunner
from fh_harness.grounding import GroundingReport, OutputGroundingGate
from fh_harness.repl import DecimalSandboxREPL
from fh_harness.skills import SkillLibrary
from fh_harness.telemetry import harness_span


class PlannedToolCall(BaseModel):
    """Tool invocation proposed by the planner."""

    model_config = ConfigDict(frozen=True)

    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    amount_usd: Decimal = Decimal("0")


class PlannedCalculation(BaseModel):
    """Exact Decimal expression proposed for the sandbox REPL."""

    model_config = ConfigDict(frozen=True)

    name: str
    expression: str
    variables: dict[str, str] = Field(default_factory=dict)


class AgentStepProposal(BaseModel):
    """Structured output of a planner/reflector pass."""

    model_config = ConfigDict(frozen=True)

    selected_skills: list[str] = Field(default_factory=list)
    tool_calls: list[PlannedToolCall] = Field(default_factory=list)
    calculations: list[PlannedCalculation] = Field(default_factory=list)
    draft_answer: str


class AgentPlanner(Protocol):
    """Pluggable LLM or deterministic planner interface."""

    async def plan(
        self,
        *,
        objective: str,
        skill_summaries: list[dict[str, str]],
        feedback: str | None = None,
    ) -> AgentStepProposal: ...


class HarnessRunResult(BaseModel):
    """Complete verified output and telemetry trace of a harness run."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    objective: str
    answer: str
    grounding: GroundingReport
    attempts: int
    replayed_steps: int
    loaded_skills: list[str]
    computed_values: dict[str, str]
    citations: list[str]
    handoff_path: str
    failure_tags: list[str] = Field(default_factory=list)


class FinancialHarnessRuntime:
    """Coordinates planning, durable execution, verification, and self-correction."""

    def __init__(
        self,
        *,
        planner: AgentPlanner,
        gateway: MCPControlGateway,
        durable_runner: DurableRunner,
        circuit_breaker: CircuitBreaker,
        context_manager: WorkspaceContextManager,
        skill_library: SkillLibrary,
        audit_ledger: AuditLedger,
        max_correction_attempts: int = 3,
    ) -> None:
        self._planner = planner
        self._gateway = gateway
        self._durable = durable_runner
        self._breaker = circuit_breaker
        self._context = context_manager
        self._skills = skill_library
        self._audit = audit_ledger
        self._repl = DecimalSandboxREPL()
        self._grounding = OutputGroundingGate()
        self._max_attempts = max_correction_attempts

    async def run(
        self,
        *,
        run_id: str,
        principal: str,
        objective: str,
        environment: EnvironmentMode = EnvironmentMode.PAPER,
        budget_tracker: BudgetTracker | None = None,
    ) -> HarnessRunResult:
        """Execute objective with self-correction, durable replay, and grounding gates."""
        with harness_span(
            "harness.run",
            {"run_id": run_id, "principal": principal, "environment": environment.value},
        ):
            return await self._run_loop(
                run_id=run_id,
                principal=principal,
                objective=objective,
                environment=environment,
                budget_tracker=budget_tracker,
            )

    async def _run_loop(
        self,
        *,
        run_id: str,
        principal: str,
        objective: str,
        environment: EnvironmentMode,
        budget_tracker: BudgetTracker | None,
    ) -> HarnessRunResult:
        summaries = [
            {"name": s.name, "description": s.description}
            for s in self._skills.list_summaries()
        ]
        feedback: str | None = None
        failure_tags: list[str] = []
        replayed_steps = 0
        step_counter = 0

        for attempt in range(1, self._max_attempts + 1):
            if budget_tracker is not None:
                budget_tracker.check_available()
            with harness_span("planner.plan", {"run_id": run_id, "attempt": attempt}):
                proposal = await self._planner.plan(
                    objective=objective,
                    skill_summaries=summaries,
                    feedback=feedback,
                )

            loaded_skills: list[str] = []
            for skill_name in proposal.selected_skills:
                try:
                    doc = self._skills.load_skill(skill_name)
                    loaded_skills.append(doc.name)
                except FileNotFoundError:
                    failure_tags.append(f"missing_skill:{skill_name}")

            tool_responses: list[MCPToolResponse] = []
            try:
                for call in proposal.tool_calls:
                    step_idx = step_counter
                    step_counter += 1

                    async def _exec_tool(
                        c: PlannedToolCall = call,
                        idx: int = step_idx,
                    ) -> dict[str, Any]:
                        resp = await self._gateway.invoke(
                            MCPToolCallRequest(
                                run_id=run_id,
                                principal=principal,
                                tool_name=c.tool_name,
                                arguments=c.arguments,
                                environment=environment,
                                amount_usd=c.amount_usd,
                            )
                        )
                        self._context.offload_if_large(
                            run_id, f"{c.tool_name}_{idx}", resp.data
                        )
                        return resp.model_dump(mode="json")

                    raw_resp, was_replayed = await self._durable.run_step(
                        run_id=run_id,
                        step_index=step_idx,
                        step_name=f"tool:{call.tool_name}",
                        fn=_exec_tool,
                    )
                    if was_replayed:
                        replayed_steps += 1
                    tool_responses.append(MCPToolResponse.model_validate(raw_resp))
                    self._breaker.record_success(call.amount_usd)

                computed: dict[str, Decimal] = {}
                for calc in proposal.calculations:
                    computed[calc.name] = self._repl.evaluate(calc.expression, calc.variables)
            except Exception as exc:
                self._breaker.record_failure(str(exc))
                failure_tags.append(f"execution_error:{type(exc).__name__}")
                feedback = (
                    f"Attempt {attempt} failed during execution/calculation: {exc}. "
                    "Fix tool arguments or Decimal expressions and avoid floats."
                )
                self._audit.append(
                    run_id=run_id,
                    principal=principal,
                    event_type="self_correction_triggered",
                    payload={"attempt": attempt, "reason": str(exc)},
                )
                continue

            grounding = self._grounding.verify(
                output_text=proposal.draft_answer,
                tool_responses=tool_responses,
                computed_values=list(computed.values()),
            )
            if grounding.passed:
                handoff = self._context.write_handoff(
                    run_id,
                    {
                        "run_id": run_id,
                        "objective": objective,
                        "answer": proposal.draft_answer,
                        "citations": grounding.verified_citations,
                        "computed": {k: str(v) for k, v in computed.items()},
                    },
                )
                return HarnessRunResult(
                    run_id=run_id,
                    objective=objective,
                    answer=proposal.draft_answer,
                    grounding=grounding,
                    attempts=attempt,
                    replayed_steps=replayed_steps,
                    loaded_skills=loaded_skills,
                    computed_values={k: str(v) for k, v in computed.items()},
                    citations=grounding.verified_citations,
                    handoff_path=str(handoff),
                    failure_tags=failure_tags,
                )

            failure_tags.append("grounding_mismatch")
            feedback = (
                f"Grounding check failed. Ungrounded figures: {grounding.ungrounded_numbers}. "
                "Recompute via DecimalSandboxREPL or cite exact MCP tool outputs."
            )
            self._audit.append(
                run_id=run_id,
                principal=principal,
                event_type="grounding_self_correction",
                payload={"attempt": attempt, "ungrounded": grounding.ungrounded_numbers},
            )

        raise RuntimeError(
            f"Harness exhausted {self._max_attempts} self-correction attempts. "
            f"Last feedback: {feedback}"
        )
