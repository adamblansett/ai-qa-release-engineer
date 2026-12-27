import { expect, test, type Page } from '@playwright/test';

interface MockWorkspaceState {
  suites: Array<Record<string, unknown>>;
  ciRuns: Array<Record<string, unknown>>;
  releases: Array<Record<string, unknown>>;
  approvals: Array<Record<string, unknown>>;
}

function buildInitialState(): MockWorkspaceState {
  return {
    suites: [
      {
        id: 'suite-1',
        name: 'Checkout & Payments API Suite',
        source_type: 'openapi',
        framework: 'playwright',
        target_base_url: 'https://staging-checkout.internal',
        spec_hash: 'abc123',
        case_count: 2,
        status: 'approved',
        generated_code: 'test("GET /api/v1/health", async ({ request }) => { expect(200).toBe(200); });',
        ai_summary: 'Deterministic OpenAPI contract suite covering checkout health & payment creation.',
        approval_id: null,
        created_by: 'qa@acme-qa.local',
        created_at: '2026-12-27T12:00:00Z',
        cases: [
          {
            id: 'case-1',
            case_key: 'health_happy',
            title: 'GET /api/v1/health returns 200',
            category: 'happy_path',
            http_method: 'GET',
            endpoint_or_route: '/api/v1/health',
            assertions_json: ['status == 200', 'body.status == ok'],
            code_snippet: 'test(...)',
            priority: 'P0',
            created_at: '2026-12-27T12:00:00Z',
          },
        ],
      },
    ],
    ciRuns: [
      {
        id: 'ci-1',
        pipeline_name: 'checkout-ci',
        branch: 'main',
        commit_sha: 'sha-v2140',
        job_name: 'backend-pytest',
        status: 'failed',
        duration_seconds: 102,
        root_cause_category: 'timeout',
        failure_signature: 'TimeoutError: waiting for redis lock',
        confidence: 0.92,
        remediation_summary: 'Replace fixed sleeps with readiness assertions.',
        ai_explanation: 'Timeout detected during Redis lock acquisition.',
        extracted_errors_json: [],
        created_at: '2026-12-27T12:00:00Z',
      },
    ],
    releases: [
      {
        id: 'rel-1',
        version_tag: 'v2.14.0',
        service_name: 'checkout-service',
        environment: 'production',
        commit_sha: 'sha-v2140',
        previous_version_tag: 'v2.13.4',
        rollback_runbook_url: 'https://runbooks.internal/checkout/rollback',
        rollback_verified: true,
        canary_error_rate_pct: 0.12,
        canary_p95_latency_ms: 148,
        canary_traffic_pct: 25,
        regression_run_id: 'rr-1',
        readiness_score: 100,
        decision: 'go',
        status: 'pending_approval',
        checklist_json: [
          {
            gate: 'smoke_probes_green',
            label: 'Post-Deploy Smoke Probes',
            passed: true,
            detail: 'All 2 post-deploy smoke probe(s) passed.',
          },
          {
            gate: 'canary_error_rate_ok',
            label: 'Canary Error Rate SLO',
            passed: true,
            detail: 'Canary error rate 0.12% (limit 1.00%).',
          },
          {
            gate: 'canary_latency_ok',
            label: 'Canary p95 Latency SLO',
            passed: true,
            detail: 'Canary p95 latency 148.0ms (limit 500.0ms).',
          },
        ],
        ai_readiness_brief: 'All 6 Go/No-Go release verification gates passed.',
        approval_id: 'app-promo-1',
        rollback_approval_id: null,
        rollback_executed_at: null,
        created_by: 'qa@acme-qa.local',
        created_at: '2026-12-27T12:00:00Z',
        smoke_probes: [
          {
            id: 'sp-1',
            probe_name: 'checkout-health',
            target_url: 'https://canary.checkout.internal/api/v1/health/ready',
            http_method: 'GET',
            expected_status: 200,
            actual_status: 200,
            latency_ms: 38,
            max_latency_ms: 400,
            expected_body_contains: 'ok',
            passed: true,
            mode: 'simulated',
            error_detail: '',
            executed_at: '2026-12-27T12:05:00Z',
          },
        ],
      },
      {
        id: 'rel-2',
        version_tag: 'v2.15.0-rc1',
        service_name: 'payments-gateway',
        environment: 'production',
        commit_sha: 'sha-v2150',
        previous_version_tag: 'v2.14.0',
        rollback_runbook_url: 'https://runbooks.internal/payments/rollback',
        rollback_verified: true,
        canary_error_rate_pct: 4.8,
        canary_p95_latency_ms: 680,
        canary_traffic_pct: 10,
        regression_run_id: 'rr-1',
        readiness_score: 50,
        decision: 'no_go',
        status: 'blocked',
        checklist_json: [
          {
            gate: 'smoke_probes_green',
            label: 'Post-Deploy Smoke Probes',
            passed: false,
            detail: 'No smoke probes executed yet.',
          },
          {
            gate: 'canary_error_rate_ok',
            label: 'Canary Error Rate SLO',
            passed: false,
            detail: 'Canary error rate 4.80% (limit 1.00%).',
          },
          {
            gate: 'rollback_readiness_verified',
            label: 'Rollback Target & Runbook Verified',
            passed: true,
            detail: 'Rollback target v2.14.0 verified with runbook.',
          },
        ],
        ai_readiness_brief: 'Canary SLO breached (4.8% errors); rollback recommended.',
        approval_id: null,
        rollback_approval_id: null,
        rollback_executed_at: null,
        created_by: 'qa@acme-qa.local',
        created_at: '2026-12-27T12:10:00Z',
        smoke_probes: [],
      },
    ],
    approvals: [
      {
        id: 'app-promo-1',
        entity_type: 'release_promotion',
        entity_id: 'rel-1',
        action_requested: 'Promote checkout-service v2.14.0 to production',
        summary: 'Readiness 100/100 (GO). Canary error 0.12%.',
        risk_level: 'low',
        status: 'pending',
        requested_by: 'qa.engineer@acme-qa.local',
        decided_by: null,
        decision_notes: null,
        created_at: '2026-12-27T12:00:00Z',
        decided_at: null,
      },
    ],
  };
}

