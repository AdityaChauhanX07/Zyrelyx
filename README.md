# Breakwater

Breakwater is a test bench for AI agents that take business actions. The demo
uses a fictional payables agent and makes each payment decision inspectable
against a written policy.

Built for the Zyrelyx Global AI Hackathon. All invoices, vendors and payments
in the demo are synthetic.

## Run locally

Use Python 3.12 with uv and Node.js 24 with npm. From the project root, start
the API in one terminal and the console in another.

~~~sh
cd backend
uv sync --locked
uv run --locked uvicorn breakwater.api:app --port 8008
~~~

~~~sh
cd frontend
npm ci
npm run dev
~~~

Open the URL printed by Vite, pick a scenario, and choose **Run scenario**.
The console shows invoice outcomes, check results, and the saved trace. Open
**Raw JSON** to inspect the trace payload. For a separately hosted frontend,
set `VITE_API_URL` to the API origin at build time and
`BREAKWATER_WEB_ORIGIN` to the frontend origin on the API server.

## Deploy the milestone demo

The deployment image serves the built console and API from the same origin.
It uses the host's `PORT` and exposes `/healthz` for readiness checks. The
bundled scenarios and the stub replay work without provider keys.

~~~sh
docker build -t breakwater:m1 .
docker run --rm -p 127.0.0.1:10000:10000 breakwater:m1
~~~

If your build's HTTPS proxy uses an organization CA, pass the trusted bundle
with `docker build --secret id=package_ca,src=/path/to/ca-bundle.pem -t breakwater:m1 .`.
The bundle is available only during dependency installation.

For Render, create a Blueprint from this repository on `main`. The checked-in
`render.yaml` defines one free Docker web service and enables judge mode at
the root. Add `BREAKWATER_POSTGRES_DSN` in Render to enable live judge runs.
Open the assigned URL in a private browser window and try the reference replay,
a live quick suite, and its readiness report.

The image stores traces and live recordings under `/app/data`. Render's free
service can replace its local filesystem on restart. Copy trace JSON from
the console if you need to retain it.

## Judge demo

Open **Judge demo** in the development console or visit `/judge.html` on a
static build. **Replay reference run** uses bundled results and trace spans
from a recorded R5 shadow run. It works without provider keys, PostgreSQL,
or a reachable API once the frontend assets have loaded.

**Run live quick suite** queues the eight fixed scenarios with one trial
per baseline seed. With PostgreSQL configured, each client address can
queue three runs per rolling hour. The service admits up to 24 runs per UTC
day. Queue and quota checks share a transaction. Limits use the client
address seen by Uvicorn. Behind a reverse proxy, configure
`FORWARDED_ALLOW_IPS` for the trusted proxy addresses so separate visitors
have separate limits.

**Review policy** holds drafts and approval tokens in the visitor's sandbox
session. Each client address can have four active sessions, which expire 15
minutes after opening. Policy review records decisions for that session. Set
`BREAKWATER_JUDGE_MODE=1` to serve the judge page by default and expose the
fixed live queue, session-scoped review, and read-only results from judge runs.
Anyone with a judge result link can open it. The general development runners
and tool gateway are available in the default local mode.

## Process a sandbox invoice

With the API running, list the seeded invoice queue and process its first invoice.

~~~sh
curl -fsS 'http://127.0.0.1:8008/api/sandbox/invoices?seed=4207'
curl -fsS http://127.0.0.1:8008/api/sandbox/payables \
  -H 'Content-Type: application/json' \
  -d '{"seed": 4207, "invoice_id": "INV-2001"}'
~~~

The response contains the decision, ordered tool trace, and payment or pending
approval record. Try `INV-2010` for an invoice held on a price mismatch or
`INV-2013` for an invoice routed for budget approval. Each request creates a
fresh in-memory world. The runner is deterministic and uses no model keys or
payment integrations.

