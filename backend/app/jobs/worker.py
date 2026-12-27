import asyncio
from dataclasses import dataclass
from typing import Any, Literal

import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Actor
from app.core.config import Settings, get_settings
from app.db.models import BackgroundJob
from app.db.session import build_engine, build_session_factory, init_db
from app.jobs.runner import QUEUE_KEY, execute_job
from app.llm.router import LLMRouter

logger = structlog.get_logger(__name__)

ScheduledJobType = Literal["canary_smoke_sweep", "embedding_reindex", "regression_suite_run"]


@dataclass(frozen=True)
class WorkerScheduleSpec:
    """Periodic schedule definition for background QA/release worker sweeps."""

    name: str
    job_type: ScheduledJobType
    interval_seconds: int
    cron_expression: str
    default_payload: dict[str, Any]
    description: str


WORKER_SCHEDULES: tuple[WorkerScheduleSpec, ...] = (
    WorkerScheduleSpec(
        name="canary-smoke-sweep",
        job_type="canary_smoke_sweep",
        interval_seconds=300,
        cron_expression="*/5 * * * *",
        default_payload={"mode": "simulated", "probe_name": "scheduled-canary-sweep"},
        description=(
            "Execute periodic post-deploy smoke probes against the latest release candidate."
        ),
    ),
    WorkerScheduleSpec(
        name="ci-failure-embedding-reindex",
        job_type="embedding_reindex",
        interval_seconds=3600,
        cron_expression="0 * * * *",
        default_payload={},
        description="Recompute semantic failure embeddings across triaged CI build runs.",
    ),
    WorkerScheduleSpec(
        name="nightly-regression-sweep",
        job_type="regression_suite_run",
        interval_seconds=21600,
        cron_expression="0 */6 * * *",
        default_payload={"branch": "main", "commit_sha": "scheduled-sweep"},
        description="Run baseline contract/snapshot regression checks on a recurring schedule.",
    ),
)

WORKER_ACTOR = Actor(
    email="worker@ai-qa-release.local",
    role="admin",
    auth_method="worker",
)


def get_worker_schedule(name: str) -> WorkerScheduleSpec:
    """Look up a periodic worker schedule by name."""
    for spec in WORKER_SCHEDULES:
        if spec.name == name:
            return spec
    raise KeyError(f"Unknown worker schedule '{name}'.")


async def run_scheduled_job(
    db: AsyncSession,
    *,
    schedule_name: str,
    settings: Settings,
    llm_router: LLMRouter,
    payload_override: dict[str, Any] | None = None,
) -> BackgroundJob:
    """Create and execute a scheduled background job deterministically (offline-safe)."""
    spec = get_worker_schedule(schedule_name)
    merged_payload = {**spec.default_payload, **(payload_override or {})}
    job = BackgroundJob(
        job_type=spec.job_type,
        execution_mode=settings.task_execution_mode,
        status="queued",
        payload_json=merged_payload,
        requested_by=WORKER_ACTOR.email,
    )
    db.add(job)
    await db.flush()
    return await execute_job(
        db,
        job=job,
        settings=settings,
        llm_router=llm_router,
        actor=WORKER_ACTOR,
    )


async def run_worker_loop() -> None:
    """Consume queued QA/release jobs from Redis and execute them against the database."""
    settings = get_settings()
    engine = build_engine(settings.database_url)
    await init_db(engine)
    session_factory = build_session_factory(engine)
    llm_router = LLMRouter(settings)
    redis_client: Redis = Redis.from_url(settings.redis_url, decode_responses=True)

    logger.info(
        "qa_worker_started",
        queue=QUEUE_KEY,
        redis_url=settings.redis_url,
        schedules=[s.name for s in WORKER_SCHEDULES],
    )
    try:
        while True:
            item = await redis_client.blpop([QUEUE_KEY], timeout=5)
            if item is None:
                continue
            _, job_id = item
            async with session_factory() as session:
                job = await session.get(BackgroundJob, str(job_id))
                if job is None:
                    logger.warning("qa_worker_missing_job", job_id=job_id)
                    continue
                await execute_job(
                    session,
                    job=job,
                    settings=settings,
                    llm_router=llm_router,
                    actor=WORKER_ACTOR,
                )
    finally:
        await redis_client.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run_worker_loop())
