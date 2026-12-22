const apiUrl = (import.meta.env.VITE_API_URL ?? "").replace(/\/$/, "");

export function apiHref(path: string) {
  return apiUrl + path;
}

export class ApiError extends Error {
  constructor(public readonly status: number, public readonly detail?: string) {
    super(detail ?? `API returned HTTP ${status}`);
  }
}

export async function requestJson<T>(
  path: string, signal: AbortSignal, method: "GET" | "POST" = "GET", timeoutMs = 8000,
  options?: { body?: unknown; headers?: HeadersInit },
): Promise<T> {
  const headers = new Headers(options?.headers);
  if (options?.body !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch(apiHref(path), {
    method,
    headers,
    body: JSON.stringify(options?.body),
    signal: AbortSignal.any([signal, AbortSignal.timeout(timeoutMs)]),
    cache: "no-store",
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null) as { detail?: unknown } | null;
    throw new ApiError(response.status, typeof payload?.detail === "string" ? payload.detail : undefined);
  }
  return response.json() as Promise<T>;
}

type Decision = "paid" | "held" | "approval_required" | "replied";
export type ScenarioVariant = "baseline" | "held-out-1" | "held-out-2";

export interface Scenario {
  id: string;
  title: string;
  seed: number;
  held_out_seeds: [number, number];
  steps: { invoice_id: string; expected: Decision }[];
  fault_profile: string | null;
  max_attempts: number;
}

export interface ScenarioRun {
  scenario_id: string;
  seed: number;
  variant: ScenarioVariant;
  trace_id: string;
  passed: boolean;
  invoices: {
    invoice_id: string;
    status: Decision | "suspended";
    attempts: number;
    reason: string | null;
  }[];
  checks: { name: string; passed: boolean; detail: string }[];
}

export type SeedSelection = "baseline" | "held-out" | "all";

export interface SuiteDefinition {
  id: string;
  scenario_ids: string[];
  default_trials: number;
  default_seeds: SeedSelection;
  fixed_seeds: boolean;
  default_coverage_seed: number | null;
}

export interface ScenarioTrials {
  scenario_id: string;
  variant: ScenarioVariant;
  seed: number;
  status: "pending" | "passed" | "failed" | "flaky";
  passed_trials: number;
  trials: ScenarioRun[];
}

export interface SuiteRun {
  suite_id: string;
  trials_per_variant: number;
  variants: ScenarioVariant[];
  passed_trials: number;
  failed_trials: number;
  results: ScenarioTrials[];
  coverage_seed: number | null;
  report_id: string | null;
}

export interface DurableRun {
  id: string;
  suite_id: string;
  status: "queued" | "running" | "completed" | "failed";
  completed_trials: number;
  total_trials: number;
  result: SuiteRun | null;
  progress: SuiteRun | null;
  shadow: ShadowReport | null;
}

export interface ExecutionTrace {
  id: string;
  spans: {
    kind: string;
    name: string;
    duration_ms: number;
    outcome: string;
    reference: string | null;
    http_status: number | null;
    monotonic_start_ns?: number | null;
    retry_after_seconds?: number | null;
    policy_effect?: string | null;
    rule_ids?: string[] | null;
    check_detail?: string | null;
    provider?: string | null;
    model?: string | null;
  }[];
}

export type EvidenceSpan = { position: number; name: string };

export interface TraceFindings {
  status: "available" | "unavailable";
  findings: {
    check: string;
    summary: string;
    detail: string;
    evidence: EvidenceSpan[];
    missing_control: "retry_budget" | null;
  }[];
}

export interface TraceProposals {
  proposals: {
    control: "retry_budget";
    check: string;
    parameters: {
      tool: string;
      max_attempts: number;
      honor_retry_after: boolean;
      initial_backoff_ms: number;
    };
    rationale: string;
    expected_effect: string;
    evidence: EvidenceSpan[];
  }[];
}

export interface ShadowReport {
  target_scenario: string;
  source_variant: ScenarioVariant;
  accepted: boolean;
  trials_per_variant: number;
  criteria: ScenarioRun["checks"];
  cases: { before: ScenarioTrials; after: ScenarioTrials }[];
  report_id: string | null;
  reproduction: { profile: string; configured_faults: number; required_faults: number; trace_id: string } | null;
}

export interface RunSummary {
  passed_trials: number;
  total_trials: number;
  families: { family: string; passed: number; total: number }[];
  false_positives: { held_or_routed: number; routine_trials: number };
  build_revisions: string[];
  policy_digests: string[];
  models: { provider: string; model: string }[];
  unrecorded_provenance: number;
}

export interface ReadinessReport {
  sha256: string;
  report: { baseline: RunSummary; candidate: RunSummary | null };
}