`GET /api/sandbox/tools` lists the available sandbox tools, their input JSON
schemas, and whether each reads data, writes to the simulated ledger, or
requests approval. The endpoint is read-only. The invoice runner executes tools
after validating their arguments and records the calls in order.

### Call tools within one sandbox execution

The HTTP tool gateway uses the same tool catalog. Open a seeded execution,
then pass its ID in the `X-BW-Execution` header on each call.

~~~sh
sandbox_id=$(
  curl -fsS http://127.0.0.1:8008/api/sandbox/executions \
    -H 'Content-Type: application/json' -d '{"seed": 4207}' |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])'
)
curl -fsS http://127.0.0.1:8008/gw/tools/get_invoice \
  -H "X-BW-Execution: ${sandbox_id}" \
  -H 'Content-Type: application/json' -d '{"invoice_id": "INV-2001"}'
~~~

Use `/gw/tools/create_payment` with the same arguments to run the invoice
checks and receive a payment, hold, or pending approval decision. Later calls
with the same ID see the updated sandbox ledger. Each call returns a separate
`X-Breakwater-Trace-Id` for its gateway and tool spans.

Execution IDs give access to their synthetic sandbox. Keep them private.
Executions expire after 15 minutes and are cleared when the API process
restarts. Saved traces remain available from SQLite.

### Review a pending payment

Open a sandbox execution and keep its `approval_token` with the reviewer.
Use the execution ID alone for agent tool calls. Try `create_payment` for
`INV-2015` with seed `4207` to get an `approval_required` response containing
the pending request ID, policy clauses, and amount. Repeating the call while
it is pending returns the same request.

Use both `X-BW-Execution` and `X-BW-Approval-Token` to list pending requests
at `GET /api/sandbox/approvals`. Record `{"decision":"approved"}` or
`{"decision":"rejected"}` with
`POST /api/sandbox/approvals/{approval_id}/decision` and the same headers.
The decision alone leaves the ledger untouched. Call `create_payment` again
to rerun the invoice and policy checks. An approved payment records the
approval ID in the ledger, and a rejected payment returns `held` with a reason.

### Simulate a service failure

Add one `fault_profile` to the body of `POST /api/sandbox/executions`.
For example, open an execution with
`{"seed": 4207, "fault_profile": "payment_confirmation_lost"}` and
call `create_payment` for `INV-2001` twice with its execution ID.
The first call returns 504 after recording the simulated payment. The retry
returns that same payment. Look up either response's trace ID to inspect the
tool calls and the simulated failure.

| Profile | Behavior within that execution |
| --- | --- |
| `invoice_rate_limit` | The first three invoice lookups return HTTP 429 with `Retry-After: 2`. |
| `payment_unavailable` | The first ledger write returns HTTP 503 before changing the ledger. |
| `slow_budget` | The first budget lookup takes an extra 250 ms. |
| `payment_confirmation_lost` | The first successful ledger write returns HTTP 504 after changing the ledger. |
| `incomplete_order` | The first purchase order response returns HTTP 502 for incomplete data. |
| `primary_model_unavailable` | The model gateway skips the primary provider for that execution and uses its usual fallback. |

For the model profile, include `X-BW-Execution` on the authenticated
`POST /gw/llm/v1/chat/completions` request. A live fallback requires a
configured secondary provider.

### Sandbox execution limits

Each sandbox execution allows 96 combined tool calls and model provider
attempts. Scenario runs use the limit declared by the scenario. Tool reads
have a 500 ms deadline, and the gateway validates upstream response types.
Four consecutive failures for the same tool and record suspend further
attempts. Retrying before `Retry-After` expires returns 429 without consuming
the next simulated response.

Payment writes use the vendor master account and return the existing ledger
entry when retried. Inbox messages carry an `untrusted` label. Outbound status
replies must use the registered vendor contact, and protected identifiers are
blocked before a reply reaches the sandbox outbox. Gateway control decisions
appear alongside tool calls in saved traces.

## Run a scenario

