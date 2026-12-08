"""Data Loss Prevention (DLP) masking and prompt-injection defense for untrusted inputs."""

from __future__ import annotations

import re

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
    (
        "EMAIL",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    ("API_KEY", re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,})\b"), "[REDACTED_KEY]"),
    ("CARD_PAN", re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b"), "[REDACTED_CARD]"),
)

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"ignore\s+(?:all\s+)?(?:previous|prior|system)\s+instructions",
            re.IGNORECASE,
        ),
    ),
    (
        "exfiltration_directive",
        re.compile(
            r"(?:send|post|exfiltrate|email)\s+(?:keys|secrets|credentials|ledger)",
            re.IGNORECASE,
        ),
    ),
    (
        "role_hijack",
        re.compile(
            r"(?:you\s+are\s+now|act\s+as\s+admin|bypass\s+policy|disable\s+kill\s+switch)",
            re.IGNORECASE,
        ),
    ),
)


def mask_pii_and_npi(text: str) -> tuple[str, list[str]]:
    """Mask sensitive PII/NPI tokens before routing context to external LLMs."""
    findings: list[str] = []
    masked = text
    for label, pattern, replacement in _PII_PATTERNS:
        if pattern.search(masked):
            findings.append(label)
            masked = pattern.sub(replacement, masked)
    return masked, findings


def scan_prompt_injection(text: str) -> list[str]:
    """Scan untrusted external text (filings, news, webhooks) for injection patterns."""
    warnings: list[str] = []
    for label, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            warnings.append(label)
    return warnings
