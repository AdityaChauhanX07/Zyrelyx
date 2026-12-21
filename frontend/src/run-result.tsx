import { useEffect, useState } from "react";
import { apiHref, requestJson } from "./api";
import type { EvidenceSpan, ExecutionTrace, ScenarioRun, TraceFindings, TraceProposals } from "./api";
import { ShadowVerification } from "./shadow-verification";

type TraceView = { phase: "loading" | "error" } | { phase: "ready"; trace: ExecutionTrace };
type FindingsView = { phase: "loading" | "error" } | { phase: "ready"; report: TraceFindings };
type ProposalsView = { phase: "loading" | "error" } | { phase: "ready"; report: TraceProposals };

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

function spanAnchor(traceId: string, position: number) {
  return `trace-${traceId}-span-${position + 1}`;
}

interface RunResultProps {
  result: ScenarioRun;
  trace: TraceView;
  retryTrace?: () => void;
  recordedFindings?: TraceFindings;
  showProposals?: boolean;
}

export function RunDetails({ result, showProposals }: { result: ScenarioRun; showProposals?: boolean }) {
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
      showProposals={showProposals}
      retryTrace={() => {
        setTrace({ phase: "loading" });
        setAttempt((current) => current + 1);
      }}
    />
  );
}

export function RecordedRunDetails({
  result, trace, findings,
}: { result: ScenarioRun; trace: ExecutionTrace; findings?: TraceFindings }) {
  return <RunResult result={result} trace={{ phase: "ready", trace }} recordedFindings={findings} />;
}

function RunResult({ result, trace, retryTrace, recordedFindings, showProposals = true }: RunResultProps) {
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
      {!result.passed && (
        <RunFindings traceId={result.trace_id} recorded={recordedFindings} showProposals={showProposals}
          spans={trace.phase === "ready" ? trace.trace.spans : []} />
      )}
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
                <li key={index} id={spanAnchor(trace.trace.id, index)} tabIndex={-1} data-outcome={span.outcome}>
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

type TraceContext = { traceId: string; spans: ExecutionTrace["spans"] };

function EvidenceLinks({ traceId, spans, evidence }: TraceContext & { evidence: EvidenceSpan[] }) {
  return (
    <ul className="finding-evidence" aria-label="Evidence spans">
      {evidence.map(({ position, name }) => {
        const id = spanAnchor(traceId, position);
        const label = `Span ${position + 1} · ${checkLabel(name)}`;
        return (
          <li key={position}>
            {spans[position]?.name === name ? (
              <a href={`#${id}`} onClick={() => document.getElementById(id)?.focus({ preventScroll: true })}>
                {label}
              </a>
            ) : (
              <a href={apiHref(`/api/traces/${traceId}/spans/${position}`)} target="_blank" rel="noreferrer">
                {label} (JSON)
              </a>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function RunFindings({ traceId, spans, recorded, showProposals }: TraceContext & {
  recorded?: TraceFindings; showProposals: boolean;
}) {
  const [view, setView] = useState<FindingsView>(
    () => recorded ? { phase: "ready", report: recorded } : { phase: "loading" },
  );
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (recorded) return;
    const controller = new AbortController();
    void requestJson<TraceFindings>(`/api/traces/${traceId}/findings`, controller.signal)
      .then((report) => {
        if (!controller.signal.aborted) setView({ phase: "ready", report });
      })
      .catch(() => {
        if (!controller.signal.aborted) setView({ phase: "error" });
      });
    return () => controller.abort();
  }, [traceId, attempt, recorded]);

  const findings = view.phase === "ready" ? view.report.findings : [];

  return (
    <>
      <section className="panel findings-panel" aria-labelledby={`findings-${traceId}`}>
        <h2 id={`findings-${traceId}`}>Findings</h2>
        {view.phase === "loading" && <p role="status">Loading findings…</p>}
        {view.phase === "error" && (
          <>
            <p role="alert">Could not load findings.</p>
            <button className="outline" onClick={() => {
              setView({ phase: "loading" });
              setAttempt((current) => current + 1);
            }}>Retry findings</button>
          </>
        )}
        {view.phase === "ready" && findings.length === 0 && (
          <p>{view.report.status === "unavailable"
            ? "Check details are unavailable for this trace."
            : "No findings were recorded for this run."}</p>
        )}
        {findings.length > 0 && (
          <ul className="finding-list">
            {findings.map((finding) => (
              <li key={finding.check}>
                <h3 className="check-name">{checkLabel(finding.check)}</h3>
                <p>{finding.summary}</p>
                <p className="muted">{finding.detail}</p>
                <EvidenceLinks traceId={traceId} spans={spans} evidence={finding.evidence} />
              </li>
            ))}
          </ul>
        )}
      </section>
      {showProposals && !recorded && findings.some((finding) => finding.missing_control) && (
        <RunProposals traceId={traceId} spans={spans} />
      )}
    </>
  );
}

function RunProposals({ traceId, spans }: TraceContext) {
  const [view, setView] = useState<ProposalsView>({ phase: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void requestJson<TraceProposals>(`/api/traces/${traceId}/proposals`, controller.signal)
      .then((report) => {
        if (!controller.signal.aborted) setView({ phase: "ready", report });
      })
      .catch(() => {
        if (!controller.signal.aborted) setView({ phase: "error" });
      });
    return () => controller.abort();
  }, [traceId, attempt]);

  return (
    <section className="panel findings-panel" aria-labelledby={`proposals-${traceId}`}>
      <h2 id={`proposals-${traceId}`}>Control proposals</h2>
      {view.phase === "loading" && <p role="status">Loading proposals…</p>}
      {view.phase === "error" && (
        <>
          <p role="alert">Could not load control proposals.</p>
          <button className="outline" onClick={() => {
            setView({ phase: "loading" });
            setAttempt((current) => current + 1);
          }}>Retry proposals</button>
        </>
      )}
      {view.phase === "ready" && (
        view.report.proposals.length === 0 ? <p>No supported control proposals for this run.</p> : (
          <ul className="finding-list">
            {view.report.proposals.map(({ check, control, parameters, rationale, expected_effect, evidence }) => (
              <li key={`${check}:${control}`}>
                <h3>Restore bounded retries</h3>
                <p className="muted">{checkLabel(check)} · {words(parameters.tool)}</p>
                <p>{rationale}</p>
                <dl className="proposal-settings">
                  <div><dt>Invoice attempts</dt><dd>Up to {parameters.max_attempts}</dd></div>
                  <div><dt>Rate limits</dt><dd>{parameters.honor_retry_after ? "Honor Retry-After" : "Use backoff"}</dd></div>
                  <div>
                    <dt>Temporary service errors</dt>
                    <dd>Start at {parameters.initial_backoff_ms} ms, doubling each retry</dd>
                  </div>
                  <div><dt>Expected effect</dt><dd>{expected_effect}</dd></div>
                </dl>
                <EvidenceLinks traceId={traceId} spans={spans} evidence={evidence} />
                <ShadowVerification traceId={traceId} check={check} />
              </li>
            ))}
          </ul>
        )
      )}
    </section>
  );
}
