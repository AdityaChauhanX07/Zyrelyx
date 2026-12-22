import { useEffect, useRef, useState } from "react";
import { apiHref, requestJson } from "./api";
import type { DurableRun, Scenario, ScenarioTrials, ScenarioVariant, SeedSelection, SuiteDefinition, SuiteRun } from "./api";
import { RunDetails } from "./run-result";
import { useSuiteRun } from "./suite-run";

type SuiteCatalog = { phase: "loading" | "error" } | { phase: "ready"; suites: SuiteDefinition[] };
type SuiteOptions = { id: string; trials: number; seeds: SeedSelection; coverageSeed: string | null };

const suiteLabels: Record<string, string> = {
  quick: "Quick suite", full: "Full suite", regression: "Regression suite", coverage: "Coverage suite",
  shadow: "R5 shadow verification",
};
const variantLabels: Record<ScenarioVariant, string> = {
  baseline: "Baseline",
  "held-out-1": "Held-out 1",
  "held-out-2": "Held-out 2",
};
const resultLabels = { pending: "In progress", passed: "Passed", failed: "Failed", flaky: "Flaky" };
const runLabels = { queued: "Queued", running: "Running", completed: "Completed", failed: "Stopped" };

function caseKey(result: ScenarioTrials) {
  return `${result.scenario_id}:${result.variant}`;
}

function defaultOptions(suite: SuiteDefinition): SuiteOptions {
  return {
    id: suite.id,
    trials: suite.default_trials,
    seeds: suite.default_seeds,
    coverageSeed: suite.default_coverage_seed == null ? null : String(suite.default_coverage_seed),
  };
}

