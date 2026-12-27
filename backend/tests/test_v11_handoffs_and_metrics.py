import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from app.db.models import AuditEvent
from app.handoffs.it_admin_incident import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    HandoffSSRFError,
    ITAdminIncidentDispatcher,
    SignatureVerificationError,
    load_qa_release_incident_contract,
    sign_workforce_payload,
    validate_handoff_target_url,
    validate_incident_envelope,
    verify_workforce_signature,
)
from app.jobs.worker import WORKER_SCHEDULES, run_scheduled_job
from tests.conftest import (
    QA_ENGINEER_HEADERS,
    RELEASE_MANAGER_HEADERS,
    VIEWER_HEADERS,
    make_test_app,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _sample_incident_payload(
    *,
    incident_id: str = "INC-20260777",
    environment: str = "production",
    recommended_action: str = "rollback",
    triggered_by: str = "qa.release.bot",
) -> dict[str, object]:
    return {
        "incident_id": incident_id,
        "release_version": "v2.14.0",
        "service_name": "checkout-api",
        "environment": environment,
        "severity": "SEV1",
        "triggered_by": triggered_by,
        "recommended_action": recommended_action,
        "runbook_id": "RB-ROLLBACK-CHECKOUT",
        "error_rate_pct": 5.4,
        "failing_checks": [
            "synthetic_checkout_flow",
            "payment_webhook_5xx_spike",
        ],
    }


def test_contract_schema_parity_and_validation() -> None:
    root_contract_path = _REPO_ROOT / "contracts" / "qa_release_incident.v1.json"
    packaged_contract_path = (
        _REPO_ROOT / "backend" / "app" / "handoffs" / "contracts" / "qa_release_incident.v1.json"
    )
    assert root_contract_path.is_file()
    assert packaged_contract_path.is_file()

    root_schema = json.loads(root_contract_path.read_text(encoding="utf-8"))
    packaged_schema = json.loads(packaged_contract_path.read_text(encoding="utf-8"))
    loaded_schema = load_qa_release_incident_contract()

    assert root_schema == packaged_schema
    assert loaded_schema == root_schema
    assert root_schema["properties"]["event_type"]["const"] == "qa.release.incident.v1"
    assert root_schema["properties"]["source_agent"]["const"] == "ai-qa-release-engineer"
    assert root_schema["properties"]["target_agent"]["const"] == "ai-it-admin"

    valid_envelope = {
        "schema_version": "1.0",
        "event_type": "qa.release.incident.v1",
        "delivery_id": "del-qa-incident-0001",
        "correlation_id": "corr-inc-20260777",
        "source_agent": "ai-qa-release-engineer",
        "target_agent": "ai-it-admin",
        "occurred_at": "2026-12-27T22:00:00Z",
        "payload": _sample_incident_payload(),
    }
    assert validate_incident_envelope(valid_envelope) == []

    invalid_envelope = {**valid_envelope, "unexpected_field": True}
    errors = validate_incident_envelope(invalid_envelope)
    assert errors


def test_hmac_sha256_signing_and_replay_window_verification() -> None:
    secret = "test-workforce-signing-secret-32bytes"
    raw_body = b'{"event_type":"qa.release.incident.v1","incident_id":"INC-20260777"}'
    ts_str, sig = sign_workforce_payload(raw_body, secret, timestamp=1_700_000_000)

    assert ts_str == "1700000000"
    assert sig.startswith("v1=")
    assert (
        verify_workforce_signature(
            raw_body,
            secret,
            ts_str,
            sig,
            now=1_700_000_120,
            max_age_seconds=300,
        )
        == 1_700_000_000
    )

    # Expired outside replay window
    with pytest.raises(SignatureVerificationError, match="replay window"):
        verify_workforce_signature(
            raw_body,
            secret,
            ts_str,
            sig,
            now=1_700_000_500,
            max_age_seconds=300,
        )

    # Tampered body
    with pytest.raises(SignatureVerificationError, match="mismatch"):
        verify_workforce_signature(
            raw_body + b" ",
            secret,
            ts_str,
            sig,
            now=1_700_000_010,
        )

    # Wrong secret
    with pytest.raises(SignatureVerificationError, match="mismatch"):
        verify_workforce_signature(
            raw_body,
            "wrong-secret",
            ts_str,
            sig,
            now=1_700_000_010,
        )

    # Missing headers / bad prefix
    with pytest.raises(SignatureVerificationError, match="Missing required headers"):
        verify_workforce_signature(raw_body, secret, None, sig)
    with pytest.raises(SignatureVerificationError, match="must start with"):
        verify_workforce_signature(raw_body, secret, ts_str, "sha256=deadbeef", now=1_700_000_010)


@pytest.mark.parametrize(
    "blocked_url",
    [
        "file:///etc/passwd",
        "ftp://it-admin.example.com/handoff",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://127.0.0.1:8000/api/v1/handoffs/qa-to-it-admin",
        "http://localhost:8000/api/v1/handoffs/qa-to-it-admin",
        "http://10.0.0.15/internal",
        "http://192.168.1.10/internal",
        "http://[::1]:8000/handoff",
        "https://user:pass@it-admin.example.com/handoff",
    ],
)
def test_ssrf_guard_blocks_unsafe_handoff_targets(blocked_url: str) -> None:
    with pytest.raises(HandoffSSRFError):
        validate_handoff_target_url(blocked_url)


@pytest.mark.asyncio
async def test_handoff_contract_hitl_409_signing_ssrf_and_idempotency(tmp_path: Path) -> None:
    signing_secret = "unit-test-workforce-handoff-secret-32bytes"
    captured_requests: list[httpx.Request] = []

    def _mock_receiver(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        # Verify signed headers directly on receiver side
        ts = request.headers.get(TIMESTAMP_HEADER)
        sig = request.headers.get(SIGNATURE_HEADER)
        verify_workforce_signature(request.content, signing_secret, ts, sig)
        body_json = json.loads(request.content.decode("utf-8"))
        assert validate_incident_envelope(body_json) == []
        return httpx.Response(
            200,
            json={
                "workflow": "qa-to-it-admin",
                "action_taken": "production_rollback_executed",
                "incident_id": body_json["payload"]["incident_id"],
            },
        )

    app = make_test_app(
        tmp_path,
        workforce_handoff_signing_secret=signing_secret,
        it_admin_handoff_url="https://ai-it-admin.example.com/api/v1/handoffs/qa-to-it-admin",
    )
    app.state.it_admin_dispatcher = ITAdminIncidentDispatcher(
        transport=httpx.MockTransport(_mock_receiver)
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Verify version 1.1.0 on health endpoint
        health_resp = await client.get("/api/v1/health")
        assert health_resp.status_code == 200
        assert health_resp.json()["version"] == "1.1.0"
        assert app.version == "1.1.0"

        # 2. Fetch canonical contract endpoint
        contract_resp = await client.get(
            "/api/v1/handoffs/it-admin-incident/contract",
            headers=VIEWER_HEADERS,
        )
        assert contract_resp.status_code == 200
        contract_data = contract_resp.json()
        assert contract_data["event_type"] == "qa.release.incident.v1"
        assert contract_data["timestamp_header"] == TIMESTAMP_HEADER
        assert contract_data["signature_header"] == SIGNATURE_HEADER
        assert contract_data["schema_document"] == load_qa_release_incident_contract()

        # 3. Viewer role blocked from dispatching
        viewer_denied = await client.post(
            "/api/v1/handoffs/it-admin-incident/dispatch",
            headers=VIEWER_HEADERS,
            json={"payload": _sample_incident_payload(recommended_action="triage")},
        )
        assert viewer_denied.status_code == 403

        # 4. SSRF target blocked with HTTP 400
        ssrf_resp = await client.post(
            "/api/v1/handoffs/it-admin-incident/dispatch",
            headers=QA_ENGINEER_HEADERS,
            json={
                "target_url": "http://169.254.169.254/latest/meta-data/",
                "payload": _sample_incident_payload(recommended_action="triage"),
            },
        )
        assert ssrf_resp.status_code == 400
        assert "SSRF" in ssrf_resp.json()["detail"] or "blocked" in ssrf_resp.json()["detail"]

        # 5. Production rollback WITHOUT IT Lead approval -> HTTP 409 Conflict
        blocked_resp = await client.post(
            "/api/v1/handoffs/it-admin-incident/dispatch",
            headers=QA_ENGINEER_HEADERS,
            json={
                "delivery_id": "del-prod-rollback-001",
                "correlation_id": "corr-inc-20260777",
                "payload": _sample_incident_payload(),
            },
        )
        assert blocked_resp.status_code == 409
        detail = blocked_resp.json()["detail"]
        assert detail["policy_rule"] == "PROD_ROLLBACK_IT_LEAD_REQUIRED"
        assert detail["required_role"] == "it-lead"
        assert detail["hitl_ticket_id"].startswith("HITL-")
        assert len(captured_requests) == 0

        # Metrics should reflect pending HITL rollback gate
        metrics_pending = await client.get("/metrics")
        assert metrics_pending.status_code == 200
        assert (
            'qa_handoff_hitl_pending{service="ai-qa-release-engineer",'
            'workflow="qa-to-it-admin",required_role="it-lead"} 1'
        ) in metrics_pending.text

        # 6. Production rollback with SoD violation (approver == triggered_by) -> HTTP 409
        sod_resp = await client.post(
            "/api/v1/handoffs/it-admin-incident/dispatch",
            headers=RELEASE_MANAGER_HEADERS,
            json={
                "delivery_id": "del-prod-rollback-002",
                "correlation_id": "corr-inc-20260777",
                "approval": {
                    "approver_id": "qa.release.bot",
                    "approver_role": "it-lead",
                    "approved_at": "2026-12-27T22:01:00Z",
                    "ticket_id": detail["hitl_ticket_id"],
                },
                "payload": _sample_incident_payload(triggered_by="qa.release.bot"),
            },
        )
        assert sod_resp.status_code == 409
        assert "Segregation of Duties" in sod_resp.json()["detail"]["reason"]

        # 7. Production rollback WITH valid IT Lead approval -> HTTP 200 signed live dispatch
        approved_resp = await client.post(
            "/api/v1/handoffs/it-admin-incident/dispatch",
            headers=RELEASE_MANAGER_HEADERS,
            json={
                "delivery_id": "del-prod-rollback-003",
                "correlation_id": "corr-inc-20260777",
                "approval": {
                    "approver_id": "itlead.priya",
                    "approver_role": "it-lead",
                    "approved_at": "2026-12-27T22:02:00Z",
                    "ticket_id": detail["hitl_ticket_id"],
                    "rationale": "Confirmed 5.4% checkout 5xx spike in canary/prod bridge.",
                },
                "payload": _sample_incident_payload(),
            },
        )
        assert approved_resp.status_code == 200
        approved_data = approved_resp.json()
        assert approved_data["dispatched"] is True
        assert approved_data["mode"] == "live"
        assert approved_data["idempotent_replay"] is False
        assert approved_data["http_status"] == 200
        assert approved_data["signature_header"].startswith("v1=")
        assert (
            approved_data["downstream_response"]["action_taken"]
            == "production_rollback_executed"
        )
        assert len(captured_requests) == 1

        # 8. Idempotent retry with same delivery_id does NOT emit a second outbound HTTP request
        replay_resp = await client.post(
            "/api/v1/handoffs/it-admin-incident/dispatch",
            headers=RELEASE_MANAGER_HEADERS,
            json={
                "delivery_id": "del-prod-rollback-003",
                "correlation_id": "corr-inc-20260777",
                "payload": _sample_incident_payload(),
            },
        )
        assert replay_resp.status_code == 200
        assert replay_resp.json()["idempotent_replay"] is True
        assert len(captured_requests) == 1

        # 9. Non-production canary rollback dry-run succeeds without HITL approval
        canary_resp = await client.post(
            "/api/v1/handoffs/it-admin-incident/dispatch",
            headers=QA_ENGINEER_HEADERS,
            json={
                "delivery_id": "del-canary-rollback-001",
                "correlation_id": "corr-inc-20260888",
                "dry_run": True,
                "payload": _sample_incident_payload(
                    incident_id="INC-20260888",
                    environment="canary",
                    recommended_action="rollback",
                ),
            },
        )
        assert canary_resp.status_code == 200
        assert canary_resp.json()["mode"] == "dry_run"
        assert canary_resp.json()["signature_header"].startswith("v1=")


@pytest.mark.asyncio
async def test_root_metrics_rate_limit_exemption_and_audit_chain_health(tmp_path: Path) -> None:
    app = make_test_app(
        tmp_path,
        rate_limit_enabled=True,
        rate_limit_requests_per_minute=2,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Seed demo data (creates audit events) and exhaust rate limit
        r1 = await client.post("/api/v1/seed/demo", headers=RELEASE_MANAGER_HEADERS)
        assert r1.status_code == 200
        r2 = await client.get("/api/v1/auth/me", headers=QA_ENGINEER_HEADERS)
        assert r2.status_code == 200
        r3 = await client.get("/api/v1/auth/me", headers=QA_ENGINEER_HEADERS)
        assert r3.status_code == 429

        # Root /metrics remains exempt from rate limiting and exposes audit-chain & handoff gauges
        metrics_ok = await client.get("/metrics")
        assert metrics_ok.status_code == 200
        body = metrics_ok.text
        assert "http_requests_total" in body
        assert "rate_limit_rejections_total" in body
        assert "qa_handoffs_dispatched_total" in body
        assert "qa_handoff_hitl_pending" in body
        assert 'qa_audit_chain_valid{service="ai-qa-release-engineer"} 1' in body
        assert "qa_audit_chain_events_total" in body

        # Tamper with an audit event and confirm /metrics flips qa_audit_chain_valid to 0
        async with app.state.session_factory() as session:
            await session.execute(
                update(AuditEvent)
                .where(AuditEvent.sequence_no == 1)
                .values(action="tampered_for_metrics_test")
            )
            await session.commit()

        metrics_tampered = await client.get("/metrics")
        assert metrics_tampered.status_code == 200
        assert 'qa_audit_chain_valid{service="ai-qa-release-engineer"} 0' in metrics_tampered.text


@pytest.mark.asyncio
async def test_worker_schedules_execute_cleanly_offline(tmp_path: Path) -> None:
    assert len(WORKER_SCHEDULES) == 3
    schedule_names = {s.name for s in WORKER_SCHEDULES}
    assert schedule_names == {
        "canary-smoke-sweep",
        "ci-failure-embedding-reindex",
        "nightly-regression-sweep",
    }
    for spec in WORKER_SCHEDULES:
        assert spec.interval_seconds >= 60
        assert len(spec.cron_expression.split()) == 5

    app = make_test_app(tmp_path)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        seed = await client.post("/api/v1/seed/demo", headers=RELEASE_MANAGER_HEADERS)
        assert seed.status_code == 200

    async with app.state.session_factory() as session:
        for spec in WORKER_SCHEDULES:
            job = await run_scheduled_job(
                session,
                schedule_name=spec.name,
                settings=app.state.settings,
                llm_router=app.state.llm_router,
            )
            assert job.status == "completed", f"Schedule {spec.name} failed: {job.error_message}"
            assert job.result_json
