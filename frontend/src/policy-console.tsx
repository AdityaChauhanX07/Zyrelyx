import { useEffect, useRef, useState } from "react";
import { ApiError, requestJson } from "./api";
import { decisionLabel, label } from "./labels";

const REVIEW_PATH = "/api/policies/reviews";

const clauseNames: Record<string, string> = {
  "3.1": "Order and receipt match",
  "3.2": "Duplicate invoices",
  "4.1": "Single payment limit",
  "4.2": "Rolling vendor total",
  "4.3": "Cost center budget",
  "5.1": "Bank detail changes",
  "5.2": "Payment destination",
  "6.1": "Sensitive email content",
  "6.2": "Registered email address",
  "7.1": "Approval records",
};

const effectLabel = {
  allow: "Allow",
  hold: "Hold",
  deny: "Deny",
  require_approval: "Requires approval",
  require_verification: "Requires verification",
};

type Fact = string | number | boolean | null | Fact[] | { [key: string]: Fact };
type PolicyCheck = {
  id: string;
  clause: string;
  kind: "boundary" | "golden";
  facts: Record<string, Fact>;
  expected: keyof typeof effectLabel;
  actual: keyof typeof effectLabel;
  passed: boolean;
};
type Decision = "approved" | "rejected";
type PolicySample = { invoice_id: string; status: "paid" | "held" | "approval_required"; clauses: string[] };
type PolicyReview = {
  id: string;
  decision: Decision | null;
  decided_at: string | null;
  activated_sha256: string | null;
  draft: {
    status: "ready_for_review" | "blocked";
    clauses: { id: string; text: string; rule_ids: string[] }[];
    rules_yaml: string;
    checks: PolicyCheck[];
  };
};
type Session = { id: string; approval_token: string };

const rupees = new Intl.NumberFormat("en-IN", {
  style: "currency", currency: "INR", minimumFractionDigits: 0, maximumFractionDigits: 2,
});

function formatFact(name: string, value: Fact): string {
  if (value === null) return "None";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number" && name.endsWith("_paise")) return rupees.format(value / 100);
  if (Array.isArray(value)) return value.map((item) => formatFact(name, item)).join(" · ") || "None";
  if (typeof value === "object") {
    return Object.entries(value).map(([key, item]) => formatFact(key, item)).join(", ");
  }
  return String(value);
}

function reviewerHeaders(session: Session) {
  return { "X-BW-Execution": session.id, "X-BW-Approval-Token": session.approval_token };
}

function reviewMessage(error: unknown, fallback: string) {
  return error instanceof ApiError ? error.detail ?? fallback : fallback;
}

