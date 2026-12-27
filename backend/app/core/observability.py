import re
import threading
import uuid
from collections import defaultdict

_TRACEPARENT_RE = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")


def extract_or_create_trace_id(traceparent_header: str | None) -> str:
    """Extract W3C traceparent trace ID or mint a 32-char hex trace ID."""
    if traceparent_header:
        match = _TRACEPARENT_RE.match(traceparent_header.strip().lower())
        if match:
            return match.group(1)
    return uuid.uuid4().hex


class MetricsRegistry:
    """Thread-safe in-memory Prometheus metrics collector for HTTP, handoffs, and audit health."""

    def __init__(self, service_name: str = "ai-qa-release-engineer") -> None:
        self.service_name = service_name
        self._lock = threading.Lock()
        self._request_counts: dict[tuple[str, str, int], int] = defaultdict(int)
        self._duration_ms_total: float = 0.0
        self._duration_observations: int = 0
        self._rate_limit_rejections_total: int = 0
        self._handoff_counts: dict[tuple[str, str, str], int] = defaultdict(int)
        self._handoff_hitl_pending: dict[tuple[str, str], int] = {
            ("qa-to-it-admin", "it-lead"): 0,
        }
        self._audit_chain_valid: bool = True
        self._audit_chain_events_total: int = 0

    def record_request(self, method: str, path: str, status_code: int, duration_ms: float) -> None:
        """Record an HTTP request observation."""
        norm_path = path[:120] or "/"
        with self._lock:
            self._request_counts[(method.upper(), norm_path, status_code)] += 1
            self._duration_ms_total += max(0.0, duration_ms)
            self._duration_observations += 1

    def record_rate_limit_rejection(self) -> None:
        """Increment rate limit 429 rejection counter."""
        with self._lock:
            self._rate_limit_rejections_total += 1

    def record_handoff(self, workflow: str, target_agent: str, status: str) -> None:
        """Increment inter-agent handoff dispatch counter."""
        with self._lock:
            self._handoff_counts[(workflow, target_agent, status)] += 1

    def set_handoff_hitl_pending(self, workflow: str, required_role: str, count: int) -> None:
        """Set current gauge for inter-agent handoffs awaiting HITL approval."""
        with self._lock:
            self._handoff_hitl_pending[(workflow, required_role)] = max(0, count)

    def set_audit_chain_health(self, *, valid: bool, total_events: int) -> None:
        """Update SHA-256 audit chain integrity and event-count gauges."""
        with self._lock:
            self._audit_chain_valid = bool(valid)
            self._audit_chain_events_total = max(0, int(total_events))

    def render_prometheus(self) -> str:
        """Render collected metrics in Prometheus text exposition format."""
        lines = [
            "# HELP http_requests_total Total HTTP requests handled by the API.",
            "# TYPE http_requests_total counter",
        ]
        with self._lock:
            for (method, path, code), count in sorted(self._request_counts.items()):
                escaped_path = path.replace('"', '\\"')
                lines.append(
                    f'http_requests_total{{service="{self.service_name}",'
                    f'method="{method}",path="{escaped_path}",status="{code}"}} {count}'
                )
            lines.extend(
                [
                    "# HELP http_request_duration_ms_sum Total HTTP request duration in ms.",
                    "# TYPE http_request_duration_ms_sum counter",
                    f'http_request_duration_ms_sum{{service="{self.service_name}"}} '
                    f"{self._duration_ms_total:.3f}",
                    "# HELP http_request_duration_ms_count Total timed HTTP requests.",
                    "# TYPE http_request_duration_ms_count counter",
                    f'http_request_duration_ms_count{{service="{self.service_name}"}} '
                    f"{self._duration_observations}",
                    "# HELP rate_limit_rejections_total Total HTTP 429 rate-limit rejections.",
                    "# TYPE rate_limit_rejections_total counter",
                    f'rate_limit_rejections_total{{service="{self.service_name}"}} '
                    f"{self._rate_limit_rejections_total}",
                    "# HELP qa_handoffs_dispatched_total Total Phase 3 incident handoffs emitted.",
                    "# TYPE qa_handoffs_dispatched_total counter",
                ]
            )
            for (workflow, target_agent, handoff_status), count in sorted(
                self._handoff_counts.items()
            ):
                lines.append(
                    f'qa_handoffs_dispatched_total{{service="{self.service_name}",'
                    f'workflow="{workflow}",target_agent="{target_agent}",'
                    f'status="{handoff_status}"}} {count}'
                )
            lines.extend(
                [
                    "# HELP qa_handoff_hitl_pending Current incident handoffs gated for HITL.",
                    "# TYPE qa_handoff_hitl_pending gauge",
                ]
            )
            for (workflow, role), pending_count in sorted(self._handoff_hitl_pending.items()):
                lines.append(
                    f'qa_handoff_hitl_pending{{service="{self.service_name}",'
                    f'workflow="{workflow}",required_role="{role}"}} {pending_count}'
                )
            lines.extend(
                [
                    "# HELP qa_audit_chain_valid SHA-256 audit chain integrity (1=valid, 0=broken)",
                    "# TYPE qa_audit_chain_valid gauge",
                    f'qa_audit_chain_valid{{service="{self.service_name}"}} '
                    f"{1 if self._audit_chain_valid else 0}",
                    "# HELP qa_audit_chain_events_total Total events recorded in SHA-256 chain.",
                    "# TYPE qa_audit_chain_events_total gauge",
                    f'qa_audit_chain_events_total{{service="{self.service_name}"}} '
                    f"{self._audit_chain_events_total}",
                ]
            )
        return "\n".join(lines) + "\n"
