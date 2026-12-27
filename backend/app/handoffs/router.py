"""FastAPI endpoints for Phase 3 signed QA-to-IT-Admin incident handoffs."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record_audit_event
from app.core.auth import Actor, get_current_actor, require_roles
from app.core.config import Settings, get_settings
from app.core.observability import MetricsRegistry
from app.db.session import get_db
from app.handoffs.it_admin_incident import (
    ContractSchemaError,
    HandoffSSRFError,
    IncidentContractResponse,
    IncidentHandoffDispatchRequest,
    IncidentHandoffDispatchResponse,
    ITAdminIncidentDispatcher,
    ProductionRollbackHITLRequiredError,
    load_qa_release_incident_contract,
)

router = APIRouter(prefix="/handoffs", tags=["handoffs"])


def _resolve_settings(request: Request) -> Settings:
    cfg = getattr(request.app.state, "settings", None)
    return cfg if isinstance(cfg, Settings) else get_settings()


def _resolve_metrics(request: Request) -> MetricsRegistry | None:
    metrics = getattr(request.app.state, "metrics", None)
    return metrics if isinstance(metrics, MetricsRegistry) else None


def _resolve_dispatcher(request: Request) -> ITAdminIncidentDispatcher:
    dispatcher = getattr(request.app.state, "it_admin_dispatcher", None)
    if isinstance(dispatcher, ITAdminIncidentDispatcher):
        return dispatcher
    dispatcher = ITAdminIncidentDispatcher()
    request.app.state.it_admin_dispatcher = dispatcher
    return dispatcher


@router.get("/it-admin-incident/contract", response_model=IncidentContractResponse)
async def get_it_admin_incident_contract(
    request: Request,
    actor: Actor = Depends(get_current_actor),
) -> IncidentContractResponse:
    """Return the canonical Phase 3 qa_release_incident.v1.json schema and signing metadata."""
    _ = actor
    settings = _resolve_settings(request)
    return IncidentContractResponse(
        replay_window_seconds=settings.workforce_handoff_replay_window_seconds,
        schema_document=load_qa_release_incident_contract(),
    )


@router.post("/it-admin-incident/dispatch", response_model=IncidentHandoffDispatchResponse)
async def dispatch_it_admin_incident(
    payload: IncidentHandoffDispatchRequest,
    request: Request,
    actor: Actor = Depends(require_roles("qa_engineer", "release_manager", "admin")),
    db: AsyncSession = Depends(get_db),
) -> IncidentHandoffDispatchResponse:
    """Emit a timestamp-bound HMAC-SHA256 signed QA release incident handoff to ai-it-admin."""
    settings = _resolve_settings(request)
    metrics = _resolve_metrics(request)
    dispatcher = _resolve_dispatcher(request)

    try:
        result = await dispatcher.dispatch(
            payload,
            settings=settings,
            metrics=metrics,
        )
    except ContractSchemaError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except HandoffSSRFError as exc:
        await record_audit_event(
            db,
            event_type="handoff.it_admin_incident.ssrf_blocked",
            actor=actor,
            entity_type="release_incident",
            entity_id=payload.payload.incident_id,
            action="ssrf_blocked",
            details={"reason": str(exc), "target_url": payload.target_url or ""},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except ProductionRollbackHITLRequiredError as exc:
        await record_audit_event(
            db,
            event_type="handoff.it_admin_incident.hitl_blocked",
            actor=actor,
            entity_type="release_incident",
            entity_id=payload.payload.incident_id,
            action="hitl_rollback_required",
            details=exc.detail.model_dump(mode="json"),
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=exc.detail.model_dump(mode="json"),
        ) from exc
    except httpx.HTTPStatusError as exc:
        await record_audit_event(
            db,
            event_type="handoff.it_admin_incident.failed",
            actor=actor,
            entity_type="release_incident",
            entity_id=payload.payload.incident_id,
            action="downstream_http_error",
            details={"status_code": exc.response.status_code},
        )
        await db.commit()
        if exc.response.status_code == status.HTTP_409_CONFLICT:
            try:
                downstream_detail = exc.response.json()
            except Exception:
                downstream_detail = {"detail": exc.response.text[:300]}
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=downstream_detail,
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Downstream ai-it-admin handoff rejected with HTTP {exc.response.status_code}.",
        ) from exc
    except httpx.HTTPError as exc:
        await record_audit_event(
            db,
            event_type="handoff.it_admin_incident.failed",
            actor=actor,
            entity_type="release_incident",
            entity_id=payload.payload.incident_id,
            action="downstream_network_error",
            details={"error": str(exc)},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to deliver signed handoff to ai-it-admin: {exc}",
        ) from exc

    await record_audit_event(
        db,
        event_type="handoff.it_admin_incident.dispatched",
        actor=actor,
        entity_type="release_incident",
        entity_id=result.envelope.payload.incident_id,
        action="idempotent_replay" if result.idempotent_replay else f"dispatch_{result.mode}",
        details={
            "delivery_id": result.delivery_id,
            "correlation_id": result.correlation_id,
            "target_url": result.target_url,
            "mode": result.mode,
            "idempotent_replay": result.idempotent_replay,
            "http_status": result.http_status,
            "payload_sha256": result.payload_sha256,
            "recommended_action": result.envelope.payload.recommended_action,
            "environment": result.envelope.payload.environment,
        },
    )
    await db.commit()
    return result
