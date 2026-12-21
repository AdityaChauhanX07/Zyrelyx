import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { requestJson } from "./api";
import type { Scenario, ScenarioRun, ScenarioVariant } from "./api";
import { PolicyConsole } from "./policy-console";
import { decisionLabel, RunDetails, words } from "./run-result";
import { SuiteConsole } from "./suite-console";
import "./style.css";

type Catalog = { phase: "loading" | "error" } | { phase: "ready"; scenarios: Scenario[] };
type RunView =
  | { phase: "idle" | "running" | "error" }
  | { phase: "complete"; result: ScenarioRun };

const statusLabel = {
  checking: "Checking connection",
  online: "API online",
  offline: "API unavailable",
};

function Console() {
  const [view, setView] = useState<"scenarios" | "suites" | "policies">(() => {
    const requestedView = new URLSearchParams(location.search).get("view");
    return requestedView === "policies" || requestedView === "suites" ? requestedView : "scenarios";
  });
  const [suiteOpened, setSuiteOpened] = useState(view === "suites");
  const [policiesOpened, setPoliciesOpened] = useState(view === "policies");
  const [status, setStatus] = useState<keyof typeof statusLabel>("checking");
  const [healthAttempt, setHealthAttempt] = useState(0);
  const [catalog, setCatalog] = useState<Catalog>({ phase: "loading" });
  const [catalogAttempt, setCatalogAttempt] = useState(0);
  const [selectedId, setSelectedId] = useState("");
  const [variant, setVariant] = useState<ScenarioVariant>("baseline");
  const [singleAttempt, setSingleAttempt] = useState(false);
  const [run, setRun] = useState<RunView>({ phase: "idle" });
  const activeRun = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void requestJson<{ status: string }>("/healthz", controller.signal)
      .then((health) => {
        if (!controller.signal.aborted) setStatus(health.status === "ok" ? "online" : "offline");
      })
      .catch(() => {
        if (!controller.signal.aborted) setStatus("offline");
      });
    return () => controller.abort();
  }, [healthAttempt]);

  useEffect(() => {
    const controller = new AbortController();
    void requestJson<Scenario[]>("/api/scenarios", controller.signal)
      .then((scenarios) => {
        if (controller.signal.aborted) return;
        setCatalog({ phase: "ready", scenarios });
        setSelectedId((current) =>
          scenarios.find((scenario) => scenario.id === current)?.id ?? scenarios[0]?.id ?? "",
        );
      })
      .catch(() => {
        if (!controller.signal.aborted) setCatalog({ phase: "error" });
      });
    return () => controller.abort();
  }, [catalogAttempt]);

  useEffect(() => () => activeRun.current?.abort(), []);

  const scenarios = catalog.phase === "ready" ? catalog.scenarios : [];
  const selected = scenarios.find((scenario) => scenario.id === selectedId);

  function selectScenario(id: string) {
    if (selectedId === id) return;
    activeRun.current?.abort();
    setSelectedId(id);
    setVariant("baseline");
    setSingleAttempt(false);
    setRun({ phase: "idle" });
  }

  async function runScenario(id: string) {
    activeRun.current?.abort();
    const controller = new AbortController();
    activeRun.current = controller;
    const { signal } = controller;
    setRun({ phase: "running" });
    const query = new URLSearchParams({ variant });
    if (singleAttempt) query.set("single_attempt", "true");
    try {
      const result = await requestJson<ScenarioRun>(
        `/api/scenarios/${encodeURIComponent(id)}/run?${query}`, signal, "POST",
      );
      if (!signal.aborted) setRun({ phase: "complete", result });
    } catch {
      if (!signal.aborted) setRun({ phase: "error" });
    }
  }

  return (
    <>
      <header className="masthead">
        <div className="masthead-inner">
          <div className="brand">
            <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
            <div>
              <h1>Breakwater</h1>
              <p>Payables reliability console</p>
            </div>
          </div>
          <div className="connection">
            <p className="status" data-state={status} role="status">{statusLabel[status]}</p>
            <button
              className="outline"
              disabled={status === "checking"}
              onClick={() => {
                setStatus("checking");
                setHealthAttempt((attempt) => attempt + 1);
              }}
            >
              Check again
            </button>
          </div>
        </div>
      </header>
      <nav className="work-nav" aria-label="Console views">
        <button type="button" aria-current={view === "scenarios" ? "page" : undefined}
          onClick={() => setView("scenarios")}>Scenarios</button>
        <button type="button" aria-current={view === "suites" ? "page" : undefined}
          onClick={() => {
            setSuiteOpened(true);
            setView("suites");
          }}>Suite results</button>
        <button type="button" aria-current={view === "policies" ? "page" : undefined}
          onClick={() => {
            setPoliciesOpened(true);
            setView("policies");
          }}>Policies</button>
        <a href="/judge.html">Judge demo</a>
      </nav>
      <main className="workspace" hidden={view !== "scenarios"}>
        <aside className="catalog" aria-labelledby="catalog-title">
          <h2 id="catalog-title">Scenarios</h2>
          {catalog.phase === "loading" && <p className="hint" role="status">Loading scenarios…</p>}
          {catalog.phase === "error" && (
            <>
              <p className="hint" role="alert">Could not load scenarios.</p>
              <button
                className="outline"
                onClick={() => {
                  setCatalog({ phase: "loading" });
                  setCatalogAttempt((attempt) => attempt + 1);
                }}
              >
                Retry catalog
              </button>
            </>
          )}
          {catalog.phase === "ready" && scenarios.length === 0 && (
            <p className="hint">No scenarios are available.</p>
          )}
          {scenarios.length > 0 && (
            <ul className="scenario-list">
              {scenarios.map((scenario) => (
                <li key={scenario.id}>
                  <button
                    type="button"
                    aria-pressed={scenario.id === selectedId}
                    onClick={() => selectScenario(scenario.id)}
                  >
                    <span className="scenario-id">{scenario.id}</span>
                    <span>{scenario.title}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </aside>
        {selected && (
          <div className="work-area">
            <section className="scenario" aria-labelledby="scenario-title">
              <div className="scenario-heading">
                <span className="scenario-id">{selected.id}</span>
                <h2 id="scenario-title">{selected.title}</h2>
              </div>
              <dl className="scenario-settings">
                <div><dt>Attempt limit</dt><dd>{singleAttempt ? 1 : selected.max_attempts}</dd></div>
                <div><dt>Simulated fault</dt><dd>{selected.fault_profile ? words(selected.fault_profile) : "None"}</dd></div>
              </dl>
              <div className="run-actions">
                <label className="variant-select">
                  Seed
                  <select
                    value={variant}
                    onChange={(event) => {
                      activeRun.current?.abort();
                      setVariant(event.currentTarget.value as ScenarioVariant);
                      setRun({ phase: "idle" });
                    }}
                  >
                    <option value="baseline">Baseline · {selected.seed}</option>
                    <option value="held-out-1">Held-out 1 · {selected.held_out_seeds[0]}</option>
                    <option value="held-out-2">Held-out 2 · {selected.held_out_seeds[1]}</option>
                  </select>
                </label>
                {selected.max_attempts > 1 && (
                  <label className="variant-select">
                    Retry mode
                    <select
                      value={singleAttempt ? "single" : "configured"}
                      onChange={(event) => {
                        activeRun.current?.abort();
                        setSingleAttempt(event.currentTarget.value === "single");
                        setRun({ phase: "idle" });
                      }}
                    >
                      <option value="configured">Configured retries</option>
                      <option value="single">Single attempt</option>
                    </select>
                  </label>
                )}
                <button
                  className="primary"
                  disabled={run.phase === "running"}
                  onClick={() => void runScenario(selected.id)}
                >
                  {run.phase === "running" ? "Running…" : "Run scenario"}
                </button>
                {run.phase === "running" && (
                  <p role="status">Running {selected.id} on a fresh sandbox.</p>
                )}
                {run.phase === "error" && (
                  <p role="alert">The run could not finish. Try again.</p>
                )}
              </div>
            </section>
            {run.phase === "complete" ? (
              <RunDetails key={run.result.trace_id} result={run.result} />
            ) : (
              <section className="panel" aria-labelledby="expected-title">
                <h2 id="expected-title">Expected decisions</h2>
                <ul className="expected-list">
                  {selected.steps.map((step) => (
                    <li key={step.invoice_id}>
                      <span className="mono">{step.invoice_id}</span>
                      <span>{decisionLabel[step.expected]}</span>
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </div>
        )}
      </main>
      {suiteOpened && <SuiteConsole scenarios={scenarios} hidden={view !== "suites"} />}
      {policiesOpened && <PolicyConsole hidden={view !== "policies"} />}
    </>
  );
}

createRoot(document.getElementById("root")!).render(<Console />);
