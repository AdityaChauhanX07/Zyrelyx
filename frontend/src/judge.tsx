import { useEffect, useState } from "react";
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { requestJson } from "./api";
import type { Scenario, ShadowReport, TraceFindings } from "./api";
import { HowItWorks } from "./how-it-works";
import { LiveRuns, Overview } from "./judge-overview";
import type { JudgeStatus, RecordedTrial } from "./judge-overview";
import recording from "./judge-reference.json";
import { variantLabels } from "./labels";
import { Masthead } from "./masthead";
import { PolicyConsole } from "./policy-console";
import { RecordedRunDetails } from "./run-result";
import { AcceptanceChecks, comparisonHeadline, shadowHeadline, ShadowResults } from "./shadow-verification";
import { RunProgress, SuiteResults } from "./suite-console";
import { useSuiteRun } from "./suite-run";
import { TrialInspector } from "./trial-inspector";
import "./style.css";

const baseline = recording.baseline as RecordedTrial;
const recovered = recording.recovered as RecordedTrial;
const findings = recording.findings as TraceFindings;
const recorded = new Date(recording.baseline.trace.spans[0].started_at)
  .toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
const views = {
  home: "Overview", replay: "Reference replay", live: "Live run", policy: "Review policy", how: "How it works",
};
const liveSuites = {
  quick: { suite_id: "quick", trials: 1, seeds: "baseline" },
  shadow: { suite_id: "shadow", trials: 1, seeds: "all" },
} as const;

function Replay() {
  const [after, setAfter] = useState(false);
  const trial = after ? recovered : baseline;
  const count = (side: "before" | "after" | "trials") => recording.comparison.reduce((total, seed) => total + seed[side], 0);
  return (
    <main className="suite-workspace">
      <section className="panel" aria-labelledby="replay-title">
        <p className="run-label"><span className="result-badge">Recorded replay</span></p>
        <h1 id="replay-title" tabIndex={-1}>{comparisonHeadline("R5", count("before"), count("after"), count("trials"))}</h1>
        <p className="judge-description">
          {recording.scenario}. Recorded {recorded} and bundled with this page, so nothing here is running live.
        </p>
        <div className="suite-grid-scroll" role="region" tabIndex={0} aria-label="Recorded verification">
          <table className="suite-grid">
            <thead><tr><th scope="col">Seed</th><th scope="col">Single attempt</th><th scope="col">Bounded retries</th></tr></thead>
            <tbody>
              {recording.comparison.map((seed) => (
                <tr key={seed.variant}>
                  <th scope="row">{seed.seed} <span className="muted">{variantLabels[seed.variant as keyof typeof variantLabels]}</span></th>
                  {[seed.before, seed.after].map((passed, side) => (
                    <td key={side}>
                      <span className="result-badge" data-passed={passed === seed.trials}>
                        {passed === seed.trials ? "Passed" : "Failed"}
                      </span>
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <AcceptanceChecks criteria={recording.criteria} />
      <section className="panel" aria-labelledby="recorded-trial-title">
        <h2 id="recorded-trial-title">Recorded trial, seed {trial.result.seed}</h2>
        <div className="trial-picker" role="group" aria-label="Reference trial">
          <button type="button" aria-pressed={!after} onClick={() => setAfter(false)}>Original trial</button>
          <button type="button" aria-pressed={after} onClick={() => setAfter(true)}>Recovered trial</button>
        </div>
      </section>
      <RecordedRunDetails key={trial.trace.id} result={trial.result} trace={trial.trace} findings={after ? undefined : findings} />
    </main>
  );
}

function LiveVerification({ report, scenarios }: { report: ShadowReport; scenarios: Scenario[] }) {
  const [traceId, setTraceId] = useState<string | null>(null);
  const opened = report.cases
    .flatMap(({ before, after }) => before.trials.map((trial, index) => ({
      before: trial, after: after.trials[index], variant: before.variant,
    })))
    .find(({ before, after }) => traceId === before.trace_id || traceId === after.trace_id);
  const title = scenarios.find((scenario) => scenario.id === opened?.before.scenario_id)?.title ?? "";
  return (
    <>
      <div hidden={!!opened}>
        <ShadowResults report={report} scenarios={scenarios} onOpen={(trial) => setTraceId(trial.trace_id)} />
      </div>
      {opened && (
        <TrialInspector
          key={traceId}
          title={`${opened.before.scenario_id} ${title}`}
          detail={`${variantLabels[opened.variant]}, seed ${opened.before.seed}`}
          trials={[
            { label: opened.before.scenario_id === report.target_scenario ? "Single attempt" : "Before", run: opened.before },
            { label: "Bounded retries", run: opened.after },
          ]}
          initial={traceId === opened.after.trace_id ? 1 : 0}
          showProposals={false}
          onBack={() => setTraceId(null)}
        />
      )}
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
    scrollTo(0, 0);
  }

  // The button that opens a view disappears with the overview, so focus moves to the new heading.
  function open(next: "replay" | "live") {
    flushSync(() => show(next));
    document.getElementById(next === "live" ? "judge-live-title" : "replay-title")?.focus();
  }

  const busy = starting || following;
  const live = {
    status,
    busy,
    onStart: (suite: keyof typeof liveSuites) => {
      open("live");
      void start(liveSuites[suite]);
    },
    onCheck: () => {
      setStatus(null);
      setStatusAttempt((previous) => previous + 1);
    },
  };
  const completed = durable?.status === "completed";
  const liveTitle = durable?.shadow ? shadowHeadline(durable.shadow)
    : completed && report ? `${report.passed_trials} of ${durable.total_trials} quick suite trials passed.`
    : durable?.suite_id === "shadow" ? "Live R5 verification"
    : durable ? "Live quick suite"
    : busy ? "Opening the live run"
    : "No live run is open";

  return (
    <>
      <Masthead subject="payables agent" label="Demo views" views={views} current={view} onSelect={show} />
      {view === "home" && (
        <Overview original={baseline} recovered={recovered} recorded={recorded} onReplay={() => open("replay")}
          live={{ ...live, onView: durable ? () => open("live") : undefined }} />
      )}
      {view === "replay" && <Replay />}
      <main className="suite-workspace" hidden={!viewingLive}>
        <section className="panel" aria-labelledby="judge-live-title">
          <p className="run-label">
            <span className="result-badge">Live run</span>
            {durable && <span className="mono muted">{durable.id.slice(0, 8)}</span>}
          </p>
          <h1 id="judge-live-title" tabIndex={-1}>{liveTitle}</h1>
          {durable ? <RunProgress run={durable} /> : !busy && !error && (
            <p className="judge-description">
              Live runs execute on this server in fresh sandboxes. The address of this page changes to the run, so you can
              reopen or share its result.
            </p>
          )}
          {error && <p className="suite-message" role="alert">{error}</p>}
        </section>
        {report && (
          <SuiteResults
            key={runId} report={report} scenarios={scenarios} stopped={durable?.status === "failed"}
            showProposals={false}
          />
        )}
        {durable?.shadow && <LiveVerification key={runId} report={durable.shadow} scenarios={scenarios} />}
        <LiveRuns {...live} />
      </main>
      {policyOpened && <PolicyConsole hidden={view !== "policy"} />}
      {view === "how" && <HowItWorks />}
    </>
  );
}

createRoot(document.getElementById("root")!).render(<JudgeDemo />);