async function mountMockApi(page: Page, state: MockWorkspaceState) {
  await page.route('**/api/v1/**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const method = req.method();

    if (path === '/api/v1/health') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'ok',
          service: 'ai-qa-release-engineer',
          app_name: 'AI QA & Release Engineer',
          version: '1.1.0',
          environment: 'test',
          llm_provider: 'mock',
          database: 'ok',
        }),
      });
    }

    if (path === '/api/v1/overview') {
      const pendingCount = state.approvals.filter((a) => a.status === 'pending').length;
      const goCount = state.releases.filter((r) => r.decision === 'go').length;
      const blockedCount = state.releases.filter((r) => r.decision === 'no_go').length;
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          test_suites_count: state.suites.length,
          generated_cases_count: 6,
          ci_runs_count: state.ciRuns.length,
          ci_failed_runs_count: state.ciRuns.filter((r) => r.status === 'failed').length,
          flaky_tests_count: 1,
          workflow_audits_count: 1,
          regression_baselines_count: 1,
          regression_runs_count: 1,
          regression_failed_runs_count: 0,
          release_candidates_count: state.releases.length,
          go_releases_count: goCount,
          blocked_releases_count: blockedCount,
          pending_approvals_count: pendingCount,
          audit_events_count: 6,
          audit_chain_valid: true,
          llm_provider: 'mock',
          pii_redaction_enabled: true,
        }),
      });
    }

    if (path === '/api/v1/testgen/suites' && method === 'GET') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(state.suites) });
    }

    if (path === '/api/v1/testgen/synthesize/openapi' && method === 'POST') {
      const body = req.postDataJSON() as { suite_name: string; framework: string; target_base_url: string };
      const created = {
        id: 'suite-new-1',
        name: body.suite_name,
        source_type: 'openapi',
        framework: body.framework,
        target_base_url: body.target_base_url,
        spec_hash: 'hash-new-1',
        case_count: 3,
        status: 'draft',
        generated_code: 'test("POST /api/v1/deployments returns 201", async () => {});',
        ai_summary: 'Synthesized 3 contract, negative, and auth guard cases.',
        approval_id: null,
        created_by: 'release-manager@acme-qa.local',
        created_at: '2026-12-27T12:15:00Z',
        cases: [
          {
            id: 'case-new-1',
            case_key: 'deploy_happy',
            title: 'POST /api/v1/deployments returns 201',
            category: 'happy_path',
            http_method: 'POST',
            endpoint_or_route: '/api/v1/deployments',
            assertions_json: ['status == 201', 'id is string'],
            code_snippet: 'test(...)',
            priority: 'P0',
            created_at: '2026-12-27T12:15:00Z',
          },
        ],
      };
      state.suites = [created, ...state.suites];
      return route.fulfill({ status: 201, contentType: 'application/json', body: JSON.stringify(created) });
    }

    if (path === '/api/v1/ci-triage/runs' && method === 'GET') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(state.ciRuns) });
    }

    if (path === '/api/v1/ci-triage/analyze' && method === 'POST') {
      const body = req.postDataJSON() as {
        pipeline_name: string;
        branch: string;
        commit_sha: string;
        job_name: string;
      };
      const triaged = {
        id: 'ci-new-2',
        pipeline_name: body.pipeline_name,
        branch: body.branch,
        commit_sha: body.commit_sha,
        job_name: body.job_name,
        status: 'failed',
        duration_seconds: 85,
        root_cause_category: 'timeout',
        failure_signature: 'TimeoutError: waiting for gateway timed out after 5000ms',
        confidence: 0.95,
        remediation_summary: 'Increase gateway readiness poll timeout and isolate retry queue.',
        ai_explanation: 'Gateway timeout classified deterministically.',
        extracted_errors_json: [],
        created_at: '2026-12-27T12:16:00Z',
      };
      state.ciRuns = [triaged, ...state.ciRuns];
      return route.fulfill({ status: 201, contentType: 'application/json', body: JSON.stringify(triaged) });
    }

    if (path === '/api/v1/ci-triage/flaky-clusters') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            test_name: 'test_checkout_discount_race',
            suite_name: 'checkout-core',
            total_runs: 5,
            pass_count: 3,
            fail_count: 2,
            pass_rate: 0.6,
            transition_count: 4,
            flakiness_score: 0.98,
            is_flaky: true,
            dominant_error_signature: 'TimeoutError',
            recommendation: 'Quarantine flaky test.',
          },
        ]),
      });
    }

    if (path === '/api/v1/ci-triage/semantic-clusters') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            cluster_id: 'cluster-timeout-1',
            root_cause_category: 'timeout',
            representative_signature: 'TimeoutError: waiting for redis lock',
            run_count: 2,
            avg_similarity: 0.93,
            run_ids: ['ci-1'],
            branches: ['main', 'feat/payment-retry'],
            remediation_summary: 'Replace fixed sleeps with readiness assertions.',
          },
        ]),
      });
    }

    if (path === '/api/v1/ci-triage/workflow-audits') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
    }

    if (path === '/api/v1/regression/baselines') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
    }

    if (path === '/api/v1/regression/runs') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            id: 'rr-1',
            baseline_id: 'bl-1',
            suite_name: 'checkout-api',
            commit_sha: 'sha-v2140',
            branch: 'main',
            gate_type: 'combined',
            status: 'passed',
            total_checks: 3,
            passed_checks: 3,
            failed_checks: 0,
            latency_p95_ms: 148,
            latency_drift_pct: 2.0,
            llm_eval_score: null,
            candidate_payload_json: {},
            diff_report_json: {},
            ai_summary: 'All regression checks passed.',
            baseline_promoted: false,
            promotion_approval_id: null,
            executed_by: 'ci@acme-qa.local',
            created_at: '2026-12-27T12:00:00Z',
          },
        ]),
      });
    }

    if (path === '/api/v1/release-gate/releases' && method === 'GET') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(state.releases) });
    }

    if (path === '/api/v1/release-gate/releases/rel-2/probes' && method === 'POST') {
      const target = state.releases.find((r) => r.id === 'rel-2')!;
      target.readiness_score = 83;
      target.smoke_probes = [
        {
          id: 'sp-2',
          probe_name: 'canary-ready-probe',
          target_url: 'https://canary.checkout.internal/api/v1/health/ready',
          http_method: 'GET',
          expected_status: 200,
          actual_status: 200,
          latency_ms: 42,
          max_latency_ms: 400,
          expected_body_contains: 'ok',
          passed: true,
          mode: 'simulated',
          error_detail: '',
          executed_at: '2026-12-27T12:20:00Z',
        },
      ];
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(target) });
    }

    if (path === '/api/v1/release-gate/releases/rel-2/telemetry/pull' && method === 'POST') {
      const target = state.releases.find((r) => r.id === 'rel-2')!;
      target.canary_error_rate_pct = 0.1;
      target.canary_p95_latency_ms = 142;
      target.readiness_score = 100;
      target.decision = 'go';
      target.status = 'evaluating';
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(target) });
    }

    if (path === '/api/v1/release-gate/releases/rel-2/request-rollback' && method === 'POST') {
      const target = state.releases.find((r) => r.id === 'rel-2')!;
      const rollbackApproval = {
        id: 'app-rollback-1',
        entity_type: 'rollback_execution',
        entity_id: 'rel-2',
        action_requested: 'Rollback payments-gateway v2.15.0-rc1 -> v2.14.0',
        summary: 'Execute emergency rollback for v2.15.0-rc1 in production (canary error rate 4.80%).',
        risk_level: 'high',
        status: 'pending',
        requested_by: 'release-manager@acme-qa.local',
        decided_by: null,
        decision_notes: null,
        created_at: '2026-12-27T12:22:00Z',
        decided_at: null,
      };
      target.rollback_approval_id = rollbackApproval.id;
      state.approvals = [rollbackApproval, ...state.approvals];
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(rollbackApproval),
      });
    }

    if (path === '/api/v1/audit/approvals' && method === 'GET') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(state.approvals) });
    }

    if (path === '/api/v1/audit/approvals/app-rollback-1/decide' && method === 'POST') {
      const approval = state.approvals.find((a) => a.id === 'app-rollback-1')!;
      approval.status = 'approved';
      approval.decided_by = 'release-manager@acme-qa.local';
      approval.decision_notes = 'approved via audit governance console';
      const rel = state.releases.find((r) => r.id === 'rel-2')!;
      rel.status = 'rolled_back';
      rel.decision = 'no_go';
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(approval) });
    }

    if (path === '/api/v1/audit/events') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            id: 'ev-1',
            sequence_no: 1,
            event_type: 'release.rollback_requested',
            actor_email: 'release-manager@acme-qa.local',
            actor_role: 'release_manager',
            entity_type: 'release_candidate',
            entity_id: 'rel-2',
            action: 'request_rollback',
            details_json: {},
            prev_hash: 'GENESIS',
            event_hash: 'a1b2c3d4e5f6',
            created_at: '2026-12-27T12:22:00Z',
          },
        ]),
      });
    }

    if (path === '/api/v1/audit/events/verify') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          valid: true,
          total_events: 6,
          head_hash: 'a1b2c3d4e5f6',
          broken_sequence_no: null,
          message: 'All 6 audit events verified intact.',
        }),
      });
    }

    if (path === '/api/v1/jobs' || path === '/api/v1/auth/api-keys') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
    }

    return route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({ detail: `Unhandled mock route: ${method} ${path}` }),
    });
  });
}

