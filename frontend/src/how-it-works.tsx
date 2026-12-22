const REPOSITORY = "https://github.com/AdityaChauhanX07/Zyrelyx/blob/main";

const testing = [
  ["Scenario", "A seed, a workflow, an optional fault and an attempt limit"],
  ["Tool gateway", "Injects the fault, checks each call against the rules and limits repeated failures"],
  ["Sandbox ledger", "Invoices, budgets, payments and approvals, rebuilt for every trial"],
  ["Checks", "Plain code compares the ledger, approvals and trace with the expected outcome"],
  ["Finding", "A failed check, linked to the spans that explain it"],
  ["Shadow run", "The failing setup and the proposed control, on the same seeds, two held-out seeds and routine work"],
];

const policy = [
  ["Written policy", "Ten numbered clauses in Markdown"],
  ["Draft rules", "Compiled from the clauses, then linted"],
  ["Decision table", "Each rule against boundary values and handwritten decisions"],
  ["You approve", "Nothing changes until a person accepts the draft"],
  ["Tool gateway", "Uses the approved rules for the rest of your session"],
];

function Flow({ steps, label, person }: { steps: string[][]; label: string; person?: string }) {
  return (
    <ol className="flow" aria-label={label}>
      {steps.map(([name, text]) => (
        <li key={name} data-gateway={name === "Tool gateway"} data-person={name === person}>
          <strong>{name}</strong>
          <p>{text}</p>
        </li>
      ))}
    </ol>
  );
}

export function HowItWorks() {
  return (
    <main className="suite-workspace">
      <section className="panel" aria-labelledby="how-title">
        <h1 id="how-title">The gateway that injects the faults also enforces the rules</h1>
        <p className="judge-description">
          The same tool and policy code runs in the test scenarios and in your policy session, so what was tested is what runs.
        </p>
      </section>
      <section className="panel" aria-labelledby="flow-testing">
        <h2 id="flow-testing">Finding a failure and testing the fix</h2>
        <Flow steps={testing} label="Test steps" />
        <p className="muted flow-note">
          The result is a readiness report with the acceptance checks, the seeds and a link to every trace. On each pull
          request, CI runs the quick suite against a reviewed baseline.
        </p>
      </section>
      <section className="panel" aria-labelledby="flow-policy">
        <h2 id="flow-policy">Changing a payment rule</h2>
        <Flow steps={policy} label="Policy steps" person="You approve" />
      </section>
      <section className="panel" aria-labelledby="scope-title">
        <h2 id="scope-title">What this shows, and what it doesn’t</h2>
        <p className="judge-description">
          The company, invoices and payments are fictional. The judge demo uses a deterministic runner and makes no model
          calls. The results describe these scenarios and seeds. Trusting an agent in production would need
          representative data, real integrations and independent tests.
        </p>
        <p className="report-links flow-note">
          <a href={`${REPOSITORY}/ARCHITECTURE.md`} target="_blank" rel="noreferrer">Architecture</a>
          <a href={`${REPOSITORY}/THREAT_MODEL.md`} target="_blank" rel="noreferrer">Threat model</a>
          <a href={`${REPOSITORY}/docs/scenarios.md`} target="_blank" rel="noreferrer">Scenario catalog</a>
        </p>
      </section>
    </main>
  );
}
