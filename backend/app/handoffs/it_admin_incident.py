"""Signed Phase 3 QA-to-IT-Admin incident handoff emitter and verifier."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import socket
import threading
import time
import uuid
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import urlparse

import httpx
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.core.observability import MetricsRegistry

WORKFLOW_NAME: Final = "qa-to-it-admin"
SCHEMA_VERSION: Final = "1.0"
EVENT_TYPE: Final = "qa.release.incident.v1"
SOURCE_AGENT: Final = "ai-qa-release-engineer"
TARGET_AGENT: Final = "ai-it-admin"

SIGNATURE_HEADER = "X-Workforce-Signature"
TIMESTAMP_HEADER = "X-Workforce-Timestamp"
DELIVERY_ID_HEADER = "X-Workforce-Delivery-Id"
CORRELATION_ID_HEADER = "X-Workforce-Correlation-Id"
SIGNATURE_PREFIX = "v1="
DEFAULT_REPLAY_WINDOW_SECONDS = 300
ROLLBACK_POLICY_RULE = "PROD_ROLLBACK_IT_LEAD_REQUIRED"
ROLLBACK_REQUIRED_ROLE = "it-lead"

_ALWAYS_BLOCKED_HOSTS = {
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "169.254.169.254",
    "169.254.170.2",
    "fd00:ec2::254",
}

_PRIVATE_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "0.0.0.0",
}


class SignatureVerificationError(ValueError):
    """Raised when timestamp-bound HMAC-SHA256 verification fails."""


class HandoffSSRFError(ValueError):
    """Raised when a handoff target URL violates SSRF protection rules."""


class ContractSchemaError(ValueError):
    """Raised when an incident envelope violates qa_release_incident.v1.json."""


class HITLConflictDetail(BaseModel):
    """Structured HTTP 409 detail returned when production rollback requires IT Lead sign-off."""

    workflow: str = WORKFLOW_NAME
    policy_rule: str = ROLLBACK_POLICY_RULE
    required_role: str = ROLLBACK_REQUIRED_ROLE
    hitl_ticket_id: str
    delivery_id: str
    correlation_id: str
    incident_id: str
    reason: str


class ProductionRollbackHITLRequiredError(RuntimeError):
    """Raised when production rollback lacks valid IT Lead HITL approval (HTTP 409)."""

    def __init__(self, detail: HITLConflictDetail) -> None:
        super().__init__(detail.reason)
        self.detail = detail


class HITLApprovalPayload(BaseModel):
    """Human-in-the-Loop approval metadata matching qa_release_incident.v1.json."""

    model_config = ConfigDict(extra="forbid")

    approver_id: str = Field(..., min_length=2, max_length=128)
    approver_role: str = Field(..., min_length=2, max_length=64)
    approved_at: str = Field(..., min_length=10, max_length=64)
    ticket_id: str = Field(..., min_length=3, max_length=64)
    rationale: str | None = Field(default=None, max_length=500)


class QAReleaseIncidentPayload(BaseModel):
    """Canonical QA release incident payload matching qa_release_incident.v1.json."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str = Field(..., pattern=r"^INC-[0-9]{4,10}$")
    release_version: str = Field(..., min_length=2, max_length=64)
    service_name: str = Field(..., min_length=2, max_length=128)
    environment: Literal["staging", "canary", "production"]
    severity: Literal["SEV1", "SEV2", "SEV3", "SEV4"]
    triggered_by: str = Field(..., min_length=2, max_length=128)
    recommended_action: Literal["triage", "scale_out", "feature_flag_disable", "rollback"]
    runbook_id: str = Field(..., min_length=3, max_length=128)
    error_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    failing_checks: list[str] = Field(..., min_length=1)