test.describe('AI QA & Release Engineer E2E workflows', () => {
  test('renders overview dashboard KPIs, health status, and pending HITL queue', async ({ page }) => {
    await mountMockApi(page, buildInitialState());
    await page.goto('/');

    await expect(page.getByRole('heading', { name: 'AI QA & Release Engineer' })).toBeVisible();
    await expect(page.getByText('API Healthy (mock)')).toBeVisible();
    await expect(page.getByText('1 Suites')).toBeVisible();
    await expect(page.getByText('1 Flaky')).toBeVisible();
    await expect(page.getByText('Promote checkout-service v2.14.0 to production')).toBeVisible();
  });

  test('synthesizes an OpenAPI E2E test suite and triages a CI build failure log', async ({ page }) => {
    await mountMockApi(page, buildInitialState());
    await page.goto('/');
    await expect(page.getByText('API Healthy (mock)')).toBeVisible();

    const nav = page.getByRole('navigation', { name: 'QA & Release Modules' });
    await nav.getByRole('button', { name: 'E2E TestGen' }).click();
    await expect(page.getByRole('heading', { name: 'Spec-Driven Test Synthesizer' })).toBeVisible();

    await page.getByRole('button', { name: 'Synthesize Test Suite' }).click();
    await expect(
      page.getByText("Synthesized suite 'Deployments Contract Suite' with 3 test cases."),
    ).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Deployments Contract Suite' })).toBeVisible();

    await nav.getByRole('button', { name: 'CI/CD Triage' }).click();
    await expect(page.getByRole('heading', { name: 'Build Failure Log Triage' })).toBeVisible();
    await expect(page.getByText('test_checkout_discount_race')).toBeVisible();

    await page.getByRole('button', { name: 'Analyze CI Log' }).click();
    await expect(page.getByText('Triaged CI run (failed) -> timeout')).toBeVisible();
    await expect(page.getByText('checkout-ci · pytest-e2e')).toBeVisible();
  });

  test('evaluates Go/No-Go release gate with smoke probes and OTel telemetry pull', async ({ page }) => {
    await mountMockApi(page, buildInitialState());
    await page.goto('/');
    await expect(page.getByText('API Healthy (mock)')).toBeVisible();

    const nav = page.getByRole('navigation', { name: 'QA & Release Modules' });
    await nav.getByRole('button', { name: 'Release Gate' }).click();

    await expect(page.getByRole('heading', { name: 'checkout-service v2.14.0' })).toBeVisible();
    const blockedCard = page.locator('article', { hasText: 'payments-gateway v2.15.0-rc1' });
    await expect(blockedCard).toBeVisible();
    await expect(blockedCard.getByText('50/100')).toBeVisible();

    await blockedCard.getByRole('button', { name: 'Run Smoke Probe' }).click();
    await expect(page.getByText(/Smoke probe completed for v2\.15\.0-rc1: score 83\/100/)).toBeVisible();

    await blockedCard.getByRole('button', { name: 'Pull OTel Telemetry' }).click();
    await expect(
      page.getByText(/Pulled OTel telemetry for v2\.15\.0-rc1: 0\.1% err, 142ms p95/),
    ).toBeVisible();
    await expect(blockedCard.getByText('100/100')).toBeVisible();
  });

  test('executes HITL emergency rollback request and Release Manager approval', async ({ page }) => {
    await mountMockApi(page, buildInitialState());
    await page.goto('/');
    await expect(page.getByText('API Healthy (mock)')).toBeVisible();

    const nav = page.getByRole('navigation', { name: 'QA & Release Modules' });
    await nav.getByRole('button', { name: 'Release Gate' }).click();

    const degradedCard = page.locator('article', { hasText: 'payments-gateway v2.15.0-rc1' });
    await degradedCard.getByRole('button', { name: 'Request Rollback' }).click();
    await expect(
      page.getByText('Submitted emergency rollback for Release Manager approval.'),
    ).toBeVisible();

    await nav.getByRole('button', { name: 'Audit & Secrets' }).click();
    await expect(page.getByRole('heading', { name: 'SHA-256 Immutable Audit Trail' })).toBeVisible();

    const rollbackRow = page
      .locator('div.rounded-lg', { hasText: 'Rollback payments-gateway v2.15.0-rc1 -> v2.14.0' })
      .first();
    await expect(rollbackRow).toBeVisible();
    await rollbackRow.getByRole('button', { name: 'Approve' }).click();

    await expect(page.getByText('Approval approved.')).toBeVisible();
    await expect(rollbackRow.getByText('Decided by release-manager@acme-qa.local')).toBeVisible();
  });
});
