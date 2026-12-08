"""Lightweight Prometheus-compatible metrics registry."""

from __future__ import annotations

from collections import Counter


class MetricsRegistry:
    """Thread-safe-style counter and gauge registry emitting Prometheus text exposition."""

    def __init__(self) -> None:
        self.requests_total: Counter[tuple[str, str, int]] = Counter()
        self.hitl_decisions_total: Counter[str] = Counter()
        self.kill_switch_active: int = 0
        self.audit_events_total: int = 0

    def record_request(self, method: str, path: str, status_code: int) -> None:
        self.requests_total[(method, path, status_code)] += 1

    def render_prometheus(self) -> str:
        lines = [
            "# HELP fh_api_requests_total Total HTTP requests handled by fh-api",
            "# TYPE fh_api_requests_total counter",
        ]
        for (method, path, status), count in sorted(self.requests_total.items()):
            lines.append(
                f'fh_api_requests_total{{method="{method}",'
                f'path="{path}",status="{status}"}} {count}'
            )

        lines.extend(
            [
                "# HELP fh_kill_switch_active 1 if the gateway kill switch is active, else 0",
                "# TYPE fh_kill_switch_active gauge",
                f"fh_kill_switch_active {self.kill_switch_active}",
                "# HELP fh_audit_events_total Total events recorded in the audit ledger",
                "# TYPE fh_audit_events_total gauge",
                f"fh_audit_events_total {self.audit_events_total}",
                "# HELP fh_hitl_decisions_total Total HITL approval/rejection decisions",
                "# TYPE fh_hitl_decisions_total counter",
            ]
        )
        for outcome, count in sorted(self.hitl_decisions_total.items()):
            lines.append(f'fh_hitl_decisions_total{{outcome="{outcome}"}} {count}')
        return "\n".join(lines) + "\n"