class QAReleaseIncidentEnvelope(BaseModel):
    """Canonical signed envelope emitted to ai-it-admin / ai-workforce-platform."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = SCHEMA_VERSION
    event_type: Literal["qa.release.incident.v1"] = EVENT_TYPE
    delivery_id: str = Field(..., min_length=8, max_length=128)
    correlation_id: str = Field(..., min_length=4, max_length=128)
    source_agent: Literal["ai-qa-release-engineer"] = SOURCE_AGENT
    target_agent: Literal["ai-it-admin"] = TARGET_AGENT
    occurred_at: str = Field(..., min_length=10, max_length=64)
    approval: HITLApprovalPayload | None = None
    payload: QAReleaseIncidentPayload


class IncidentHandoffDispatchRequest(BaseModel):
    """API request body for emitting a signed QA-to-IT-Admin incident handoff."""

    model_config = ConfigDict(extra="forbid")

    delivery_id: str | None = Field(default=None, min_length=8, max_length=128)
    correlation_id: str | None = Field(default=None, min_length=4, max_length=128)
    occurred_at: str | None = Field(default=None, min_length=10, max_length=64)
    target_url: str | None = Field(default=None, min_length=8, max_length=1024)
    dry_run: bool = False
    approval: HITLApprovalPayload | None = None
    payload: QAReleaseIncidentPayload


class IncidentHandoffDispatchResponse(BaseModel):
    """Response summarizing signed QA-to-IT-Admin handoff dispatch status."""

    dispatched: bool
    mode: Literal["live", "dry_run"]
    workflow: str = WORKFLOW_NAME
    event_type: str = EVENT_TYPE
    delivery_id: str
    correlation_id: str
    target_url: str
    idempotent_replay: bool = False
    http_status: int | None = None
    timestamp_header: str
    signature_header: str
    payload_sha256: str
    envelope: QAReleaseIncidentEnvelope
    downstream_response: dict[str, Any] = Field(default_factory=dict)


class IncidentContractResponse(BaseModel):
    """Canonical contract schema and signing protocol metadata."""

    workflow: str = WORKFLOW_NAME
    schema_version: str = SCHEMA_VERSION
    event_type: str = EVENT_TYPE
    source_agent: str = SOURCE_AGENT
    target_agent: str = TARGET_AGENT
    timestamp_header: str = TIMESTAMP_HEADER
    signature_header: str = SIGNATURE_HEADER
    signature_prefix: str = SIGNATURE_PREFIX
    replay_window_seconds: int = DEFAULT_REPLAY_WINDOW_SECONDS
    hitl_policy_rule: str = ROLLBACK_POLICY_RULE
    hitl_required_role: str = ROLLBACK_REQUIRED_ROLE
    schema_document: dict[str, Any]


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def resolve_contract_path() -> Path:
    """Resolve canonical contracts/qa_release_incident.v1.json or packaged fallback."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / "contracts" / "qa_release_incident.v1.json",
        here.parent / "contracts" / "qa_release_incident.v1.json",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(
        "Canonical contract 'contracts/qa_release_incident.v1.json' could not be located."
    )


@lru_cache(maxsize=1)
def load_qa_release_incident_contract() -> dict[str, Any]:
    """Load and verify the Draft 2020-12 JSON Schema for qa_release_incident.v1.json."""
    contract_path = resolve_contract_path()
    schema_data: dict[str, Any] = json.loads(contract_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema_data)
    return schema_data


@lru_cache(maxsize=1)
def _get_contract_validator() -> Draft202012Validator:
    return Draft202012Validator(
        load_qa_release_incident_contract(),
        format_checker=FormatChecker(),
    )


def validate_incident_envelope(envelope_dict: dict[str, Any]) -> list[str]:
    """Validate an envelope dictionary against canonical qa_release_incident.v1.json."""
    validator = _get_contract_validator()
    errors = sorted(validator.iter_errors(envelope_dict), key=lambda err: list(err.path))
    return [
        f"{'.'.join(str(part) for part in err.path) or '<root>'}: {err.message}"
        for err in errors
    ]


def _compute_hmac_digest(raw_body: bytes, secret: str, timestamp: int) -> str:
    if not secret:
        raise ValueError("Workforce handoff signing secret must not be empty.")
    signing_input = f"{timestamp}.".encode() + raw_body
    return hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).hexdigest()


def sign_workforce_payload(
    raw_body: bytes,
    secret: str,
    timestamp: int | None = None,
) -> tuple[str, str]:
    """Compute timestamp-bound HMAC-SHA256 (`{timestamp}.{raw_body}`) signature headers."""
    ts = int(time.time()) if timestamp is None else int(timestamp)
    digest = _compute_hmac_digest(raw_body, secret, ts)
    return str(ts), f"{SIGNATURE_PREFIX}{digest}"


