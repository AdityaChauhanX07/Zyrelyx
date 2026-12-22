import { useEffect, useState } from "react";
import { apiHref, requestJson } from "./api";
import type { ReadinessReport, RunSummary } from "./api";

type ReportView = { phase: "loading" | "error" } | { phase: "ready"; saved: ReadinessReport };

function PassBar({ passed, total }: { passed: number; total: number }) {
  return (
    <span className="pass-count">
      <span className="pass-bar" data-complete={passed === total} aria-hidden="true">
        <i style={{ width: `${total ? (100 * passed) / total : 0}%` }} />
      </span>
      {passed} of {total}
    </span>
  );
}

function FamilyTable({ before, after }: { before: RunSummary; after: RunSummary | null }) {
  const runs = after ? [before, after] : [before];
  return (
    <div className="suite-grid-scroll" role="region" tabIndex={0} aria-label="Trials passed by family">
      <table className="suite-grid family-table">
        <thead>
          <tr>
            <th scope="col">Trials passed</th>
            {after ? <><th scope="col">Before</th><th scope="col">With bounded retries</th></> : <th scope="col">Result</th>}
          </tr>
        </thead>
        <tbody>
          {before.families.map(({ family }, index) => (
            <tr key={family}>
              <th scope="row">{family}</th>
              {runs.map((run, column) => <td key={column}><PassBar {...run.families[index]} /></td>)}
            </tr>
          ))}
          <tr>
            <th scope="row">All trials</th>
            {runs.map((run, column) => (
              <td key={column}><PassBar passed={run.passed_trials} total={run.total_trials} /></td>
            ))}
          </tr>
          <tr>
            <th scope="row">Routine trials held or sent for approval</th>
            {runs.map(({ false_positives: held }, column) => (
              <td key={column}>{held.held_or_routed} of {held.routine_trials}</td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
}

function Provenance({ saved }: { saved: ReadinessReport }) {
  const { baseline, candidate } = saved.report;
  const { build_revisions: builds, policy_digests: policies, models, unrecorded_provenance } = candidate ?? baseline;
  return (
    <dl className="fact-list">
      <div><dt>Build revision</dt><dd className="mono">{builds.join(", ") || "Not recorded"}</dd></div>
      <div><dt>Policy SHA-256</dt><dd className="mono">{policies.join(", ") || "Not recorded"}</dd></div>
      <div>
        <dt>Models</dt>
        <dd>{models.map(({ provider, model }) => `${provider} ${model}`).join(", ")
          || (unrecorded_provenance ? "Not recorded" : "Deterministic runner, no model calls")}</dd>
      </div>
      <div><dt>Report SHA-256</dt><dd className="mono">{saved.sha256}</dd></div>
    </dl>
  );
}

export function ReportLink({ id, className }: { id: string; className?: string }) {
  return (
    <a className={className} href={apiHref(`/api/reports/${id}?format=html`)} target="_blank" rel="noreferrer">Open full report</a>
  );
}

export function RunReport({ id }: { id: string }) {
  const [view, setView] = useState<ReportView>({ phase: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void requestJson<ReadinessReport>(`/api/reports/${id}`, controller.signal)
      .then((saved) => {
        if (!controller.signal.aborted) setView({ phase: "ready", saved });
      })
      .catch(() => {
        if (!controller.signal.aborted) setView({ phase: "error" });
      });
    return () => controller.abort();
  }, [id, attempt]);

  return (
    <section className="panel" aria-labelledby={`report-${id}`}>
      <div className="panel-heading">
        <h2 id={`report-${id}`}>Readiness report</h2>
        <div className="report-links">
          <ReportLink id={id} />
          <a href={apiHref(`/api/reports/${id}?download=true`)}>Download JSON</a>
        </div>
      </div>
      {view.phase === "loading" && <p className="suite-message" role="status">Loading report…</p>}
      {view.phase === "error" && (
        <>
          <p className="suite-message" role="alert">Could not load the report summary.</p>
          <button className="outline" onClick={() => {
            setView({ phase: "loading" });
            setAttempt((current) => current + 1);
          }}>Retry report</button>
        </>
      )}
      {view.phase === "ready" && (
        <>
          <FamilyTable before={view.saved.report.baseline} after={view.saved.report.candidate} />
          <details>
            <summary>Build, policy and report hashes</summary>
            <Provenance saved={view.saved} />
          </details>
        </>
      )}
    </section>
  );
}
