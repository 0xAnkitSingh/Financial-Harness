"""Resilient multi-provider structured LLM planner with automatic fallback routing."""

from __future__ import annotations

import json
from decimal import Decimal
from enum import StrEnum
from typing import Any

import httpx
from fh_core.money import StrictDecimal
from pydantic import BaseModel, ConfigDict

from fh_harness.budget import BudgetTracker
from fh_harness.loop import AgentStepProposal


class LLMProvider(StrEnum):
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"
    OPENAI = "openai"


class ModelEndpointConfig(BaseModel):
    """Provider endpoint specification and unit token pricing."""

    model_config = ConfigDict(frozen=True)

    provider: LLMProvider
    model: str
    api_key: str
    base_url: str | None = None
    input_cost_per_1k_usd: StrictDecimal = Decimal("0.003")
    output_cost_per_1k_usd: StrictDecimal = Decimal("0.015")


class ResilientLLMPlanner:
    """Routes structured AgentStepProposal requests across provider fallback chains."""

    def __init__(
        self,
        *,
        endpoints: list[ModelEndpointConfig],
        budget_tracker: BudgetTracker | None = None,
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not endpoints:
            raise ValueError("At least one ModelEndpointConfig is required.")
        self._endpoints = endpoints
        self._budget = budget_tracker
        self._timeout = timeout_seconds
        self._transport = transport

    @staticmethod
    def _build_prompt(
        objective: str,
        skill_summaries: list[dict[str, str]],
        feedback: str | None,
    ) -> str:
        schema = json.dumps(AgentStepProposal.model_json_schema(), indent=2)
        skills_text = json.dumps(skill_summaries)
        parts = [
            "You are the Financial-Harness planner. Return ONLY valid JSON matching this schema:",
            schema,
            f"Available skills (progressive disclosure): {skills_text}",
            f"Objective: {objective}",
        ]
        if feedback:
            parts.append(f"Previous attempt verification feedback: {feedback}")
        return "\n\n".join(parts)

    async def _call_endpoint(
        self,
        client: httpx.AsyncClient,
        cfg: ModelEndpointConfig,
        prompt: str,
    ) -> tuple[str, int, int]:
        if cfg.provider == LLMProvider.ANTHROPIC:
            url = (cfg.base_url or "https://api.anthropic.com") + "/v1/messages"
            resp = await client.post(
                url,
                headers={
                    "x-api-key": cfg.api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": cfg.model,
                    "max_tokens": 2048,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            text = data["content"][0]["text"]
            usage = data.get("usage", {})
            return text, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))

        if cfg.provider == LLMProvider.OPENAI:
            url = (cfg.base_url or "https://api.openai.com") + "/v1/chat/completions"
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {cfg.api_key}"},
                json={
                    "model": cfg.model,
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            usage = data.get("usage", {})
            return text, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))

        # Gemini GenerateContent REST API
        base = cfg.base_url or "https://generativelanguage.googleapis.com"
        url = f"{base}/v1beta/models/{cfg.model}:generateContent"
        resp = await client.post(
            url,
            headers={"x-goog-api-key": cfg.api_key},
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json"},
            },
        )
        resp.raise_for_status()
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        usage = data.get("usageMetadata", {})
        return (
            text,
            int(usage.get("promptTokenCount", 0)),
            int(usage.get("candidatesTokenCount", 0)),
        )

    async def plan(
        self,
        *,
        objective: str,
        skill_summaries: list[dict[str, str]],
        feedback: str | None = None,
    ) -> AgentStepProposal:
        if self._budget is not None:
            self._budget.check_available()

        prompt = self._build_prompt(objective, skill_summaries, feedback)
        errors: list[str] = []

        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            for cfg in self._endpoints:
                try:
                    raw_text, in_tok, out_tok = await self._call_endpoint(client, cfg, prompt)
                    if self._budget is not None:
                        cost = (
                            (Decimal(in_tok) / Decimal("1000")) * cfg.input_cost_per_1k_usd
                            + (Decimal(out_tok) / Decimal("1000")) * cfg.output_cost_per_1k_usd
                        )
                        self._budget.record_usage(tokens=in_tok + out_tok, cost_usd=cost)
                    parsed: dict[str, Any] = json.loads(raw_text)
                    return AgentStepProposal.model_validate(parsed)
                except Exception as exc:
                    errors.append(f"{cfg.provider.value}/{cfg.model}: {exc}")

        raise RuntimeError("All LLM planner endpoints failed: " + "; ".join(errors))