def build_workforce_headers(
    raw_body: bytes,
    secret: str,
    *,
    delivery_id: str | None = None,
    correlation_id: str | None = None,
    timestamp: int | None = None,
) -> dict[str, str]:
    """Build HTTP headers for a signed inter-agent workforce handoff request."""
    ts_header, sig_header = sign_workforce_payload(raw_body, secret, timestamp=timestamp)
    headers = {
        TIMESTAMP_HEADER: ts_header,
        SIGNATURE_HEADER: sig_header,
        "Content-Type": "application/json",
    }
    if delivery_id:
        headers[DELIVERY_ID_HEADER] = delivery_id
    if correlation_id:
        headers[CORRELATION_ID_HEADER] = correlation_id
    return headers


def verify_workforce_signature(
    raw_body: bytes,
    secret: str,
    timestamp_header: str | None,
    signature_header: str | None,
    *,
    now: int | None = None,
    max_age_seconds: int = DEFAULT_REPLAY_WINDOW_SECONDS,
) -> int:
    """Verify timestamp-bound HMAC-SHA256 signature with constant-time comparison."""
    if not timestamp_header or not signature_header:
        raise SignatureVerificationError(
            f"Missing required headers: {TIMESTAMP_HEADER} and {SIGNATURE_HEADER}."
        )
    try:
        ts = int(timestamp_header.strip())
    except ValueError as exc:
        raise SignatureVerificationError(
            f"Invalid integer timestamp in {TIMESTAMP_HEADER}: {timestamp_header!r}."
        ) from exc

    current_ts = int(time.time()) if now is None else int(now)
    drift = abs(current_ts - ts)
    if drift > max_age_seconds:
        raise SignatureVerificationError(
            f"Timestamp {ts} is outside the {max_age_seconds}s replay window (drift={drift}s)."
        )

    sig_value = signature_header.strip()
    if not sig_value.startswith(SIGNATURE_PREFIX):
        raise SignatureVerificationError(
            f"Signature header must start with {SIGNATURE_PREFIX!r}."
        )

    provided_digest = sig_value[len(SIGNATURE_PREFIX) :]
    expected_digest = _compute_hmac_digest(raw_body, secret, ts)
    if not hmac.compare_digest(provided_digest, expected_digest):
        raise SignatureVerificationError("HMAC-SHA256 signature mismatch.")
    return ts


def _check_ip_allowed(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private_targets: bool,
    original_host: str,
) -> None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        raise HandoffSSRFError(
            f"Target host '{original_host}' resolved to blocked address '{ip}'."
        )
    if not allow_private_targets and (ip.is_private or ip.is_loopback):
        raise HandoffSSRFError(
            f"Target host '{original_host}' resolved to private/loopback address '{ip}'."
        )


def validate_handoff_target_url(
    target_url: str,
    *,
    allow_private_targets: bool = False,
) -> str:
    """Validate an outbound inter-agent handoff URL against SSRF and unsafe targets."""
    cleaned = target_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise HandoffSSRFError(
            f"Unsupported handoff URL scheme '{parsed.scheme}'; only http/https are allowed."
        )
    if parsed.username or parsed.password:
        raise HandoffSSRFError("Handoff target URL must not embed credentials.")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise HandoffSSRFError("Handoff target URL must include a valid hostname.")
    if host in _ALWAYS_BLOCKED_HOSTS:
        raise HandoffSSRFError(f"Handoff target host '{host}' is blocked by SSRF protection.")
    if not allow_private_targets and (
        host in _PRIVATE_HOSTNAMES or host.endswith(".localhost")
    ):
        raise HandoffSSRFError(f"Handoff target host '{host}' is blocked by SSRF protection.")

    try:
        direct_ip = ipaddress.ip_address(host)
    except ValueError:
        direct_ip = None

    if direct_ip is not None:
        _check_ip_allowed(
            direct_ip,
            allow_private_targets=allow_private_targets,
            original_host=host,
        )
        return cleaned

    # If DNS resolves locally (e.g., /etc/hosts or cluster DNS), enforce IP guardrails.
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except OSError:
        return cleaned

    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        resolved_str = str(sockaddr[0])
        try:
            resolved_ip = ipaddress.ip_address(resolved_str)
        except ValueError:
            continue
        _check_ip_allowed(
            resolved_ip,
            allow_private_targets=allow_private_targets,
            original_host=host,
        )
    return cleaned


