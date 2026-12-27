from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from app.audit.service import verify_audit_chain
from app.core.observability import MetricsRegistry
from app.db.session import ensure_db_initialized

router = APIRouter(tags=["observability"])


@router.get("/metrics", response_class=PlainTextResponse)
async def prometheus_metrics(request: Request) -> PlainTextResponse:
    """Expose Prometheus text-format HTTP, handoff, and audit-chain health metrics."""
    registry = getattr(request.app.state, "metrics", None)
    if not isinstance(registry, MetricsRegistry):
        registry = MetricsRegistry()

    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is not None:
        try:
            await ensure_db_initialized(request.app)
            async with session_factory() as session:
                chain_status = await verify_audit_chain(session)
            registry.set_audit_chain_health(
                valid=chain_status.valid,
                total_events=chain_status.total_events,
            )
        except Exception:
            registry.set_audit_chain_health(valid=False, total_events=0)

    return PlainTextResponse(
        content=registry.render_prometheus(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