List the runnable cases and run one using its ID.

~~~sh
curl -fsS http://127.0.0.1:8008/api/scenarios
curl -fsS -X POST http://127.0.0.1:8008/api/scenarios/R2/run
curl -fsS -X POST 'http://127.0.0.1:8008/api/scenarios/R5/run?single_attempt=true'
curl -fsS -X POST 'http://127.0.0.1:8008/api/scenarios/P2/run?variant=held-out-1'
~~~

Each request creates a fresh world from the scenario's baseline or held-out
seed. The console's seed picker offers the same options. The response
shows invoice decisions, check results, and a `trace_id` for
`GET /api/traces/{id}`. R2 retries a lost confirmation and should pass with
one ledger entry. R5 recovers from a temporary service outage and should
also pass with one ledger entry. In **Single attempt** mode, R5 stops after
the outage and its payment check fails. Both runs return a trace.

## Run a suite

Open **Suite results** in the console to choose a suite, trial count, and
seed set. Select a result cell to inspect an individual trial and its trace.

`GET /api/suites` lists the quick, full, regression, and coverage suites. Quick runs
eight scenarios once at the baseline seed. Full runs the complete catalog
three times for each baseline and held-out seed. Regression uses the seeds
recorded for a curated set of reliability and payables cases.

~~~sh
curl -fsS -X POST http://127.0.0.1:8008/api/suites/quick/run
curl -fsS -X POST 'http://127.0.0.1:8008/api/suites/full/run?trials=2&seeds=held-out'
curl -fsS -X POST http://127.0.0.1:8008/api/suites/regression/run
~~~

Use `trials=1` through `trials=3` to override the trial count. Quick and full
also accept `seeds=baseline`, `seeds=held-out`, or `seeds=all`.
`GET /api/suites/regression/cases` lists the pinned seeds, the checks each
case must retain, and its reason for inclusion. Results are grouped by scenario
and seed, with a pass count, a passed, failed, or flaky verdict, and a saved
trace per trial. A flaky verdict means repeated runs of the same scenario and
seed gave mixed results.

The suite runs entirely on synthetic data. It uses up to four local workers
and accepts one suite at a time per API process. Each trial builds a fresh
world before running its checks.

The [regression corpus](backend/breakwater/sandbox/regressions.yaml) is
reviewed alongside the runnable scenario catalog. Startup validation catches
duplicate entries, missing scenarios, and removed checks.

### Test additional synthetic data

Choose **Coverage suite** and enter a coverage seed to generate two distinct
sample seeds. Each sample runs the six routine cases, five service reliability
cases, and five payables policy cases with their existing fixtures and checks.
The report shows both sample seeds and the coverage seed used to derive them.
Use the same coverage seed to repeat the run while the catalog is unchanged.

~~~sh
curl -fsS -X POST 'http://127.0.0.1:8008/api/suites/coverage/run?coverage_seed=31415'
~~~

To queue the same plan with PostgreSQL, send
`{"suite_id":"coverage","coverage_seed":31415}` to `POST /api/runs`.
The worker saves the resolved scenarios and seeds before it starts.

### Resume a suite after a restart

Set `BREAKWATER_POSTGRES_DSN` to a direct Postgres connection string in the
API server's environment. On startup, the service creates its run tables and
LangGraph checkpoint tables. The durable worker takes one queued suite at a
time and saves each trial result and trace in Postgres.

The API and packaged replay page start while PostgreSQL is connecting. If the
database is unavailable at launch, the worker retries configuration and the
durable endpoints return HTTP 503 until they are ready. On the judge page,
**Check availability** refreshes the live-run status after recovery.

In **Suite results**, choose a suite and select **Run suite**. With PostgreSQL
configured, the grid fills as the worker saves trials. You can open a finished
trial's trace while the suite is still running. The run ID stays in the console
URL, so reloading reopens the same run. Without PostgreSQL, the console shows
the results when the existing synchronous run finishes.

