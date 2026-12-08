"""Deterministic policy evaluation and optional OPA HTTP sidecar integration."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Protocol

import httpx
from fh_core.money import StrictDecimal
from pydantic import BaseModel, ConfigDict, Field

RESTRICTED_ADMIN_TOOLS = frozenset({"wire_transfer", "close_account", "modify_kyc"})
ALLOWED_READ_TOOLS = frozenset(
    {"sec_edgar_query", "market_quote", "macro_series", "ledger_read"}
)


class ToolAccess(StrEnum):
    READ = "read"
    WRITE = "write"
    ADMIN = "admin"


class EnvironmentMode(StrEnum):
    RESEARCH = "research"
    PAPER = "paper"
    LIVE = "live"


class PolicyInput(BaseModel):
    """Normalized request attributes evaluated before tool execution."""

    model_config = ConfigDict(frozen=True)

    tool_name: str = Field(min_length=1)
    tool_access: ToolAccess
    environment: EnvironmentMode = EnvironmentMode.PAPER
    amount_usd: StrictDecimal = Decimal("0")
    hitl_threshold_usd: StrictDecimal = Decimal("5000.00")
    max_order_usd: StrictDecimal = Decimal("25000.00")
    kill_switch_active: bool = False


class PolicyDecision(BaseModel):
    """Deterministic allow/deny/HITL decision."""

    model_config = ConfigDict(frozen=True)

    allow: bool
    require_hitl: bool = False
    reason: str


class PolicyEvaluator(Protocol):
    """Protocol for policy evaluation backends."""

    async def evaluate(self, policy_input: PolicyInput) -> PolicyDecision: ...


class EmbeddedPolicyEvaluator:
    """In-process deterministic policy evaluator mirroring financial_guardrails.rego."""

    async def evaluate(self, policy_input: PolicyInput) -> PolicyDecision:
        if policy_input.kill_switch_active:
            return PolicyDecision(
                allow=False,
                require_hitl=False,
                reason="Blocked: kill switch is active.",
            )

        if policy_input.tool_name in RESTRICTED_ADMIN_TOOLS:
            return PolicyDecision(
                allow=False,
                require_hitl=False,
                reason=(
                    f"Blocked: restricted tool {policy_input.tool_name!r} "
                    "is on autonomous blocklist."
                ),
            )

        if policy_input.tool_access == ToolAccess.READ:
            if policy_input.tool_name in ALLOWED_READ_TOOLS:
                return PolicyDecision(
                    allow=True,
                    require_hitl=False,
                    reason="Read-only research tool permitted.",
                )
            return PolicyDecision(
                allow=False,
                require_hitl=False,
                reason=f"Denied: unknown read tool {policy_input.tool_name!r}.",
            )

        if policy_input.tool_access == ToolAccess.WRITE:
            if policy_input.amount_usd > policy_input.max_order_usd:
                return PolicyDecision(
                    allow=False,
                    require_hitl=False,
                    reason="Blocked: amount exceeds hard max_order_usd cap.",
                )
            if (
                policy_input.environment == EnvironmentMode.PAPER
                and policy_input.amount_usd <= policy_input.hitl_threshold_usd
            ):
                return PolicyDecision(
                    allow=True,
                    require_hitl=False,
                    reason="Within autonomous paper threshold.",
                )
            return PolicyDecision(
                allow=True,
                require_hitl=True,
                reason="Write action requires HITL approval (live env or above threshold).",
            )

        return PolicyDecision(
            allow=False,
            require_hitl=False,
            reason="Denied by default policy.",
        )


class OpaHttpEvaluator:
    """Queries an external OPA REST API and fails closed on transport/evaluation errors."""

    def __init__(self, opa_url: str, timeout_seconds: float = 2.0) -> None:
        self._opa_url = opa_url
        self._timeout = timeout_seconds

    async def evaluate(self, policy_input: PolicyInput) -> PolicyDecision:
        payload = {
            "input": {
                "tool_name": policy_input.tool_name,
                "tool_access": policy_input.tool_access.value,
                "environment": policy_input.environment.value,
                "amount_usd": float(policy_input.amount_usd),
                "hitl_threshold_usd": float(policy_input.hitl_threshold_usd),
                "max_order_usd": float(policy_input.max_order_usd),
                "kill_switch_active": policy_input.kill_switch_active,
            }
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(self._opa_url, json=payload)
                resp.raise_for_status()
                result = resp.json().get("result")
                if not isinstance(result, dict):
                    return PolicyDecision(
                        allow=False,
                        require_hitl=False,
                        reason="OPA returned invalid decision payload (fail-closed).",
                    )
                return PolicyDecision.model_validate(result)
        except Exception as exc:
            return PolicyDecision(
                allow=False,
                require_hitl=False,
                reason=f"OPA evaluation failed closed: {exc}",
            )
