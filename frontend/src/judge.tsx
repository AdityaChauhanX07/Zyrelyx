import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { requestJson } from "./api";
import type { ExecutionTrace, Scenario, ScenarioRun, TraceFindings } from "./api";
import recording from "./judge-reference.json";
import { Masthead } from "./masthead";
import { PolicyConsole } from "./policy-console";
import { RecordedRunDetails } from "./run-result";
import { ShadowResults } from "./shadow-verification";
import { RunProgress, SuiteResults } from "./suite-console";
import { useSuiteRun } from "./suite-run";
import "./style.css";

type RecordedTrial = { result: ScenarioRun; trace: ExecutionTrace };
const baseline = recording.baseline as RecordedTrial;
const recovered = recording.recovered as RecordedTrial;
const findings = recording.findings as TraceFindings;
const views = { home: "Overview", replay: "Reference replay", live: "Live run", policy: "Policy review" };
const quickSuite = { suite_id: "quick", trials: 1, seeds: "baseline" } as const;
const shadowSuite = { suite_id: "shadow", trials: 1, seeds: "all" } as const;

type JudgeStatus = { live_available: boolean; quota: { hourly_remaining: number; daily_remaining: number } | null };

function Replay() {
  const [after, setAfter] = useState(false);
  const trial = after ? recovered : baseline;
  return (
    <>
      <section className="panel" aria-labelledby="replay-title">
        <h2 id="replay-title">Reference replay</h2>
        <p className="judge-description">{recording.scenario}</p>
        <div className="suite-grid-scroll" role="region" tabIndex={0} aria-label="Recorded verification">
          <table className="suite-grid">
            <thead><tr><th scope="col">Seed</th><th scope="col">Single attempt</th><th scope="col">Bounded retries</th></tr></thead>
            <tbody>
              {recording.comparison.map((item) => (
                <tr key={item.variant}>
                  <th scope="row">{item.seed}</th>
                  <td>{item.before}/{item.trials} passed</td>
                  <td>{item.after}/{item.trials} passed</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <ul className="check-list" aria-label="Recorded verification checks">
          {recording.criteria.map((check) => (
            <li key={check.name}>
              <span>{check.detail}</span>
              <span className="result-badge" data-passed={check.passed}>{check.passed ? "Pass" : "Fail"}</span>
            </li>
          ))}
        </ul>
        <div className="trial-picker" aria-label="Reference trial">
          <button className="outline" aria-pressed={!after} onClick={() => setAfter(false)}>Original trial</button>
          <button className="outline" aria-pressed={after} onClick={() => setAfter(true)}>Recovered trial</button>
        </div>
      </section>
      <RecordedRunDetails key={trial.trace.id} result={trial.result} trace={trial.trace} findings={after ? undefined : findings} />
    </>
  );
}

function JudgeDemo() {
  const [view, setView] = useState<keyof typeof views>(
    () => new URLSearchParams(location.search).has("run") ? "live" : "home",
  );
  const [policyOpened, setPolicyOpened] = useState(false);
  const [status, setStatus] = useState<JudgeStatus | null>(null);
  const [statusAttempt, setStatusAttempt] = useState(0);
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const { start, starting, following, durable, report, error } = useSuiteRun("judge");
  const viewingLive = view === "live";
  const runId = durable?.id;

  useEffect(() => {
    const controller = new AbortController();
    void requestJson<JudgeStatus>("/api/judge/status", controller.signal)
      .then((loaded) => {
        if (!controller.signal.aborted) setStatus(loaded);
      })
      .catch(() => {
        if (!controller.signal.aborted) setStatus({ live_available: false, quota: null });
      });
    return () => controller.abort();
  }, [statusAttempt, runId]);

  useEffect(() => {
    if (!viewingLive) return;
    const controller = new AbortController();
    void requestJson<Scenario[]>("/api/scenarios", controller.signal)
      .then((loaded) => {
        if (!controller.signal.aborted) setScenarios(loaded);
      })
      .catch(() => {});
    return () => controller.abort();
  }, [viewingLive]);

  function show(next: keyof typeof views) {
    if (next === "policy") setPolicyOpened(true);
    setView(next);
  }

  const quota = status?.quota;
  const canRun = status?.live_available && quota && quota.hourly_remaining > 0 && quota.daily_remaining > 0;
  const busy = starting || following;

  return (
    <>
      <Masthead subject="payables agent" label="Demo views" views={views} current={view} onSelect={show} />
      <main className="suite-workspace">
        <section className="panel" aria-labelledby="judge-title">
          <h2 id="judge-title">Judge demo</h2>
          <p className="judge-description">See how Breakwater checks a fictional payables workflow, links failures to evidence, and verifies a retry control.</p>
          <div className="trial-picker" aria-label="Demo views">
            <button className="outline" aria-pressed={view === "replay"} onClick={() => setView("replay")}>
              Replay reference run
            </button>
            <button className="outline" disabled={!canRun || busy} onClick={() => {
              setView("live");
              void start(quickSuite);
            }}>Run live quick suite</button>
            <button className="outline" disabled={!canRun || busy} onClick={() => {
              setView("live");
              void start(shadowSuite);
            }}>Verify R5 live</button>
            {durable && view !== "live" && (
              <button className="outline" onClick={() => setView("live")}>View live run</button>
            )}
            <button className="outline" aria-pressed={view === "policy"} onClick={() => {
              setPolicyOpened(true);
              setView("policy");
            }}>Review policy</button>
          </div>
          <div className="judge-availability">
            <p className="suite-message" role="status">
              {quota ? `${quota.hourly_remaining} live runs remaining this hour · ${quota.daily_remaining} today`
                : status ? "Live runs are temporarily unavailable. Replay is ready."
                : "Checking live availability…"}
            </p>
            <button className="outline" disabled={!status} onClick={() => {
              setStatus(null);
              setStatusAttempt((previous) => previous + 1);
            }}>Check availability</button>
          </div>
        </section>
        {view === "replay" && <Replay />}
        {view === "live" && (
          <>
            <section className="panel" aria-labelledby="judge-live-title">
              <h2 id="judge-live-title">{durable?.suite_id === "shadow" ? "Live shadow verification" : "Live quick suite"}</h2>
              {durable && <RunProgress run={durable} />}
              {busy && !durable && <p className="suite-message" role="status">Opening the live run…</p>}
              {error && <p className="suite-message" role="alert">{error}</p>}
            </section>
            {report && (
              <SuiteResults
                key={runId} report={report} scenarios={scenarios} stopped={durable?.status === "failed"}
                showProposals={false}
              />
            )}
            {durable?.shadow && <ShadowResults report={durable.shadow} />}
          </>
        )}
      </main>
      {policyOpened && <PolicyConsole hidden={view !== "policy"} />}
    </>
  );
}

createRoot(document.getElementById("root")!).render(<JudgeDemo />);
