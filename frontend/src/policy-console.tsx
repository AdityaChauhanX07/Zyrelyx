import { useEffect, useRef, useState } from "react";
import { ApiError, requestJson } from "./api";
import { words } from "./run-result";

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

function label(id: string) {
  const text = words(id);
  return text.charAt(0).toUpperCase() + text.slice(1);
}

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
    <section className="panel policy-table" aria-labelledby="policy-table-title">
      <div className="panel-heading">
        <h2 id="policy-table-title">Decision table</h2>
        <div className="variant-select">
          <label htmlFor="policy-clause">Clause</label>
          <select id="policy-clause" value={clauseId} onChange={(event) => setClauseId(event.currentTarget.value)}>
            {draft.clauses.map(({ id }) => (
              <option key={id} value={id}>{id} · {clauseNames[id] ?? "Policy clause"}</option>
            ))}
          </select>
        </div>
      </div>
      <p className="policy-clause">{clause.text}</p>
      <p className="muted">Rules {clause.rule_ids.map((id) => <code key={id}>{id}</code>)}</p>
      <div className="suite-grid-scroll" tabIndex={0} role="region" aria-label="Clause checks">
        <table className="suite-grid" data-multiple="true">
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
                  {label(check.id)}
                  <span className="policy-case-kind">{check.kind === "boundary" ? "Boundary" : "Golden case"}</span>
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
                <td>{effectLabel[check.actual]}</td>
                <td><span className="result-badge" data-passed={check.passed}>{check.passed ? "Pass" : "Fail"}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <details>
        <summary>Draft YAML</summary>
        <pre tabIndex={0}>{draft.rules_yaml}</pre>
      </details>
    </section>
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
  const passed = review?.draft.checks.filter((check) => check.passed).length;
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
      if (!signal.aborted) setCompiled({ source, review: next });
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
    <main className="suite-workspace policy-workspace" hidden={hidden}>
      <section className="panel" aria-labelledby="policy-title">
        <div className="panel-heading">
          <div>
            <h2 id="policy-title">Kestrel finance policy</h2>
            <p className="muted">Compile the policy to check its rules and review the draft before verification.</p>
          </div>
          {reference && (
            <button className="primary" disabled={!!busy || !source.trim()} onClick={() => void compile()}>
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
                <h2 id="policy-review-title">Draft review</h2>
                <div className="policy-actions" role="status">
                  <span className="result-badge" data-passed={!blocked && review.decision !== "rejected"}>{status}</span>
                  <p className="suite-message">{passed} of {review.draft.checks.length} checks passed</p>
                </div>
              </div>
              {!review.decision && (
                <div className="policy-actions">
                  <button className="outline" disabled={!canDecide} onClick={() => void decide("rejected")}>Reject draft</button>
                  <button className="primary" disabled={!canDecide || blocked}
                    onClick={() => void decide("approved")}>Approve draft</button>
                </div>
              )}
            </div>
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
                <button className="outline" disabled={!canDecide} onClick={() => void runSample()}>Try a sample payment</button>
              </div>
            )}
            {sample?.reviewId === review.id && (
              <p className="suite-message policy-note" role="status">
                {sample.outcome.invoice_id} · {label(sample.outcome.status.replaceAll("_", " "))}
                {sample.outcome.clauses.length > 0 && ` · Clauses ${sample.outcome.clauses.join(", ")}`}
              </p>
            )}
          </section>
          <DecisionTable key={review.id} draft={review.draft} />
        </>
      )}
    </main>
  );
}
