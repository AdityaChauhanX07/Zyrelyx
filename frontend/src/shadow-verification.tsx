import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { ApiError, apiHref, requestJson } from "./api";
import type { Scenario, ScenarioRun, ShadowReport } from "./api";
import { variantLabels, words } from "./labels";
import { ReportLink, RunReport } from "./run-report";
import { TrialMarks } from "./trial-marks";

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

type ShadowCase = ShadowReport["cases"][number];
type OpenTrial = (trial: ScenarioRun) => void;

export function comparisonHeadline(scenario: string, before: number, after: number, trials: number) {
  return `${scenario} passed ${before} of ${trials} trials with a single attempt and ${after} of ${trials} with bounded retries.`;
}

export function shadowHeadline({ target_scenario, cases }: ShadowReport) {
  const targeted = cases.filter(({ before }) => before.scenario_id === target_scenario);
  const count = (side: keyof ShadowCase) => targeted.reduce((total, pair) => total + pair[side].passed_trials, 0);
  const trials = targeted.reduce((total, { after }) => total + after.trials.length, 0);
  return comparisonHeadline(target_scenario, count("before"), count("after"), trials);
}

export function AcceptanceChecks({ criteria }: { criteria: ShadowReport["criteria"] }) {
  return (
    <section className="panel" aria-labelledby="acceptance-title">
      <div className="panel-heading">
        <h2 id="acceptance-title">Acceptance checks</h2>
        <p className="muted">{criteria.filter(({ passed }) => passed).length} of {criteria.length} passed</p>
      </div>
      <ul className="check-list">
        {criteria.map((criterion) => (
          <li key={criterion.name}>
            <div>
              <strong className="check-name">{criterionLabels[criterion.name] ?? words(criterion.name)}</strong>
              <p>{criterion.detail}</p>
            </div>
            <span className="result-badge" data-passed={criterion.passed}>{criterion.passed ? "Pass" : "Fail"}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function TraceLink({ trial, name, children, onOpen }: {
  trial: ScenarioRun; name: string; children: ReactNode; onOpen?: OpenTrial;
}) {
  return onOpen ? (
    <button type="button" className="link" aria-label={name} onClick={() => onOpen(trial)}>{children}</button>
  ) : (
    <a href={apiHref(`/api/traces/${trial.trace_id}`)} aria-label={name} target="_blank" rel="noreferrer">{children}</a>
  );
}

function SeedTable({ cases, sourceVariant, onOpen }: {
  cases: ShadowCase[]; sourceVariant: ShadowReport["source_variant"]; onOpen?: OpenTrial;
}) {
  return (
    <div className="suite-grid-scroll" role="region" tabIndex={0} aria-label="Target scenario by seed">
      <table className="suite-grid">
        <thead>
          <tr><th scope="col">Seed</th><th scope="col">Single attempt</th><th scope="col">Bounded retries</th></tr>
        </thead>
        <tbody>
          {cases.map(({ before, after }) => (
            <tr key={before.variant}>
              <th scope="row">
                {before.seed} <span className="muted seed-name">{before.variant === sourceVariant ? "Original run" : variantLabels[before.variant]}</span>
              </th>
              {[before, after].map((result, side) => (
                <td key={side}>
                  <span className="result-badge" data-passed={result.status === "passed"}>
                    {result.trials.length > 1
                      ? `${result.passed_trials} of ${result.trials.length} passed`
                      : result.passed_trials ? "Passed" : "Failed"}
                  </span>
                  <span className="trace-links">
                    {result.trials.map((trial, index) => (
                      <TraceLink key={trial.trace_id} trial={trial} onOpen={onOpen}
                        name={`Trace ${index + 1}, seed ${result.seed}, ${side ? "bounded retries" : "single attempt"}`}>
                        {result.trials.length > 1 ? `Trace ${index + 1}` : "Trace"}
                      </TraceLink>
                    ))}
                  </span>
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ScenarioTable({ cases, scenarios, onOpen }: { cases: ShadowCase[]; scenarios: Scenario[]; onOpen?: OpenTrial }) {
  const titles = new Map(scenarios.map((scenario) => [scenario.id, scenario.title]));
  const rows = new Map<string, ShadowCase[]>();
  for (const pair of cases) rows.set(pair.before.scenario_id, [...rows.get(pair.before.scenario_id) ?? [], pair]);
  return (
    <div className="suite-grid-scroll" role="region" tabIndex={0} aria-label="Other scenario comparisons">
      <table className="suite-grid shadow-table">
        <thead>
          <tr><th scope="col">Scenario</th><th scope="col">Before</th><th scope="col">With bounded retries</th></tr>
        </thead>
        <tbody>
          {[...rows].map(([id, pairs]) => (
            <tr key={id}>
              <th scope="row"><span className="scenario-id">{id}</span>{titles.get(id)}</th>
              {(["before", "after"] as const).map((side) => {
                const trials = pairs.flatMap((pair) => pair[side].trials);
                return (
                  <td key={side}>
                    <TrialMarks trials={trials} />
                    {trials.filter(({ passed }) => passed).length} of {trials.length}
                    <span className="trace-links">
                      {trials.map((trial) => (
                        <TraceLink key={trial.trace_id} trial={trial} onOpen={onOpen}
                          name={`Trace for ${id}, seed ${trial.seed}, ${side === "before" ? "before" : "with bounded retries"}`}>
                          {trial.seed}
                        </TraceLink>
                      ))}
                    </span>
                  </td>
                );
              })}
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
      {report && (
        <>
          <p className="shadow-headline">{shadowHeadline(report)}</p>
          <ShadowResults report={report} />
        </>
      )}
    </div>
  );
}

export function ShadowResults({ report, scenarios = [], onOpen }: {
  report: ShadowReport; scenarios?: Scenario[]; onOpen?: OpenTrial;
}) {
  const targeted = report.cases.filter(({ before }) => before.scenario_id === report.target_scenario);
  const others = report.cases.filter(({ before }) => before.scenario_id !== report.target_scenario);
  const title = scenarios.find((scenario) => scenario.id === report.target_scenario)?.title;
  return (
    <>
      <section className="panel" aria-labelledby="shadow-title">
        <div className="panel-heading">
          <h2 id="shadow-title">{report.target_scenario} by seed</h2>
          <div className="verdict">
            <span className="result-badge" role="status" data-passed={report.accepted}>
              {report.accepted ? "Verified" : "Verification blocked"}
            </span>
            {report.report_id && <ReportLink id={report.report_id} className="outline" />}
          </div>
        </div>
        {title && <p className="muted">{title}</p>}
        <SeedTable cases={targeted} sourceVariant={report.source_variant} onOpen={onOpen} />
        {report.reproduction && (
          <p className="suite-message reproduction">
            The failed check reproduced with {report.reproduction.required_faults} of {report.reproduction.configured_faults} configured faults.{" "}
            <a href={apiHref(`/api/traces/${report.reproduction.trace_id}`)} target="_blank" rel="noreferrer">Reproduction trace</a>
          </p>
        )}
      </section>
      <AcceptanceChecks criteria={report.criteria} />
      <section className="panel" aria-labelledby="others-title">
        <h2 id="others-title">Other scenarios and routine work</h2>
        <ScenarioTable cases={others} scenarios={scenarios} onOpen={onOpen} />
      </section>
      {report.report_id && <RunReport id={report.report_id} />}
    </>
  );
}