export function SuiteConsole({ scenarios, hidden }: { scenarios: Scenario[]; hidden: boolean }) {
  const [catalog, setCatalog] = useState<SuiteCatalog>({ phase: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [options, setOptions] = useState<SuiteOptions | null>(null);
  const { start, starting, following, durable, report, error } = useSuiteRun();
  const running = starting || following;

  useEffect(() => {
    const controller = new AbortController();
    void requestJson<SuiteDefinition[]>("/api/suites", controller.signal)
      .then((suites) => {
        if (controller.signal.aborted) return;
        setCatalog({ phase: "ready", suites });
        if (suites[0]) setOptions(defaultOptions(suites[0]));
      })
      .catch(() => {
        if (!controller.signal.aborted) setCatalog({ phase: "error" });
      });
    return () => controller.abort();
  }, [attempt]);

  const fixedSeeds = catalog.phase === "ready"
    && catalog.suites.find((suite) => suite.id === options?.id)?.fixed_seeds;

  return (
    <main className="suite-workspace" hidden={hidden}>
      <section className="panel suite-settings" aria-labelledby="suite-title">
        <h2 id="suite-title">Suite results</h2>
        {catalog.phase === "loading" && <p role="status">Loading suites…</p>}
        {catalog.phase === "error" && (
          <>
            <p role="alert">Could not load suites.</p>
            <button className="outline" onClick={() => {
              setCatalog({ phase: "loading" });
              setAttempt((previous) => previous + 1);
            }}>Retry suites</button>
          </>
        )}
        {catalog.phase === "ready" && !options && <p>No suites are available.</p>}
        {catalog.phase === "ready" && options && !following && (
          <form onSubmit={(event) => {
            event.preventDefault();
            if (running) return;
            void start({
              suite_id: options.id,
              trials: options.trials,
              seeds: options.seeds,
              coverage_seed: options.coverageSeed === null ? undefined : Number(options.coverageSeed),
            });
          }}>
            <fieldset disabled={running} className="suite-options">
              <label>
                Suite
                <select value={options.id} onChange={(event) => {
                  const suite = catalog.suites.find((item) => item.id === event.currentTarget.value);
                  if (suite) setOptions(defaultOptions(suite));
                }}>
                  {catalog.suites.map((suite) => (
                    <option value={suite.id} key={suite.id}>
                      {suiteLabels[suite.id] ?? suite.id} · {suite.scenario_ids.length} scenarios
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Trials per seed
                <select value={options.trials} onChange={(event) => {
                  setOptions({ ...options, trials: Number(event.currentTarget.value) });
                }}>
                  {[1, 2, 3].map((trials) => <option key={trials} value={trials}>{trials}</option>)}
                </select>
              </label>
              {options.coverageSeed !== null ? (
                <label>
                  Coverage seed
                  <input type="number" min={0} max={4294967295} required value={options.coverageSeed}
                    onChange={(event) => setOptions({ ...options, coverageSeed: event.currentTarget.value })} />
                </label>
              ) : (
                <label>
                  Seeds
                  <select value={options.seeds} disabled={fixedSeeds} onChange={(event) => {
                    setOptions({ ...options, seeds: event.currentTarget.value as SeedSelection });
                  }}>
                    <option value="baseline">{fixedSeeds ? "Pinned per case" : "Baseline"}</option>
                    <option value="held-out">Held-out only</option>
                    <option value="all">Baseline and held-out</option>
                  </select>
                </label>
              )}
              <button className="primary" type="submit">{running ? "Running…" : "Run suite"}</button>
            </fieldset>
          </form>
        )}
        {durable && <RunProgress run={durable} />}
        {running && !durable && (
          <p className="suite-message" role="status">
            {starting ? "Running the selected suite…" : "Opening saved suite…"}
          </p>
        )}
        {error && <p className="suite-message" role="alert">{error}</p>}
      </section>
      {report && (
        <SuiteResults
          key={durable?.id ?? report.report_id ?? report.suite_id}
          report={report} scenarios={scenarios} stopped={durable?.status === "failed"}
        />
      )}
    </main>
  );
}

export function SuiteResults({
  report, scenarios, stopped, showProposals = true,
}: { report: SuiteRun; scenarios: Scenario[]; stopped: boolean; showProposals?: boolean }) {
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const selected = report.results.find((result) => caseKey(result) === selectedKey);
  const names = new Map(scenarios.map((scenario) => [scenario.id, scenario.title]));
  return (
    <>
      <SuiteGrid report={report} names={names} selected={selected ?? null} stopped={stopped}
        onSelect={(result) => setSelectedKey(caseKey(result))} />
      {selected && (
        <TrialInspector
          key={selected.trials[0].trace_id}
          result={selected}
          showProposals={showProposals}
          title={names.get(selected.scenario_id) ?? selected.scenario_id}
          seedLabel={report.coverage_seed != null ? `Sample seed ${selected.seed}` : (
            report.suite_id === "regression" ? `Pinned seed ${selected.seed}`
              : `${variantLabels[selected.variant]} · Seed ${selected.seed}`
          )}
        />
      )}
    </>
  );
}

export function RunProgress({ run }: { run: DurableRun }) {
  return (
    <div className="suite-progress">
      <p className="suite-message" role="status">
        {suiteLabels[run.suite_id] ?? run.suite_id} · {runLabels[run.status]} · {run.completed_trials} of {run.total_trials} trials complete
      </p>
      <progress aria-label="Suite progress" value={run.completed_trials} max={run.total_trials} />
    </div>
  );
}

type GridProps = {
  report: SuiteRun;
  names: Map<string, string>;
  selected: ScenarioTrials | null;
  stopped: boolean;
  onSelect: (result: ScenarioTrials) => void;
};

function SuiteGrid({ report, names, selected, stopped, onSelect }: GridProps) {
  const isRegression = report.suite_id === "regression";
  const isCoverage = report.coverage_seed != null;
  const rows = new Map<string, Map<ScenarioVariant, ScenarioTrials>>();
  for (const result of report.results) {
    const row = rows.get(result.scenario_id) ?? new Map<ScenarioVariant, ScenarioTrials>();
    row.set(result.variant, result);
    rows.set(result.scenario_id, row);
  }

  return (
    <section className="panel" aria-labelledby="suite-grid-title">
      <div className="panel-heading">
        <h2 id="suite-grid-title" tabIndex={-1}>{suiteLabels[report.suite_id] ?? report.suite_id} results</h2>
        <p className="verdict" role="status">
          <span className="result-badge" data-passed="true">{report.passed_trials} passed</span>
          <span className="result-badge" data-passed="false">{report.failed_trials} failed</span>
        </p>
      </div>
      {isCoverage && <p className="muted">Coverage seed {report.coverage_seed}</p>}
      {report.report_id && (
        <a className="readiness-link" href={apiHref(`/api/reports/${report.report_id}?format=html`)}
          target="_blank" rel="noreferrer">Readiness report</a>
      )}
      <div className="suite-grid-scroll" tabIndex={0} role="region" aria-label="Scenario and seed results">
        <table className="suite-grid" data-multiple={report.variants.length > 1}>
          <thead>
            <tr>
              <th scope="col">Scenario</th>
              {report.variants.map((variant) => {
                const sample = isCoverage && report.results.find((result) => result.variant === variant);
                const label = sample ? `Seed ${sample.seed}` : variantLabels[variant];
                return <th scope="col" key={variant}>{isRegression ? "Pinned trial" : label}</th>;
              })}
            </tr>
          </thead>
          <tbody>
            {[...rows].map(([scenarioId, cases]) => (
              <tr key={scenarioId}>
                <th scope="row">
                  <span className="scenario-id">{scenarioId}</span>
                  {names.get(scenarioId)}
                </th>
                {report.variants.map((variant) => {
                  const result = cases.get(variant);
                  const seedLabel = (isRegression || isCoverage) && result ? `seed ${result.seed}` : variantLabels[variant];
                  const pending = result?.status === "pending";
                  const label = pending && stopped ? "Incomplete" : result && resultLabels[result.status];
                  const count = pending
                    ? `${result.trials.length} of ${report.trials_per_variant} trials complete`
                    : `${result?.passed_trials} of ${report.trials_per_variant} trials passed`;
                  return (
                    <td key={variant}>
                      {result?.trials.length ? (
                        <button
                          type="button"
                          className="suite-cell"
                          data-status={result.status}
                          aria-pressed={result === selected}
                          aria-label={`${scenarioId} ${seedLabel}, ${label}, ${count}`}
                          onClick={() => onSelect(result)}
                        >
                          <strong>{result.passed_trials}/{report.trials_per_variant}</strong>
                          <span>{label}</span>
                          {pending && <span>{result.trials.length} complete</span>}
                          {isRegression && <span>Seed {result.seed}</span>}
                        </button>
                      ) : (
                        <span className="muted">{pending ? (stopped ? "Not run" : "Waiting") : "No result"}</span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function TrialInspector({ result, title, seedLabel, showProposals }: {
  result: ScenarioTrials; title: string; seedLabel: string; showProposals: boolean;
}) {
  const [trialIndex, setTrialIndex] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  const trial = result.trials[trialIndex];

  useEffect(() => heading.current?.focus(), []);

  return (
    <div className="suite-inspector">
      <section className="panel" aria-labelledby="trial-title">
        <div className="panel-heading">
          <h2 id="trial-title" ref={heading} tabIndex={-1}>{result.scenario_id} · {title}</h2>
          <a href="#suite-grid-title">Back to results</a>
        </div>
        <p className="muted">{seedLabel}</p>
        <div className="trial-picker" aria-label="Trials">
          {result.trials.map((item, index) => (
            <button
              key={item.trace_id}
              type="button"
              className="outline"
              aria-pressed={index === trialIndex}
              onClick={() => setTrialIndex(index)}
            >
              Trial {index + 1} · {item.passed ? "Passed" : "Failed"}
            </button>
          ))}
        </div>
      </section>
      <RunDetails key={trial.trace_id} result={trial} showProposals={showProposals} />
    </div>
  );
}
