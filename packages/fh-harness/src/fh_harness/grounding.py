"""Output grounding gate ensuring reported numbers map to authoritative sources."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from fh_core.idempotency import canonical_json
from fh_gateway.gateway import MCPToolResponse
from pydantic import BaseModel, ConfigDict, Field

_NUMBER_PATTERN = re.compile(r"(?<![A-Za-z0-9_.-])(?:\$)?-?\d[\d,]*(?:\.\d+)?%?(?![A-Za-z0-9_.-])")


class GroundingReport(BaseModel):
    """Deterministic verification summary for an agent's numerical claims."""

    model_config = ConfigDict(frozen=True)

    passed: bool
    ungrounded_numbers: list[str] = Field(default_factory=list)
    verified_citations: list[str] = Field(default_factory=list)


def _extract_normalized_decimals(text: str) -> set[Decimal]:
    values: set[Decimal] = set()
    for match in _NUMBER_PATTERN.findall(text):
        cleaned = match.replace("$", "").replace(",", "").replace("%", "")
        try:
            values.add(Decimal(cleaned).normalize())
        except InvalidOperation:
            continue
    return values


class OutputGroundingGate:
    """Verifies numeric outputs against tool citations and REPL-computed values."""

    def verify(
        self,
        *,
        output_text: str,
        tool_responses: list[MCPToolResponse],
        computed_values: list[Decimal],
    ) -> GroundingReport:
        """Check that every numeric literal in `output_text` is grounded in evidence."""
        grounded: set[Decimal] = {v.normalize() for v in computed_values}
        citations: list[str] = []

        for resp in tool_responses:
            citations.append(resp.citation_id)
            grounded.update(_extract_normalized_decimals(canonical_json(resp.data)))

        claimed = _extract_normalized_decimals(output_text)
        ungrounded = [
            format(num, "f")
            for num in sorted(claimed)
            if num not in grounded
        ]
        return GroundingReport(
            passed=len(ungrounded) == 0,
            ungrounded_numbers=ungrounded,
            verified_citations=citations,
        )

    @staticmethod
    def summarize_evidence(
        tool_responses: list[MCPToolResponse], computed: dict[str, Any]
    ) -> dict[str, Any]:
        """Build an auditable citation bundle alongside final outputs."""
        return {
            "citations": [
                {"citation_id": r.citation_id, "source_uri": r.source_uri, "tool": r.tool_name}
                for r in tool_responses
            ],
            "computed": {k: str(v) for k, v in computed.items()},
        }
