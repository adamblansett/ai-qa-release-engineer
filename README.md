# AI QA & Release Engineer

> Open-source, self-hosted AI QA and release engineering platform for E2E test generation, CI/CD health checks, regression execution, and deployment verification.

**Version:** `v1.1.0` · **Roadmap Stage:** Phase 2/3 — Production Hardening & Signed Inter-Agent Handoffs · **Status:** Phase 2/3 Production Hardening, QA-to-IT-Admin Incident Handoffs & Playwright E2E Implemented

## Core Capabilities

- **E2E Test Generation (`/api/v1/testgen`):** OpenAPI 3.x YAML/JSON and user-flow test synthesis producing runnable Playwright TypeScript and `pytest` + `httpx` suites with schema assertions, negative validation cases, auth guards, and HITL publish approvals.
- **CI/CD Health Checks & Semantic Triage (`/api/v1/ci-triage`):** Deterministic log parser & root-cause classifier (`infra_oom`, `timeout`, `dependency_error`, `lint_type_error`, `assertion_failure`), JUnit XML & Playwright JSON report ingestion, embedding-based semantic failure clustering, flaky-test transition clustering, and GitHub Actions YAML auditing (`WF001`–`WF008`).
- **Regression Execution (`/api/v1/regression`):** Contract compatibility diffing, recursive JSON snapshot diffs, deterministic LLM-eval rubric scoring with PII leak penalties, p95 latency drift checks, and HITL baseline promotion.
- **Deployment Verification (`/api/v1/release-gate`):** SSRF-guarded post-deploy smoke probes, OTel/Prometheus canary telemetry pull, 6-gate Go/No-Go readiness checklist, and HITL promotion & emergency rollback execution.
- **Signed Phase 3 QA-to-IT-Admin Incident Handoffs (`/api/v1/handoffs/it-admin-incident/contract`, `/api/v1/handoffs/it-admin-incident/dispatch`):** Canonical `contracts/qa_release_incident.v1.json` Draft 2020-12 contract validation, timestamp-bound HMAC-SHA256 `{timestamp}.{raw_body}` signing (`X-Workforce-Timestamp`, `X-Workforce-Signature`), SSRF-safe async `httpx` dispatch to `ai-it-admin` / `ai-workforce-platform`, HTTP `409 Conflict` IT Lead HITL gating with Segregation of Duties for production rollbacks, and `delivery_id`/`correlation_id` idempotency.
- **Webhooks, Worker Queue & Hardening (`/api/v1/integrations`, `/api/v1/jobs`, `/api/v1/auth`, `/metrics`):** HMAC-SHA256 GitHub webhooks & PR check-run publisher, inline/Redis background job runner & periodic worker schedules (`python -m app.jobs.worker`), scoped `X-API-Key` + Bearer JWT RBAC, sliding-window rate limiting, rate-limit-exempt root `GET /metrics` Prometheus exposition (including handoff & live SHA-256 audit-chain health gauges), SHA-256 audit chain, and outbound PII/CI-secret redaction.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for architecture and production deployment details.

## Architecture & Engineering Standards

- **Backend (`backend/`):** Python 3.12+, FastAPI (`v1.1.0`), Pydantic v2, async SQLAlchemy 2.0 + Alembic migrations (`0001`–`0002`), JSON Schema Draft 2020-12 contract enforcement (`contracts/qa_release_incident.v1.json`), pure ASGI security-header middleware, `/metrics` Prometheus exposition, and `/api/v1/health` (`/live`, `/ready`) probes.
- **Frontend (`frontend/`):** React 18, TypeScript, Vite, Tailwind CSS, Vitest + Testing Library unit tests, and deterministic Chromium Playwright E2E tests (`frontend/e2e/qa-release.spec.ts`) served behind unprivileged Nginx in production.
- **Privacy & AI Guardrails:** Offline deterministic `mock` mode for CI/dev, local-first open-weights Ollama support, and cloud PII/secret redaction enabled by default (`LLM_REDACT_PII_FOR_CLOUD=true`).
- **Containers & CI (`.github/workflows/ci.yml`):** Multi-stage Dockerfiles, PostgreSQL (`pgvector`) + Redis Compose topology, Ruff + Mypy + Pytest checks, TypeScript + Vitest + Vite build, Chromium Playwright E2E (`frontend-e2e-playwright`), `npm audit`, and Trivy filesystem scanning.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the module and security architecture.

## Quickstart

### Backend (Local Dev & Tests)

```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

Verify lint, types, and tests:

```bash
ruff check app tests
mypy app
pytest -v
```

### Frontend (Local Dev & Tests)

```bash
cd frontend
npm ci
npm run dev
```

Verify typecheck, unit tests, production bundle, and Chromium Playwright E2E suite:

```bash
npx tsc --noEmit
npm run test
npm run build
npm run test:e2e
```

### Docker Compose

```bash
docker compose up --build
```

- Frontend UI: `http://localhost:3000`
- Backend API & OpenAPI Docs: `http://localhost:8000/docs`

---

## License

Licensed under the [MIT License](LICENSE).

---

## Production Deployment & Custom Engineering

Need this platform deployed privately in your VPC, integrated with internal systems, or reviewed for production readiness?

- **Architecture Case Study:** [https://adamblansett.com/portfolio/ai-qa-release-engineer/](https://adamblansett.com/portfolio/ai-qa-release-engineer/)
- **Related Solution / Service:** [Private Self-Hosted AI Solutions](https://adamblansett.com/solutions/)
- **Next Steps:** [Book a free 30-minute call](https://adamblansett.com/book/) or start with a fixed-scope [48-Hour Codebase Audit ($2,500)](https://adamblansett.com/services/#codebase-audit). Size your private GPU stack with the [LLM GPU & VRAM Calculator](https://adamblansett.com/tools/llm-gpu-calculator/).
