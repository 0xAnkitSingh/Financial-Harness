"""MCP Control Gateway routing tool invocations through policy, DLP, JIT, and audit."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any
from uuid import uuid4

from fh_core.audit import AuditLedger
from fh_core.money import StrictDecimal
from pydantic import BaseModel, ConfigDict, Field

from fh_gateway.dlp import mask_pii_and_npi, scan_prompt_injection
from fh_gateway.jit import JITCapabilityIssuer
from fh_gateway.policy import (
    EmbeddedPolicyEvaluator,
    EnvironmentMode,
    PolicyDecision,
    PolicyEvaluator,
    PolicyInput,
    ToolAccess,
)

ToolHandler = Callable[[dict[str, Any]], Any | Awaitable[Any]]


class GatewayPolicyDeniedError(PermissionError):
    """Raised when policy or kill switch denies a tool call."""


class HITLApprovalRequiredError(Exception):
    """Raised when an allowed write tool requires explicit human sign-off."""

    def __init__(self, decision: PolicyDecision, request: MCPToolCallRequest) -> None:
        super().__init__(decision.reason)
        self.decision = decision
        self.request = request


class MCPToolDefinition(BaseModel):
    """Registered MCP tool descriptor."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = Field(min_length=1)
    access: ToolAccess
    source_uri_prefix: str = "mcp://internal"
    handler: ToolHandler


class MCPToolCallRequest(BaseModel):
    """Inbound tool call request from an agent runtime."""

    model_config = ConfigDict(frozen=True)

    run_id: str = Field(min_length=1)
    principal: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    environment: EnvironmentMode = EnvironmentMode.PAPER
    amount_usd: StrictDecimal = Decimal("0")
    hitl_approved: bool = False
    hitl_approver: str | None = None


class MCPToolResponse(BaseModel):
    """Sanitized, citation-tagged response returned to the agent context."""

    model_config = ConfigDict(frozen=True)

    tool_name: str
    citation_id: str
    source_uri: str
    data: Any
    dlp_findings: list[str] = Field(default_factory=list)
    injection_warnings: list[str] = Field(default_factory=list)


class MCPControlGateway:
    """Zero-trust control gateway separating untrusted LLM loops from financial MCP servers."""

    def __init__(
        self,
        *,
        audit_ledger: AuditLedger,
        jit_issuer: JITCapabilityIssuer,
        policy_evaluator: PolicyEvaluator | None = None,
        hitl_threshold_usd: Decimal = Decimal("5000.00"),
        max_order_usd: Decimal = Decimal("25000.00"),
    ) -> None:
        self._tools: dict[str, MCPToolDefinition] = {}
        self._audit = audit_ledger
        self._jit = jit_issuer
        self._policy: PolicyEvaluator = policy_evaluator or EmbeddedPolicyEvaluator()
        self._hitl_threshold_usd = hitl_threshold_usd
        self._max_order_usd = max_order_usd
        self._kill_switch_active = False

    def register_tool(self, tool: MCPToolDefinition) -> None:
        """Register an MCP tool behind the gateway."""
        self._tools[tool.name] = tool

    def set_kill_switch(self, active: bool, *, principal: str, reason: str) -> None:
        """Toggle the gateway kill switch and record an immutable audit event."""
        self._kill_switch_active = active
        self._audit.append(
            run_id="system",
            principal=principal,
            event_type="kill_switch_toggled",
            payload={"active": active, "reason": reason},
        )

    @property
    def kill_switch_active(self) -> bool:
        return self._kill_switch_active

    def _sanitize_value(self, value: Any, dlp_hits: list[str], inj_hits: list[str]) -> Any:
        if isinstance(value, str):
            masked, d = mask_pii_and_npi(value)
            dlp_hits.extend(d)
            inj_hits.extend(scan_prompt_injection(masked))
            return masked
        if isinstance(value, dict):
            return {k: self._sanitize_value(v, dlp_hits, inj_hits) for k, v in value.items()}
        if isinstance(value, list):
            return [self._sanitize_value(item, dlp_hits, inj_hits) for item in value]
        return value

    async def invoke(self, request: MCPToolCallRequest) -> MCPToolResponse:
        """Evaluate policy, issue ephemeral JIT token, execute tool, sanitize output, and audit."""
        tool = self._tools.get(request.tool_name)
        if tool is None:
            self._audit.append(
                run_id=request.run_id,
                principal=request.principal,
                event_type="tool_denied_unknown",
                payload={"tool_name": request.tool_name},
            )
            raise GatewayPolicyDeniedError(f"Unknown tool {request.tool_name!r}")

        policy_input = PolicyInput(
            tool_name=tool.name,
            tool_access=tool.access,
            environment=request.environment,
            amount_usd=request.amount_usd,
            hitl_threshold_usd=self._hitl_threshold_usd,
            max_order_usd=self._max_order_usd,
            kill_switch_active=self._kill_switch_active,
        )
        decision = await self._policy.evaluate(policy_input)
        self._audit.append(
            run_id=request.run_id,
            principal=request.principal,
            event_type="policy_evaluated",
            payload={
                "tool_name": tool.name,
                "allow": decision.allow,
                "require_hitl": decision.require_hitl,
                "reason": decision.reason,
            },
        )

        if not decision.allow:
            raise GatewayPolicyDeniedError(decision.reason)

        if decision.require_hitl and not (request.hitl_approved and request.hitl_approver):
            raise HITLApprovalRequiredError(decision, request)

        jit_token = self._jit.issue(
            run_id=request.run_id,
            tool_name=tool.name,
            scope=tool.access.value,
        )
        try:
            self._jit.verify(
                jit_token,
                expected_run_id=request.run_id,
                expected_tool=tool.name,
            )
            raw = tool.handler(request.arguments)
            if inspect.isawaitable(raw):
                raw = await raw
        finally:
            self._jit.revoke(jit_token.token_id)

        dlp_hits: list[str] = []
        inj_hits: list[str] = []
        sanitized = self._sanitize_value(raw, dlp_hits, inj_hits)
        citation_id = f"cit_{uuid4().hex[:12]}"
        source_uri = f"{tool.source_uri_prefix}/{tool.name}/{citation_id}"

        self._audit.append(
            run_id=request.run_id,
            principal=request.principal,
            event_type="tool_executed",
            payload={
                "tool_name": tool.name,
                "citation_id": citation_id,
                "source_uri": source_uri,
                "hitl_approver": request.hitl_approver,
                "dlp_findings": sorted(set(dlp_hits)),
                "injection_warnings": sorted(set(inj_hits)),
            },
        )

        return MCPToolResponse(
            tool_name=tool.name,
            citation_id=citation_id,
            source_uri=source_uri,
            data=sanitized,
            dlp_findings=sorted(set(dlp_hits)),
            injection_warnings=sorted(set(inj_hits)),
        )