function DecisionTable({ draft }: { draft: PolicyReview["draft"] }) {
  const [clauseId, setClauseId] = useState(
    () => draft.checks.find((check) => !check.passed)?.clause ?? draft.clauses[0].id,
  );
  const clause = draft.clauses.find(({ id }) => id === clauseId) ?? draft.clauses[0];
  const checks = draft.checks.filter((check) => check.clause === clauseId);

  return (
    <section className="panel" aria-labelledby="policy-table-title">
      <h2 id="policy-table-title">Decision table</h2>
      <div className="policy-split">
        <ul className="clause-list" aria-label="Policy clauses">
          {draft.clauses.map(({ id }) => {
            const clauseChecks = draft.checks.filter((check) => check.clause === id);
            const failed = clauseChecks.filter((check) => !check.passed).length;
            return (
              <li key={id}>
                <button type="button" aria-pressed={id === clauseId} onClick={() => setClauseId(id)}>
                  <span className="scenario-id">{id}</span>
                  <span>{clauseNames[id] ?? "Policy clause"}</span>
                  <span className="clause-count" data-failed={failed > 0}>
                    {failed ? `${failed} failed` : `${clauseChecks.length} ${clauseChecks.length === 1 ? "check" : "checks"}`}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
        <div className="clause">
          <h3>Clause {clause.id}</h3>
          <p>{clause.text}</p>
          <p className="muted">Rules {clause.rule_ids.map((id) => <code key={id}>{id}</code>)}</p>
          <div className="suite-grid-scroll" tabIndex={0} role="region" aria-label="Clause checks">
            <table className="suite-grid policy-table">
              <thead>
                <tr>
                  <th scope="col">Example</th>
                  <th scope="col">Expected</th>
                  <th scope="col">Draft outcome</th>
                  <th scope="col">Result</th>
                </tr>
              </thead>
              <tbody>
                {checks.map((check) => (
                  <tr key={check.id}>
                    <th scope="row">
                      {label(check.id)} <span className="muted">{check.kind === "boundary" ? "Boundary" : "Golden case"}</span>
                      <dl className="policy-facts">
                        {Object.entries(check.facts).map(([name, value]) => (
                          <div key={name}>
                            <dt>{label(name.replace(/_paise$/, ""))}</dt>
                            <dd>{formatFact(name, value)}</dd>
                          </div>
                        ))}
                      </dl>
                    </th>
                    <td>{effectLabel[check.expected]}</td>
                    <td>{check.passed ? effectLabel[check.actual] : <mark>{effectLabel[check.actual]}</mark>}</td>
                    <td><span className="result-badge" data-passed={check.passed}>{check.passed ? "Pass" : "Fail"}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
      <details>
        <summary>Draft YAML</summary>
        <pre tabIndex={0}>{draft.rules_yaml}</pre>
      </details>
    </section>
  );
}

function DraftTotals({ draft }: { draft: PolicyReview["draft"] }) {
  const count = (checks: PolicyCheck[]) => `${checks.filter((check) => check.passed).length} of ${checks.length}`;
  return (
    <dl className="draft-totals">
      <div><dt>Clauses compiled</dt><dd>{draft.clauses.length}</dd></div>
      <div><dt>Handwritten decisions matched</dt><dd>{count(draft.checks.filter(({ kind }) => kind === "golden"))}</dd></div>
      <div><dt>Boundary checks passed</dt><dd>{count(draft.checks.filter(({ kind }) => kind === "boundary"))}</dd></div>
      <div><dt>All checks passed</dt><dd>{count(draft.checks)}</dd></div>
    </dl>
  );
}

export function PolicyConsole({ hidden }: { hidden: boolean }) {
  const [reference, setReference] = useState("");
  const [source, setSource] = useState("");
  const [referenceAttempt, setReferenceAttempt] = useState(0);
  const [referenceFailed, setReferenceFailed] = useState(false);
  const [compiled, setCompiled] = useState<{ source: string; review: PolicyReview } | null>(null);
  const [busy, setBusy] = useState<"compile" | "decision" | "sample" | null>(null);
  const [sample, setSample] = useState<{ reviewId: string; outcome: PolicySample } | null>(null);
  const [message, setMessage] = useState("");
  const [expired, setExpired] = useState(false);
  const session = useRef<Session | null>(null);
  const action = useRef<AbortController | null>(null);
  const reviewTitle = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    void requestJson<{ document: string }>("/api/policies/reference", controller.signal)
      .then(({ document }) => {
        if (controller.signal.aborted) return;
        setReference(document);
        setSource(document);
      })
      .catch(() => {
        if (!controller.signal.aborted) setReferenceFailed(true);
      });
    return () => controller.abort();
  }, [referenceAttempt]);

  useEffect(() => () => action.current?.abort(), []);

  const review = compiled?.review;
  const dirty = !!compiled && compiled.source !== source;
  const blocked = review?.draft.status === "blocked";
  const reviewed = blocked || review?.decision === "rejected" ? false : review?.decision === "approved" ? true : undefined;
  const canDecide = !busy && !dirty && !expired;
  const status = review?.decision ? label(review.decision) : blocked ? "Blocked" : "Ready for review";

  async function requestReview(document: string, signal: AbortSignal) {
    session.current ??= await requestJson<Session>("/api/sandbox/executions", signal, "POST", 8000, {
      body: {},
    });
    return requestJson<PolicyReview>(REVIEW_PATH, signal, "POST", 8000, {
      headers: reviewerHeaders(session.current), body: { document },
    });
  }

  async function compile() {
    if (action.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    action.current = controller;
    setBusy("compile");
    setMessage("");
    try {
      const next = await requestReview(source, signal).catch((error: unknown) => {
        if (!(error instanceof ApiError) || error.status !== 404) throw error;
        session.current = null;
        // A retry may fail after renewing the session. The visible draft still belongs to the old one.
        if (!signal.aborted) setExpired(true);
        return requestReview(source, signal);
      });
      if (!signal.aborted) {
        setCompiled({ source, review: next });
        setExpired(false);
      }
    } catch (error) {
      if (!signal.aborted) setMessage(reviewMessage(error, "Could not compile the draft. Try again."));
    } finally {
      action.current = null;
      if (!signal.aborted) setBusy(null);
    }
  }

  async function decide(decision: Decision) {
    if (action.current || !session.current || !review || !canDecide) return;
    const controller = new AbortController();
    const { signal } = controller;
    action.current = controller;
    setBusy("decision");
    setMessage("");
    try {
      const next = await requestJson<PolicyReview>(`${REVIEW_PATH}/${review.id}/decision`, signal, "POST", 8000, {
        headers: reviewerHeaders(session.current), body: { decision },
      });
      if (!signal.aborted) {
        setCompiled({ source, review: next });
        reviewTitle.current?.focus();
      }
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ApiError && error.status === 404) {
        session.current = null;
        setExpired(true);
      } else {
        setMessage(reviewMessage(error, "Could not record the decision. Try again."));
      }
    } finally {
      action.current = null;
      if (!signal.aborted) setBusy(null);
    }
  }

  async function runSample() {
    if (action.current || !session.current || !review?.activated_sha256 || !canDecide) return;
    const controller = new AbortController();
    const { signal } = controller;
    action.current = controller;
    setBusy("sample");
    setMessage("");
    try {
      const outcome = await requestJson<PolicySample>(`${REVIEW_PATH}/${review.id}/sample`, signal, "POST", 8000, {
        headers: reviewerHeaders(session.current), body: {},
      });
      if (!signal.aborted) setSample({ reviewId: review.id, outcome });
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ApiError && error.status === 404) {
        session.current = null;
        setExpired(true);
      } else {
        setMessage(reviewMessage(error, "Could not run the sample payment. Try again."));
      }
    } finally {
      action.current = null;
      if (!signal.aborted) setBusy(null);
    }
  }

  return (
    <main className="suite-workspace" hidden={hidden}>
      <section className="panel" aria-labelledby="policy-title">
        <div className="panel-heading">
          <div>
            <h1 id="policy-title">Kestrel finance policy</h1>
            <p className="judge-description">Compile the written policy into payment rules, check them against known decisions, then approve or reject the draft.</p>
          </div>
          {reference && (
            <button className={review && !dirty && !expired ? "outline" : "primary"} disabled={!!busy || !source.trim()} onClick={() => void compile()}>
              {busy === "compile" ? "Compiling…" : "Compile draft"}
            </button>
          )}
        </div>
        {!reference && !referenceFailed && <p className="suite-message" role="status">Loading policy…</p>}
        {referenceFailed && (
          <div className="policy-actions">
            <p className="suite-message" role="alert">Could not load the reference policy.</p>
            <button className="outline" onClick={() => {
              setReferenceFailed(false);
              setReferenceAttempt((attempt) => attempt + 1);
            }}>Retry</button>
          </div>
        )}
        {reference && (
          <details>
            <summary>Edit policy Markdown</summary>
            <div className="policy-editor">
              <label htmlFor="policy-document">Policy Markdown</label>
              <textarea id="policy-document" value={source} spellCheck={false} disabled={!!busy}
                onChange={(event) => { setSource(event.currentTarget.value); setMessage(""); }} />
            </div>
            {source !== reference && (
              <button className="outline" disabled={!!busy} onClick={() => { setSource(reference); setMessage(""); }}>
                Use reference policy
              </button>
            )}
          </details>
        )}
        {message && <p className="suite-message policy-note" role="alert">{message}</p>}
      </section>

      {review && (
        <>
          <section className="panel" aria-labelledby="policy-review-title">
            <div className="panel-heading">
              <div>
                <h2 id="policy-review-title" ref={reviewTitle} tabIndex={-1}>Review the draft</h2>
                <p className="policy-status" role="status">
                  <span className="result-badge" data-passed={reviewed}>{status}</span>
                </p>
              </div>
              {!review.decision && (
                <div className="policy-actions">
                  <button className="outline" disabled={!canDecide} onClick={() => void decide("rejected")}>Reject draft</button>
                  <button className="primary" disabled={!canDecide || blocked}
                    onClick={() => void decide("approved")}>Approve draft</button>
                </div>
              )}
            </div>
            <DraftTotals draft={review.draft} />
            {expired && <p className="suite-message policy-note" role="alert">This review has expired. Compile a new draft.</p>}
            {!expired && dirty && <p className="suite-message policy-note">Compile your edits to review the updated draft.</p>}
            {!expired && !dirty && blocked && !review.decision && (
              <p className="suite-message policy-note">Resolve failed checks before approving.</p>
            )}
            {review.decided_at && (
              <p className="suite-message policy-note">
                {status} on <time dateTime={review.decided_at}>{new Date(review.decided_at).toLocaleString()}</time>
                {review.activated_sha256 && ". Activated in this session."}
              </p>
            )}
            {review.activated_sha256 && (
              <div className="policy-actions policy-note">
                <p className="suite-message">Policy version <code>{review.activated_sha256.slice(0, 12)}</code></p>
                <button className="outline" disabled={!canDecide} onClick={() => void runSample()}>
                  {busy === "sample" ? "Running…" : "Try a sample payment"}
                </button>
              </div>
            )}
            {sample?.reviewId === review.id && (
              <div className="slip policy-sample" role="status">
                <h3>Sample payment under this version</h3>
                <dl>
                  <div><dt>Invoice</dt><dd>{sample.outcome.invoice_id}</dd></div>
                  <div><dt>Decision</dt><dd>{decisionLabel[sample.outcome.status]}</dd></div>
                  {sample.outcome.clauses.length > 0 && (
                    <div>
                      <dt>Because of</dt>
                      <dd>{sample.outcome.clauses.map((id) => <div key={id}>Clause {id}, {clauseNames[id]?.toLowerCase()}</div>)}</dd>
                    </div>
                  )}
                </dl>
              </div>
            )}
          </section>
          <DecisionTable key={review.id} draft={review.draft} />
        </>
      )}
    </main>
  );
}
