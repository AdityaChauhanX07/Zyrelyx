const apiUrl = (import.meta.env.VITE_API_URL ?? "").replace(/\/$/, "");

export async function requestJson<T>(
  path: string, signal: AbortSignal, method: "GET" | "POST" = "GET",
): Promise<T> {
  const response = await fetch(apiUrl + path, {
    method,
    signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
    cache: "no-store",
  });
  if (!response.ok) {
    throw new Error(`API returned HTTP ${response.status}`);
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

export interface ExecutionTrace {
  id: string;
  spans: {
    kind: string;
    name: string;
    duration_ms: number;
    outcome: string;
    reference: string | null;
    http_status: number | null;
  }[];
}
