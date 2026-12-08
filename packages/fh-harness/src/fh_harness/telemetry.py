"""OpenTelemetry span instrumentation helpers for Financial-Harness."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span, StatusCode

_TRACER = trace.get_tracer("financial-harness")


@contextmanager
def harness_span(name: str, attributes: dict[str, Any] | None = None) -> Iterator[Span]:
    """Wrap a harness phase in an OpenTelemetry span and record errors safely."""
    with _TRACER.start_as_current_span(name) as span:
        if attributes:
            for key, value in attributes.items():
                span.set_attribute(key, value)
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(StatusCode.ERROR, str(exc))
            raise
