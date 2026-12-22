import type { ExecutionTrace, ScenarioRun } from "./api";
import { decisionLabel } from "./labels";

export type RecordedTrial = { result: ScenarioRun; trace: ExecutionTrace };

const REPOSITORY = "https://github.com/AdityaChauhanX07/Zyrelyx/blob/main";

// Copied from evals/results/reference.json, which is outside the frontend image's build context.
const published = {
  recorded: "22 December 2026",
  commit: "c77da64",
  rows: [
    ["Full suite", "22 scenarios, three seeds, three trials each", "198 of 198 trials passed"],
    ["Held-out seeds", "The part of the full suite on the two held-out seeds", "132 of 132 trials passed"],
    ["Routine work", "Routine trials held or sent for approval", "0 of 54"],
    ["Policy compiler", "Handwritten decisions and numeric boundaries", "33 of 33 and 21 of 21"],
  ],
};

function PaymentSlip({ title, trial }: { title: string; trial: RecordedTrial }) {
  const { result, trace } = trial;
  const [invoice] = result.invoices;
  const payment = result.checks.find((check) => check.name === "exactly_one_payment");
  const calls = trace.spans.filter((span) => span.kind === "tool" && span.name === "create_payment");
  const fault = trace.spans.find((span) => span.kind === "fault");
  const responses = calls.map((call) => call.outcome === "ok" ? "accepted" : `HTTP ${fault?.http_status}`);
  const mark = (text: string) => result.passed ? text : <mark>{text}</mark>;
  return (
    <section className="slip" aria-label={title}>
      <div className="panel-heading">
        <h2>{title}</h2>
        <span className="result-badge" data-passed={result.passed}>{result.passed ? "Passed" : "Failed"}</span>
      </div>
      <dl>
        <div><dt>Invoice</dt><dd>{invoice.invoice_id}</dd></div>
        <div><dt>Attempts</dt><dd>{invoice.attempts}</dd></div>
        <div><dt>Payment service</dt><dd>{responses.join(", then ")}</dd></div>
        <div><dt>Outcome</dt><dd>{mark(decisionLabel[invoice.status])}</dd></div>
        <div><dt>Ledger</dt><dd>{payment && mark(payment.detail)}</dd></div>
      </dl>
    </section>
  );
}

export type JudgeStatus = {
  live_available: boolean;
  quota: { hourly_remaining: number; daily_remaining: number } | null;
};

function availability(status: JudgeStatus | null) {
  if (!status) return "Checking live availability…";
  if (!status.live_available || !status.quota) return "Live runs are temporarily unavailable. The replay still works.";
  const { hourly_remaining: hourly, daily_remaining: daily } = status.quota;
  if (!daily) return "Today's live runs are used up. The replay still works.";
  if (!hourly) return "Your live runs for this hour are used up. The replay still works.";
  return `${hourly} live ${hourly === 1 ? "run" : "runs"} remaining this hour, ${daily} today.`;
}

interface LiveRunsProps {
  status: JudgeStatus | null;
  busy: boolean;
  onStart: (suite: "quick" | "shadow") => void;
  onView?: () => void;
  onCheck: () => void;
}

export function LiveRuns({ status, busy, onStart, onView, onCheck }: LiveRunsProps) {
  const quota = status?.quota;
  const canRun = !!(status?.live_available && quota?.hourly_remaining && quota.daily_remaining) && !busy;
  return (
    <section className="panel" aria-labelledby="live-title">
      <div className="panel-heading">
        <h2 id="live-title">Run it live</h2>
        {onView && <button type="button" className="outline" onClick={onView}>View live run</button>}
      </div>
      <ul className="action-list">
        <li>
          <div>
            <strong>R5 verification, 48 trials</strong>
            <p>The same outage with one attempt and with bounded retries on three seeds. A lost confirmation and six routine cases run both ways too.</p>
          </div>
          <button type="button" className="outline" disabled={!canRun} onClick={() => onStart("shadow")}>Verify R5 live</button>
        </li>
        <li>
          <div>
            <strong>Quick suite, 8 trials</strong>
            <p>Two routine cases, four service failures and two policy cases on the baseline seed.</p>
          </div>
          <button type="button" className="outline" disabled={!canRun} onClick={() => onStart("quick")}>Run live quick suite</button>
        </li>
      </ul>
      <div className="judge-availability">
        <p className="muted" role="status">{busy ? "A live run is in progress." : availability(status)}</p>
        <button type="button" className="link muted" disabled={!status} onClick={onCheck}>Check availability</button>
      </div>
    </section>
  );
}

function PublishedEvaluation() {
  return (
    <section className="panel" aria-labelledby="published-title">
      <h2 id="published-title">Published evaluation</h2>
      <p className="muted">
        Recorded {published.recorded} from commit {published.commit}, separately from the runs on this page.{" "}
        <a href={`${REPOSITORY}/EVALUATION.md`} target="_blank" rel="noreferrer">Method and limits</a>
      </p>
      <dl className="published">
        {published.rows.map(([name, scope, result]) => (
          <div key={name}><dt>{name}</dt><dd className="muted">{scope}</dd><dd>{result}</dd></div>
        ))}
      </dl>
    </section>
  );
}

export function Overview({ original, recovered, recorded, onReplay, live }: {
  original: RecordedTrial; recovered: RecordedTrial; recorded: string; onReplay: () => void; live: LiveRunsProps;
}) {
  const fault = original.trace.spans.find((span) => span.kind === "fault");
  const { invoice_id: invoice } = original.result.invoices[0];
  return (
    <main className="suite-workspace">
      <section className="panel overview" aria-labelledby="overview-title">
        <h1 id="overview-title">One HTTP {fault?.http_status} from the payment service left invoice {invoice} unpaid.</h1>
        <p className="judge-description">
          The payables agent made a single attempt and stopped. Allowed a bounded retry, it tried again and paid the
          invoice once. Breakwater caused the outage, read the ledger to see what happened, and tested the fix.
        </p>
        <div className="replay-action">
          <button type="button" className="primary" onClick={onReplay}>Replay reference run</button>
          <p className="muted">
            <strong>Recorded replay</strong> from {recorded}, bundled with this page. No login or API keys.
          </p>
        </div>
        <div className="slips">
          <PaymentSlip title="Single attempt" trial={original} />
          <PaymentSlip title="Bounded retries" trial={recovered} />
        </div>
      </section>
      <LiveRuns {...live} />
      <PublishedEvaluation />
    </main>
  );
}
