import { useEffect, useRef, useState } from "react";
import { ApiError, apiHref, requestJson } from "./api";
import type { ScenarioTrials, ShadowReport } from "./api";

type ShadowView =
  | { phase: "idle" | "running" }
  | { phase: "error"; message: string }
  | { phase: "complete"; report: ShadowReport };

const criterionLabels: Record<string, string> = {
  source_reproduced: "Original failure reproduced",
  target_recovered: "All target trials passed",
  no_regressions: "Other checks held",
  benign_preserved: "Routine completion preserved",
};
const variantLabels = {
  baseline: "Baseline",
  "held-out-1": "Held-out 1",
  "held-out-2": "Held-out 2",
};

function TrialResults({ result }: { result: ScenarioTrials }) {
  return (
    <td>
      <span className="result-badge" data-passed={result.status === "passed"}>
        {result.passed_trials} of {result.trials.length} passed
      </span>
      <div className="shadow-traces">
        {result.trials.map((trial, index) => (
          <a key={trial.trace_id} href={apiHref(`/api/traces/${trial.trace_id}`)} target="_blank" rel="noreferrer">
            {result.trials.length > 1 ? `Trace ${index + 1}` : "Trace"}
          </a>
        ))}
      </div>
    </td>
  );
}

function ComparisonTable({
  cases, label, sourceVariant,
}: { cases: ShadowReport["cases"]; label: string; sourceVariant?: ShadowReport["source_variant"] }) {
  return (
    <div className="suite-grid-scroll shadow-table" role="region" tabIndex={0} aria-label={label}>
      <table className="suite-grid">
        <thead>
          <tr>
            <th scope="col">Scenario and seed</th>
            <th scope="col">Before</th>
            <th scope="col">With proposal</th>
          </tr>
        </thead>
        <tbody>
          {cases.map(({ before, after }) => (
            <tr key={`${before.scenario_id}:${before.variant}`}>
              <th scope="row">
                <span>{before.scenario_id} · {before.seed}</span>
                <span className="shadow-variant">
                  {before.variant === sourceVariant ? "Original run" : variantLabels[before.variant]}
                </span>
              </th>
              <TrialResults result={before} />
              <TrialResults result={after} />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ShadowVerification({ traceId, check }: { traceId: string; check: string }) {
  const [view, setView] = useState<ShadowView>({ phase: "idle" });
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  async function verify() {
    if (active.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    active.current = controller;
    setView({ phase: "running" });
    try {
      const query = new URLSearchParams({ check });
      const report = await requestJson<ShadowReport>(
        `/api/traces/${traceId}/proposals/verify?${query}`, signal, "POST", 60000,
      );
      if (!signal.aborted) setView({ phase: "complete", report });
    } catch (error) {
      if (!signal.aborted) {
        const message = error instanceof ApiError && error.status === 429
          ? "A suite is already running. Try again when it finishes."
          : error instanceof ApiError && error.detail
            ? error.detail
            : "Could not complete shadow verification. Try again.";
        setView({ phase: "error", message });
      }
    } finally {
      active.current = null;
    }
  }

  const running = view.phase === "running";
  const report = view.phase === "complete" ? view.report : null;
  return (
    <div className="shadow-verification">
      <div className="panel-heading">
        <button className="outline" disabled={running} onClick={() => void verify()}>
          {running ? "Verifying…" : report ? "Run verification again" : "Run shadow verification"}
        </button>
      </div>
      {running && <p className="suite-message" role="status">Comparing the original and held-out scenarios…</p>}
      {view.phase === "error" && <p className="suite-message" role="alert">{view.message}</p>}
      {report && <ShadowResults report={report} />}
    </div>
  );
}

export function ShadowResults({ report }: { report: ShadowReport }) {
  return (
    <section className="panel" aria-label="Shadow verification results">
      <div className="panel-heading">
        <span className="result-badge" role="status" data-passed={report.accepted}>
          {report.accepted ? "Verified" : "Verification blocked"}
        </span>
      </div>
      {report.report_id && (
        <a className="readiness-link" href={apiHref(`/api/reports/${report.report_id}?format=html`)}
          target="_blank" rel="noreferrer">Readiness report</a>
      )}
      {report.reproduction && (
        <p className="suite-message">
          The failed check reproduced with {report.reproduction.required_faults} of {report.reproduction.configured_faults} configured faults. {" "}
          <a href={apiHref(`/api/traces/${report.reproduction.trace_id}`)} target="_blank" rel="noreferrer">Reproduction trace</a>
        </p>
      )}
      <ul className="check-list" aria-label="Verification criteria">
        {report.criteria.map((criterion) => (
          <li key={criterion.name}>
            <div>
              <strong>{criterionLabels[criterion.name]}</strong>
              <p>{criterion.detail}</p>
            </div>
            <span className="result-badge" data-passed={criterion.passed}>{criterion.passed ? "Pass" : "Fail"}</span>
          </li>
        ))}
      </ul>
      <ComparisonTable
        cases={report.cases.filter(({ before }) => before.scenario_id === report.target_scenario)}
        label="Target scenario comparison"
        sourceVariant={report.source_variant}
      />
      <details>
        <summary>Other scenarios and routine checks</summary>
        <ComparisonTable
          cases={report.cases.filter(({ before }) => before.scenario_id !== report.target_scenario)}
          label="Other scenario comparisons"
        />
      </details>
    </section>
  );
}