def serialize_envelope(envelope: QAReleaseIncidentEnvelope) -> bytes:
    """Serialize an incident envelope canonically for deterministic HMAC-SHA256 signing."""
    data = envelope.model_dump(mode="json", exclude_none=True)
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")


class ITAdminIncidentDispatcher:
    """Stateful, idempotent, SSRF-guarded, signed QA-to-IT-Admin incident handoff dispatcher."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._lock = threading.Lock()
        self._idempotency_by_delivery: dict[str, IncidentHandoffDispatchResponse] = {}
        self._idempotency_by_correlation: dict[str, IncidentHandoffDispatchResponse] = {}
        self._pending_hitl_tickets: dict[str, str] = {}

    def pending_hitl_count(self) -> int:
        with self._lock:
            return len(self._pending_hitl_tickets)

    def _enforce_production_rollback_hitl(
        self,
        envelope: QAReleaseIncidentEnvelope,
        metrics: MetricsRegistry | None,
    ) -> None:
        inc = envelope.payload
        if not (inc.environment == "production" and inc.recommended_action == "rollback"):
            return

        approval = envelope.approval
        sod_violation = (
            approval is not None
            and approval.approver_id.strip().lower() == inc.triggered_by.strip().lower()
        )
        role_mismatch = (
            approval is not None
            and approval.approver_role.strip().lower() != ROLLBACK_REQUIRED_ROLE
        )
        if approval is None or sod_violation or role_mismatch:
            with self._lock:
                ticket_id = self._pending_hitl_tickets.get(envelope.correlation_id)
                if ticket_id is None:
                    ticket_id = f"HITL-{uuid.uuid4().hex[:8].upper()}"
                    self._pending_hitl_tickets[envelope.correlation_id] = ticket_id
                pending_count = len(self._pending_hitl_tickets)

            if approval is not None and sod_violation:
                reason = (
                    f"Segregation of Duties violation: approver_id '{approval.approver_id}' "
                    f"cannot match triggered_by '{inc.triggered_by}' for production rollback "
                    f"of {inc.service_name} ({inc.release_version})."
                )
            elif approval is not None and role_mismatch:
                reason = (
                    f"Insufficient approval role '{approval.approver_role}'; "
                    f"production rollback requires '{ROLLBACK_REQUIRED_ROLE}' sign-off."
                )
            else:
                reason = (
                    f"Production rollback for {inc.service_name} ({inc.release_version}) "
                    f"under runbook {inc.runbook_id} requires '{ROLLBACK_REQUIRED_ROLE}' "
                    "HITL approval before dispatch."
                )

            if metrics is not None:
                metrics.record_handoff(WORKFLOW_NAME, TARGET_AGENT, "hitl_blocked")
                metrics.set_handoff_hitl_pending(
                    WORKFLOW_NAME, ROLLBACK_REQUIRED_ROLE, pending_count
                )

            raise ProductionRollbackHITLRequiredError(
                HITLConflictDetail(
                    hitl_ticket_id=ticket_id,
                    delivery_id=envelope.delivery_id,
                    correlation_id=envelope.correlation_id,
                    incident_id=inc.incident_id,
                    reason=reason,
                )
            )

        with self._lock:
            self._pending_hitl_tickets.pop(envelope.correlation_id, None)
            pending_count = len(self._pending_hitl_tickets)
        if metrics is not None:
            metrics.set_handoff_hitl_pending(
                WORKFLOW_NAME, ROLLBACK_REQUIRED_ROLE, pending_count
            )

    async def dispatch(
        self,
        req: IncidentHandoffDispatchRequest,
        *,
        settings: Settings,
        metrics: MetricsRegistry | None = None,
        timestamp_override: int | None = None,
    ) -> IncidentHandoffDispatchResponse:
        """Validate, HITL-gate, SSRF-check, sign, and dispatch a QA release incident handoff."""
        delivery_id = (req.delivery_id or f"del-{uuid.uuid4().hex[:16]}").strip()
        correlation_id = (
            req.correlation_id or f"corr-{req.payload.incident_id.lower()}"
        ).strip()
        occurred_at = (req.occurred_at or _utc_now_iso()).strip()

        envelope = QAReleaseIncidentEnvelope(
            delivery_id=delivery_id,
            correlation_id=correlation_id,
            occurred_at=occurred_at,
            approval=req.approval,
            payload=req.payload,
        )

        # 1. Validate canonical JSON Schema (qa_release_incident.v1.json)
        envelope_dict = envelope.model_dump(mode="json", exclude_none=True)
        schema_errors = validate_incident_envelope(envelope_dict)
        if schema_errors:
            if metrics is not None:
                metrics.record_handoff(WORKFLOW_NAME, TARGET_AGENT, "schema_invalid")
            raise ContractSchemaError(
                "Incident envelope failed canonical schema validation: "
                + "; ".join(schema_errors)
            )

        # 2. Validate outbound target URL against SSRF BEFORE any network call
        raw_target_url = (req.target_url or settings.it_admin_handoff_url).strip()
        try:
            target_url = validate_handoff_target_url(
                raw_target_url,
                allow_private_targets=settings.workforce_handoff_allow_private_targets,
            )
        except HandoffSSRFError:
            if metrics is not None:
                metrics.record_handoff(WORKFLOW_NAME, TARGET_AGENT, "ssrf_blocked")
            raise

        # 3. Check idempotency ledger by delivery_id or correlation_id
        with self._lock:
            existing = self._idempotency_by_delivery.get(
                delivery_id
            ) or self._idempotency_by_correlation.get(correlation_id)
        if existing is not None:
            if metrics is not None:
                metrics.record_handoff(WORKFLOW_NAME, TARGET_AGENT, "idempotent_replay")
            return existing.model_copy(update={"idempotent_replay": True})

        # 4. Enforce HTTP 409 HITL gate for production rollbacks
        self._enforce_production_rollback_hitl(envelope, metrics)

        # 5. Sign canonical raw body using timestamp-bound HMAC-SHA256
        raw_body = serialize_envelope(envelope)
        headers = build_workforce_headers(
            raw_body,
            settings.workforce_handoff_signing_secret,
            delivery_id=delivery_id,
            correlation_id=correlation_id,
            timestamp=timestamp_override,
        )
        payload_sha256 = hashlib.sha256(raw_body).hexdigest()

        if req.dry_run:
            result = IncidentHandoffDispatchResponse(
                dispatched=True,
                mode="dry_run",
                delivery_id=delivery_id,
                correlation_id=correlation_id,
                target_url=target_url,
                idempotent_replay=False,
                http_status=None,
                timestamp_header=headers[TIMESTAMP_HEADER],
                signature_header=headers[SIGNATURE_HEADER],
                payload_sha256=payload_sha256,
                envelope=envelope,
                downstream_response={"dry_run": True},
            )
            with self._lock:
                self._idempotency_by_delivery[delivery_id] = result
                self._idempotency_by_correlation[correlation_id] = result
            if metrics is not None:
                metrics.record_handoff(WORKFLOW_NAME, TARGET_AGENT, "dry_run")
            return result

        # 6. Dispatch over async httpx with redirects disabled (prevents redirect SSRF)
        async with httpx.AsyncClient(
            timeout=settings.workforce_handoff_timeout_seconds,
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            response = await client.post(target_url, content=raw_body, headers=headers)

        downstream_json: dict[str, Any]
        try:
            parsed_body = response.json()
            downstream_json = (
                parsed_body if isinstance(parsed_body, dict) else {"body": parsed_body}
            )
        except Exception:
            downstream_json = {"raw_text": response.text[:500]}

        if response.status_code >= 400:
            if metrics is not None:
                metrics.record_handoff(WORKFLOW_NAME, TARGET_AGENT, "failed")
            response.raise_for_status()

        result = IncidentHandoffDispatchResponse(
            dispatched=True,
            mode="live",
            delivery_id=delivery_id,
            correlation_id=correlation_id,
            target_url=target_url,
            idempotent_replay=False,
            http_status=response.status_code,
            timestamp_header=headers[TIMESTAMP_HEADER],
            signature_header=headers[SIGNATURE_HEADER],
            payload_sha256=payload_sha256,
            envelope=envelope,
            downstream_response=downstream_json,
        )
        with self._lock:
            self._idempotency_by_delivery[delivery_id] = result
            self._idempotency_by_correlation[correlation_id] = result
        if metrics is not None:
            metrics.record_handoff(WORKFLOW_NAME, TARGET_AGENT, "dispatched")
        return result
