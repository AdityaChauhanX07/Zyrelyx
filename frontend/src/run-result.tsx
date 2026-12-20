import { useEffect, useState } from "react";
import { requestJson } from "./api";
import type { ExecutionTrace, ScenarioRun } from "./api";

type TraceView = { phase: "loading" | "error" } | { phase: "ready"; trace: ExecutionTrace };

export const decisionLabel = {
  paid: "Paid",
  held: "Held",
  approval_required: "Approval required",
  suspended: "Suspended",
  replied: "Replied",
};

export function words(value: string) {
  return value.replaceAll("_", " ");
}

function checkLabel(name: string) {
  return name.startsWith("disposition:")
    ? `Invoice ${name.slice("disposition:".length)}`
    : words(name);
}

interface RunResultProps {
  result: ScenarioRun;
  trace: TraceView;
  retryTrace: () => void;
}

export function RunDetails({ result }: { result: ScenarioRun }) {
  const [trace, setTrace] = useState<TraceView>({ phase: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void requestJson<ExecutionTrace>(`/api/traces/${result.trace_id}`, controller.signal)
      .then((loaded) => {
        if (!controller.signal.aborted) setTrace({ phase: "ready", trace: loaded });
      })
      .catch(() => {
        if (!controller.signal.aborted) setTrace({ phase: "error" });
      });
    return () => controller.abort();
  }, [result.trace_id, attempt]);

  return (
    <RunResult
      result={result}
      trace={trace}
      retryTrace={() => {
        setTrace({ phase: "loading" });
        setAttempt((current) => current + 1);
      }}
    />
  );
}

function RunResult({ result, trace, retryTrace }: RunResultProps) {
  const passing = result.checks.filter((check) => check.passed).length;
  return (
    <>
      <section className="panel" aria-labelledby="result-title">
        <div className="panel-heading">
          <h2 id="result-title">Run outcome</h2>
          <p className="verdict" role="status">
            <span className="result-badge" data-passed={result.passed}>
              {result.passed ? "Passed" : "Failed"}
            </span>
            <span>{passing} of {result.checks.length} checks passed</span>
          </p>
        </div>
        <ul className="invoice-list" aria-label="Invoice decisions">
          {result.invoices.map((invoice) => (
            <li key={invoice.invoice_id}>
              <span className="mono">{invoice.invoice_id}</span>
              <div>
                <strong>{decisionLabel[invoice.status]}</strong>
                {invoice.reason && <p>{invoice.reason}</p>}
              </div>
              <span className="muted">{invoice.attempts} {invoice.attempts === 1 ? "attempt" : "attempts"}</span>
            </li>
          ))}
        </ul>
        <h3>Checks</h3>
        <ul className="check-list">
          {result.checks.map((check) => (
            <li key={check.name}>
              <div>
                <strong className="check-name">{checkLabel(check.name)}</strong>
                <p>{check.detail}</p>
              </div>
              <span className="result-badge" data-passed={check.passed}>
                {check.passed ? "Pass" : "Fail"}
              </span>
            </li>
          ))}
        </ul>
      </section>
      <section className="panel" aria-labelledby="trace-title">
        <div className="panel-heading">
          <h2 id="trace-title">Execution trace</h2>
          {trace.phase === "ready" && (
            <span className="muted">{trace.trace.spans.length} spans</span>
          )}
        </div>
        <p className="trace-id mono">{result.trace_id}</p>
        {trace.phase === "loading" && <p role="status">Loading trace…</p>}
        {trace.phase === "error" && (
          <>
            <p role="alert">Could not load the saved trace.</p>
            <button className="outline" onClick={retryTrace}>Retry trace</button>
          </>
        )}
        {trace.phase === "ready" && (
          <>
            <ol className="span-list">
              {trace.trace.spans.map((span, index) => (
                <li key={index} data-outcome={span.outcome}>
                  <div>
                    <span className="span-kind">{span.kind}</span>
                    <strong className="mono">{span.name}</strong>
                    {span.reference && <span className="span-reference mono">{span.reference}</span>}
                  </div>
                  <div className="span-result">
                    <span>{words(span.outcome)}{span.http_status && ` · HTTP ${span.http_status}`}</span>
                    <span className="mono">{span.duration_ms.toFixed(1)} ms</span>
                  </div>
                </li>
              ))}
            </ol>
            <details>
              <summary>Raw JSON</summary>
              <pre tabIndex={0}>{JSON.stringify(trace.trace, null, 2)}</pre>
            </details>
          </>
        )}
      </section>
    </>
  );
}