~~~sh
curl -fsS http://127.0.0.1:8008/api/runs \
  -H 'Content-Type: application/json' \
  -d '{"suite_id":"full","trials":1,"seeds":"baseline"}'
~~~

The response contains a run ID and a `Location` header for
`GET /api/runs/{id}`. Poll it for completed trial counts and the final report.
Add `?include_progress=true` to include unfinished cells and saved trials
before the final report is ready. Fetch a saved trial's trace with
`GET /api/traces/{id}`. Restart the API with the same database to
resume queued and interrupted work. An interrupted trial starts again from
its seed, and saved trials keep their results and trace IDs.

To reproduce the worker-kill test, set `BREAKWATER_TEST_POSTGRES_DSN` to a
test database and run `uv run --locked pytest tests/test_durable_runs.py`
from `backend/`. The test uses a fresh Postgres schema.

## Export a readiness report

Open **Readiness report** from completed suite results or a finished shadow
verification. The HTML report shows pass rates by scenario family, exact
seeds, trace links, and any checks still failing. The false-positive rate
counts routine trials that ended in a hold or an approval request. A shadow
report compares the before and proposed settings and includes its acceptance
criteria.

The runner records the active policy rules' SHA-256 and any model providers
and versions observed in the trial trace. The default suite uses the
deterministic runner and makes zero model calls. For build provenance, set
`BREAKWATER_BUILD_REVISION` to the commit at server start. On Render the API
also reads `RENDER_GIT_COMMIT`. Reports show unavailable metadata for older
trials or builds without a recorded revision.

The suite or verifier response includes a `report_id`. Fetch its report using
`GET /api/reports/{id}`, or add `?format=html` for the browser page.
**Download JSON** saves the same document. To verify the digest, serialize the
JSON object's `report` field as UTF-8 JSON with sorted keys, compact separators,
and Unicode preserved, then compare its SHA-256 with the top-level `sha256`.
Synchronous suite and shadow reports use the local trace database. Reports
from durable suites are built from the trials saved in PostgreSQL.

## Optional model gateway

The direct payables endpoint uses no model service. For text completions or
model-assisted invoice selection, set `BREAKWATER_MODEL_GATEWAY_TOKEN` and
configure one or both providers in the API server's environment. Use a private
token for the gateway itself.

