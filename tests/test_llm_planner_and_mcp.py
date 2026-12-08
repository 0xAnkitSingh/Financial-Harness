"""Tests for ResilientLLMPlanner fallback, BudgetTracker, OPA HTTP fail-closed, and MCP client."""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest
from fh_core import AuditLedger
from fh_gateway import (
    JITCapabilityIssuer,
    MCPControlGateway,
    MCPHttpClient,
    MCPToolCallRequest,
    OpaHttpEvaluator,
    PolicyInput,
    ToolAccess,
    register_remote_mcp_tools,
)
from fh_harness import (
    BudgetExceededError,
    BudgetTracker,
    LLMProvider,
    ModelEndpointConfig,
    ResilientLLMPlanner,
    RunBudget,
)


async def test_resilient_llm_planner_fallback_and_budget_cap() -> None:
    proposal_json = json.dumps(
        {
            "selected_skills": ["xbrl-fundamental-check"],
            "tool_calls": [{"tool_name": "sec_edgar_query", "arguments": {"ticker": "MSFT"}}],
            "calculations": [],
            "draft_answer": "MSFT revenue checked.",
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "anthropic.com" in str(request.url):
            return httpx.Response(503, json={"error": "overloaded"})
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": proposal_json}]}}],
                "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 500},
            },
        )

    tracker = BudgetTracker(RunBudget(max_tokens=1500, max_cost_usd=Decimal("1.00")))
    planner = ResilientLLMPlanner(
        endpoints=[
            ModelEndpointConfig(
                provider=LLMProvider.ANTHROPIC,
                model="claude-sonnet-4",
                api_key="k1",
            ),
            ModelEndpointConfig(
                provider=LLMProvider.GEMINI,
                model="gemini-2.5-pro",
                api_key="k2",
            ),
        ],
        budget_tracker=tracker,
        transport=httpx.MockTransport(handler),
    )

    proposal = await planner.plan(
        objective="Check MSFT",
        skill_summaries=[{"name": "xbrl-fundamental-check", "description": "Check XBRL"}],
    )
    assert proposal.draft_answer == "MSFT revenue checked."
    assert tracker.tokens_used == 1000

    # Next call pushes total tokens to 2000 > 1500 -> BudgetExceededError
    with pytest.raises(RuntimeError, match="Token budget exceeded"):
        await planner.plan(objective="Check MSFT again", skill_summaries=[])

    with pytest.raises(BudgetExceededError):
        tracker.check_available()


async def test_mcp_http_client_discovers_and_executes_via_gateway() -> None:
    def mcp_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body["method"] == "tools/list":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"tools": [{"name": "sec_edgar_query"}]},
                },
            )
        if body["method"] == "tools/call":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"ticker": body["params"]["arguments"]["ticker"], "eps": "11.80"},
                },
            )
        return httpx.Response(404)

    client = MCPHttpClient(
        endpoint_url="https://mcp.example.internal/rpc",
        transport=httpx.MockTransport(mcp_handler),
    )
    audit = AuditLedger()
    gw = MCPControlGateway(
        audit_ledger=audit,
        jit_issuer=JITCapabilityIssuer(secret="mcp-client-secret-012345"),
    )
    registered = await register_remote_mcp_tools(
        gateway=gw,
        client=client,
        access_overrides={"sec_edgar_query": ToolAccess.READ},
    )
    assert registered == ["sec_edgar_query"]

    resp = await gw.invoke(
        MCPToolCallRequest(
            run_id="run-mcp-1",
            principal="analyst",
            tool_name="sec_edgar_query",
            arguments={"ticker": "MSFT"},
        )
    )
    assert resp.data["eps"] == "11.80"
    assert audit.verify_chain() is True


async def test_opa_http_evaluator_fails_closed_on_unreachable_sidecar() -> None:
    opa = OpaHttpEvaluator(
        "http://127.0.0.1:59999/v1/data/financial/guardrails/decision",
        timeout_seconds=0.2,
    )
    decision = await opa.evaluate(
        PolicyInput(tool_name="sec_edgar_query", tool_access=ToolAccess.READ)
    )
    assert decision.allow is False
    assert "fail" in decision.reason.lower()
