# Architecture

Breakwater runs a fictional payables workflow against a seeded ledger. The
same tool and policy code runs in the scenario runner and the local tool API.
Each trial starts with a fresh world so its outcome can be tied to the seed,
scenario, and controls used for that trial.

```mermaid
flowchart LR
    UI[React console] --> API[FastAPI]
    UI -.-> Replay[Bundled judge replay]
    API --> Runner[Scenario and shadow runner]
    API --> Worker[Durable suite worker]
    API --> Review[Policy compiler and review]
    API --> Model[Optional model router]
    Worker --> Runner
    Worker --> PG[(PostgreSQL trials and checkpoints)]
    Runner --> Sandbox[Synthetic tools, ledger, and policy checks]
    Runner --> Checks[Deterministic checks]
    Checks -->|Local results| SQLite[(SQLite traces and reports)]
    SQLite --> Results[Findings and readiness reports]
    PG --> Results
    Results --> API
```

The synchronous runner saves trace evidence to SQLite. The durable worker
runs the same scenario code and saves each trial and its trace to PostgreSQL.
The public quick suite and R5 verification both use that worker. Both the
synchronous and durable paths use the same report format.
[Architecture image](docs/architecture.png)

## Run and inspect a trial

1. A scenario specifies a seed variant, workflow, optional fault, attempt
   limit, and expected outcomes. The suite resolves the catalog before
   execution. The coverage suite samples new seeds for the existing cases and
   varies the number of rate-limit responses in R1.
   [Scenario catalog](docs/scenarios.md) · [Suite plans](backend/breakwater/sandbox/suites.py)
2. The tool gateway validates inputs and simulated responses, applies time
   and step budgets, and records policy decisions alongside tool spans.
   Payment decisions use the vendor master, purchase order, goods receipt,
   and budget. The ledger returns the existing payment if a write is retried.
   [Tool gateway](backend/breakwater/sandbox/gateway.py) · [Payables workflow](backend/breakwater/sandbox/payables.py)
3. The checks inspect actual decisions, the ledger, approval records, and
   trace evidence. Findings attribute a failure when the trace supports a
   cause. Findings with missing evidence remain unconfirmed.
   [Checks](backend/breakwater/sandbox/oracles.py) · [Findings](backend/breakwater/sandbox/findings.py)
4. A supported retry finding can produce a typed control proposal. Shadow
   verification reruns the original configuration and the proposal in fresh
   worlds across baseline and held-out seeds. The readiness report records
   the comparison, evidence links, open checks, and provenance.
   [Shadow verification](backend/breakwater/sandbox/verification.py) · [Report schema](backend/breakwater/sandbox/readiness.py)

## Policy review and model selection

The Kestrel compiler understands the numbered clauses and selected numeric
edits in the bundled Markdown. It builds draft rules, lints them, checks
boundaries, and compares decisions with handwritten cases. The console lets
reviewers compare expected and observed outcomes by clause. Reviews stay in
an expiring session. Approval records the review decision and activates
the immutable rule version within that session. The public sample uses a
fresh synthetic world with the activated policy.
[Compiler](backend/breakwater/policy/compiler.py) · [Expected decisions](policy/golden_cases.yaml)

For local model-assisted selection, the model receives synthetic invoice IDs
and issue dates. The runner validates its selected ID and applies the same
payables checks. Groq and OpenRouter are optional server-side adapters. The
router reports provider attempts in traces and can fall back when the primary
provider is unavailable or over quota. Recorded selections can be replayed
with a matching seed and request. The bundled cassette uses a stub.
[Model router](backend/breakwater/models.py) · [Selection runner](backend/breakwater/sandbox/agent.py)

## Restart and failure handling

- Synchronous suites run up to four trials concurrently, with one suite
  admitted at a time per process. A durable run saves its resolved plan
  before a PostgreSQL worker starts. A database lock gives one worker the
  queue at a time, and LangGraph checkpoints the trial cursor.
- The worker commits a trial result and its trace before advancing the cursor.
  On restart, saved trials keep their IDs and results. An unfinished trial
  starts again from its seed. The API can show partial results while the
  worker is running. [Durable worker](backend/breakwater/sandbox/durable_runs.py)
- The API serves the judge replay while PostgreSQL starts or recovers. Live
  availability is reported separately, and durable operations return HTTP
  503 while the database is unavailable. An unexpected trial error marks the
  run as failed and leaves saved progress available for inspection.
  [API](backend/breakwater/api.py)

## Verify the design

Run `make eval-replay` and `make ci-regression` from the repository root. For
worker recovery, point `BREAKWATER_TEST_POSTGRES_DSN` at a test database and
run `uv run --locked pytest tests/test_durable_runs.py` from `backend/`.
The integration tests include process termination mid-suite, partial progress,
quota enforcement, and judge result scoping.
[Evaluation](EVALUATION.md) · [Threat model](THREAT_MODEL.md)