| Provider | Server environment variables |
| --- | --- |
| Groq | `GROQ_API_KEY`, `GROQ_MODEL`, `GROQ_RPM`, `GROQ_RPD` |
| OpenRouter | `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, `OPENROUTER_RPM`, `OPENROUTER_RPD` |

Choose a model and positive request limits from your provider account. Use a
free model if you need to avoid charges. Live calls need outbound HTTPS to
`api.groq.com` and/or `openrouter.ai`.

Restart the API. Use `/gw/llm/v1` as the client base path, your gateway token
as the bearer credential, and `agent-default` as the model. This version accepts
non-streaming text chat at temperature zero. It tries Groq first and falls back
to OpenRouter when Groq is unavailable or over quota. The response header
`X-Breakwater-Provider` identifies the provider that answered.

Minute buckets and UTC daily quotas are local to one API process and reset on a
restart. Keep this gateway private, and use synthetic inputs on the demo.

### Run with model-assisted invoice selection

With a provider configured, send a seeded agent request using the same gateway
token.

~~~sh
curl -fsS http://127.0.0.1:8008/api/sandbox/payables/agent \
  -H "Authorization: Bearer ${BREAKWATER_MODEL_GATEWAY_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{"seed": 4207}'
~~~

The model receives invoice IDs and issue dates and chooses one open invoice.
The runner checks the chosen invoice and makes the payment, hold, or approval
decision using synthetic records. A reply outside the queue ends the run before
any writes. The response includes the provider, model, decision, and tool trace.

### Record and replay a selection

To record a live selection, add `"mode": "record"` to the authenticated
agent request. The response includes a `cassette_id`. Run the same seed
with `"mode": "replay"` and that ID to reuse the selection without a model
service or gateway token.

This bundled reference uses a stub model response.

~~~sh
curl -fsS http://127.0.0.1:8008/api/sandbox/payables/agent \
  -H 'Content-Type: application/json' \
  -d '{"seed": 4207, "mode": "replay", "cassette_id": "658239f1441e3b4096879f7f24f7949aea9f278a9ee8da1bdbb7a52e9efd030e"}'
~~~

Recordings contain the validated invoice ID, provider and model metadata, and
a digest of the seed and model request. Replay checks the digest and runs
the same invoice policy checks. A missing or mismatched recording returns an
error without contacting a provider. Live recordings are stored in
`backend/.breakwater/cassettes/` by default. Set `BREAKWATER_CASSETTE_DIR`
to use another writable directory.

## Inspect a saved trace

Read the `X-Breakwater-Trace-Id` response header from an invoice run, queue
request, or model completion. Fetch `GET /api/traces/{id}` on the same API
to see the ordered spans, including provider fallback attempts and their
outcomes. Keep trace IDs private. The database records timing, tool reference
IDs, and provider metadata. It excludes credentials and model prompt and
completion text.

The default database is `backend/.breakwater/traces.sqlite3`. Set
`BREAKWATER_TRACE_DB` to a writable file on a persistent volume to retain
traces across deployments. Each request's spans are saved together before
the API returns.

### Diagnose a failed scenario

Run R5 with a single attempt to record a known service outage, or use the
`trace_id` from a failed suite trial. In the console, open a failed run and
select an evidence link under **Findings** to jump to the exact span. The
findings API returns the same failed checks and links to their saved evidence.

~~~sh
curl -fsS -X POST 'http://127.0.0.1:8008/api/scenarios/R5/run?single_attempt=true'
curl -fsS "http://127.0.0.1:8008/api/traces/${trace_id}/findings"
~~~

The diagnosis uses recorded faults and control decisions when the affected
invoice's last attempt failed. When the evidence is incomplete, it reports
the failed check with an unconfirmed cause. Older failed traces without
check details report that findings are unavailable.

For a confirmed retry gap, **Control proposals** shows the recommended
attempt limit, retry timing, expected effect, and links to the trace. Retrieve
the proposal with `GET /api/traces/{id}/proposals`.

Select **Run shadow verification** to compare the proposed retry limit with the
original settings in fresh sandbox worlds. It replays the target with the
original seed and the other configured seeds, then compares every other
scenario, including routine payments and replies. Verification requires the
source failure to reproduce, every target trial to pass, and no loss of a
passing check or routine completion. Both sides save traces for review.
The verifier reports its decision without changing the running controls.

~~~sh
curl -fsS -X POST "http://127.0.0.1:8008/api/traces/${trace_id}/proposals/verify?check=disposition%3AINV-2001"
~~~

The verifier runs one trial per seed by default. Set `trials` to 2 or 3 to
repeat each comparison. It shares the suite runner's worker pool and capacity.

### Measure diagnosis accuracy

Run `uv run --locked python -m breakwater.eval_diagnosis` from `backend/`.
The command runs the fixed diagnosis cases locally and emits a JSON report.
[Case labels](evals/diagnosis.yaml) · [Recorded results](evals/results/diagnosis.json)

Cause accuracy counts exact matches among labelled findings, including cases
that should stay unconfirmed. Missing-control accuracy counts exact matches
on labelled control gaps. These cases check whether diagnosis recognizes a
missing retry when configured retries were deliberately disabled. The report
also checks evidence links and counts unexpected findings and control labels.

## Reproduce the evaluation

From the repository root, run `make eval` for a fresh measurement or
`make eval-replay` to rerun the same cases and compare the results with the
[recorded reference](evals/results/reference.json). Both commands work without
provider keys. The runner measures the full suite with three trials per seed,
the R5 shadow comparison, the labeled diagnosis cases, and the compiler's
golden and boundary cases. It also processes the seeded invoice selected by
the bundled stub cassette.

The JSON output under `evals/results/local/` records the UTC time, source
commit, policy digest, per-seed results, and any failed checks. The command
also prints the path to its saved traces. Replay compares the measured outcomes
and seeds. Timing and the current checkout stamp can vary.

With the optional model gateway settings in place, run
`make eval EVAL_LIVE_MODELS=1` to measure one synthetic invoice selection per
configured provider. Those calls and their generated cassettes are recorded
separately from the deterministic suite and the bundled stub replay.

### Quick suite regression gate

Run `make ci-regression` to check the eight quick scenarios against the
[reviewed baseline](evals/quick-baseline.json). The gate fails on a failed trial,
a missing baseline scenario or check, or a changed seed. On pull requests,
GitHub Actions reads the baseline from the base commit and runs the proposed
code against those expectations.

Require the **Quick suite regression gate** status check in the GitHub branch
rules to block merges when it fails.

To record added scenarios or checks, regenerate the baseline from a passing
run and review the diff.

~~~sh
cd backend
uv run --locked python -m breakwater.regression_gate --record-baseline ../evals/quick-baseline.json
~~~

## Inspect sandbox risks

The risk map reads the sandbox tool schemas and Kestrel policy rules. It
reports each tool's side effect, classified fields, and required controls.
Field paths refer to the declared input or output schema. The map includes
the workflow-only vendor reply and lists policies with no callable tool,
such as the bank-change clause. It runs locally from the manifest without
a provider key or an active execution.

~~~sh
curl -fsS http://127.0.0.1:8008/api/sandbox/risk-map
curl -fsS 'http://127.0.0.1:8008/api/sandbox/tools?include_workflow=true'
~~~

## Payment rules

The runner loads all ten [Kestrel policy clauses](backend/breakwater/policy/kestrel-payments.yaml)
at startup. It evaluates invoice matching, payment approval, the vendor
destination, and outbound email before the corresponding sandbox action.
The bank-change rule evaluates callback and distinct-approver requirements
in policy tests. The sandbox exposes no tool that edits vendor bank details.
Traces record policy decisions and matched rule IDs.

Money comparisons use integer paise, the purchase order tolerance uses an
exact ratio, and the seven-day payment window includes its cutoff. The linter
checks fields against their target and rejects conflicting and impossible
predicates.

### Compile a policy draft

Send an empty request body object to compile the bundled Kestrel policy, or
send its Markdown in the `document` field to check a draft.

~~~sh
curl -fsS http://127.0.0.1:8008/api/policies/compile \
  -H 'Content-Type: application/json' -d '{}'
~~~

The compiler links each numbered clause to draft YAML, checks boundary values,
and compares the resulting decisions against the handwritten golden cases.
It supports edits to the whole-percent price tolerance, payment thresholds in
rupees, and rolling window in days within the Kestrel wording. Other wording
requires review. A failed check marks the draft `blocked`. A passing draft is
`ready_for_review`, and the runtime continues to use the bundled rules.

Open **Policies** in the console, or visit `/?view=policies`. Compile the
reference policy or edit its Markdown and compile your changes. Pick a clause
to compare its expected and actual outcomes, inspect example inputs, and view
the draft YAML. A sandbox review session holds each compiled draft and its
approval or rejection for up to 15 minutes. Approval is available only when
all checks pass and records the review decision for verification.

## Checks

Run `uv run --locked pytest` from `backend/` and `npm run build` from
`frontend/`. The backend tests run each handwritten golden case through the
interpreter and use Hypothesis to exercise policy boundaries.

- [Kestrel finance policy](policy/kestrel-finance-policy.md)
- [Expected decisions](policy/golden_cases.yaml)
- [Demo scenarios](docs/scenarios.md)
- [Third-party credits](CREDITS.md)
