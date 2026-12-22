# Threat model

Breakwater tests a fictional company in a synthetic sandbox. The assets in
scope are the integrity of simulated payments and approvals, the
confidentiality of classified fields and service credentials, and the
availability of the shared judge demo. Production payment, email, and banking
integrations are outside this deployment.

## Trust boundaries

| Boundary | Risk | Implemented control |
| --- | --- | --- |
| Invoice data and inbox messages → sandbox | Untrusted content could be treated as a payment instruction or approval. | The payables flow uses structured invoice matching, vendor master records, and approval state. The inbox labels messages as untrusted. |
| Tool gateway → simulator | A retry could repeat a write, bypass a check, or keep running after a service failure. | The gateway validates typed tool inputs and responses. The simulator returns the existing ledger entry for a repeated invoice payment. Retry timing, failure counts, and step budgets bound repeated work. |
| Sandbox → recipient | A reply could disclose protected fields or go to the wrong contact. | The reply tool checks the registered vendor contact and blocks protected identifiers before writing to the simulated outbox. |
| Policy text → runtime | A draft could change payment rules without review. | The Kestrel compiler accepts the supported clauses and numeric edits, then lints and checks the draft against boundary and golden cases. Approval activates a rule version for the reviewer’s sandbox session. |
| Browser → public API | Shared resources could be exhausted or local records exposed. | Judge mode allows the fixed quick suite and R5 verification, scoped policy review, and reads of judge run results. JSON is required for judge writes. A separate web origin can be explicitly allowed, and the packaged app uses one origin. |
| API → optional provider | Untrusted model output could result in an out-of-scope action or expose credentials. | The local adapter sends synthetic candidate IDs and issue dates for invoice selection. The runner validates the chosen ID. Provider credentials stay server-side and the adapter uses fixed HTTPS endpoints with redirects disabled. |

[Tool controls](backend/breakwater/sandbox/controls.py) · [Judge routes](backend/breakwater/api.py) · [Provider adapter](backend/breakwater/models.py)

## Access and retention

- Judge mode serves read-only links for synthetic judge results. Anyone with a
  result ID can read the associated public report or trace. Development
  artifacts are kept outside that public lookup. The local development console
  and its gateways belong on a private interface.
- Policy review requires the session ID and its approval token. The service
  keeps reviews in memory for up to 15 minutes and allows four active sessions
  per client address. The review token is separate from the execution ID.
  An approved version applies to the session’s payment tools and sample.
- The live queue allows three runs per client address in a rolling hour and
  24 runs globally per UTC day. Admissions and quota checks share a PostgreSQL
  transaction. Uvicorn's trusted proxy configuration determines which client
  address the limits use. Visitors behind a shared address share their quota.
- Traces store reference IDs, status, timing, rule decisions, and provider
  metadata. Model prompts, completions, and provider credentials stay outside
  the trace schema. Trial results and traces for durable suites stay in
  PostgreSQL. Local traces and cassettes are files and can be lost with the
  container filesystem.

[Session limits](backend/breakwater/sandbox/gateway.py) · [Queue and quota storage](backend/breakwater/sandbox/run_store.py) · [Trace schema](backend/breakwater/traces.py)

## Deployment assumptions

The public Blueprint enables judge mode and serves the UI and API together.
For a split deployment, configure the exact frontend origin with
`BREAKWATER_WEB_ORIGIN`. CORS governs browser requests. The route allowlist,
quotas, and review token are enforced by the server. Configure
`FORWARDED_ALLOW_IPS` for the trusted reverse proxies so visitors are counted
by their client address.

Keep the PostgreSQL connection string, model gateway token, and any provider
keys in server environment variables. The judge flows run with model
credentials absent. Use synthetic policy text and data in the shared demo.
[Deployment instructions](docs/development.md#deploy-on-render)

## Verification and limits

The backend tests check ledger behavior, approval ordering, draft gates,
public route and result scoping, quotas, and worker recovery. The evaluation
records results for the fixed synthetic scenarios and seeded variants. The
quick suite and R5 comparison have completed in a private window on the
public deployment. Repeat the smoke test after deployment or proxy changes.
[Evaluation](EVALUATION.md) · [Public API and recovery tests](backend/tests/test_durable_runs.py)
