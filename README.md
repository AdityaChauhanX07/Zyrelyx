# Breakwater

Breakwater helps teams test whether an AI agent can finish a business workflow
when a service fails or a payment needs approval. It runs a fictional
accounts-payable workflow, connects failed checks to the tool calls that
explain them, and tests a proposed retry policy before anyone adopts it.
Every invoice, vendor, approval, and payment in the demo is synthetic.

Built for the Zyrelyx Global AI Hackathon. The judge demo opens without an
account or model-provider keys. [Live demo](https://zyrelyx.onrender.com/) ·
[Hackathon](https://zyrelyx-global-ai-hackathon.devpost.com/)

## Try the judge demo

1. Select **Replay reference run**. Compare **Original trial** with
   **Recovered trial**. The first attempt hits HTTP 503 and leaves the invoice
   unpaid. With bounded retries, the service recovers and the ledger records
   one payment. The replay is bundled with the page and uses no live run quota.
2. Select **Verify R5 live** to compare the two settings across three seeds.
   Once the result reads **Verified**, choose **Open full report** to see the
   acceptance checks, exact seeds, and trace links. You can also open a
   previously completed run. [Saved R5 verification](https://zyrelyx.onrender.com/?run=6d4c39e3-146b-412d-ba67-10271d5f3434)
3. Open **Review policy**, select **Compile draft**, and inspect clause 4.1 in
   the decision table. Select **Approve draft**, then **Try a sample payment**.
   The approved rules apply to your sandbox session and require separate
   finance approval for the sample invoice.

**Run live quick suite** runs eight synthetic trials and produces its own
readiness report. On a cold start, give the hosted app a moment to load. The
recorded replay is available even when the live queue is busy or offline.

## What we measured

| Check | Result |
| --- | ---: |
| Full benchmark across 22 scenarios and three seeds | 198/198 passed |
| Held-out subset of the benchmark | 132/132 passed |
| Routine benchmark trials held or routed to approval | 0/54 |
| R5 payment outage, one attempt → bounded retries | 0/3 → 3/3 passed |
| Routine completion during R5 verification | 18/18 in both configurations |
| Policy compiler | 33/33 expected decisions and 21/21 boundary checks |

The published benchmark uses synthetic fixtures and simulated model responses.
The public live suites also run without hosted model calls. Optional
Groq and OpenRouter adapters support local model-assisted selection and
separate provider evaluations. [Evaluation and limits](EVALUATION.md) ·
[Reviewed benchmark JSON](evals/results/reference.json)

## How it works

The React and TypeScript UI calls a FastAPI service. Typed tools apply finance
rules to a seeded ledger. Checks compare the outcome with the expected
decision and record the evidence in a trace. A LangGraph worker checkpoints
durable runs in PostgreSQL so a restart can resume from the saved trials.
Local synchronous runs store their traces in SQLite. [Architecture](ARCHITECTURE.md)

## Run locally

From the repository root, build and start the packaged judge demo with Docker.

```sh
docker build -t breakwater:demo .
docker run --rm -p 127.0.0.1:10000:10000 -e BREAKWATER_JUDGE_MODE=1 breakwater:demo
```

Open <http://127.0.0.1:10000/>. The reference replay and policy review work
with this setup. Live judge runs require a PostgreSQL connection.

For development, use Python 3.12 with uv and Node.js 24 with npm. Run the API
and the console in separate terminals from the repository root.

```sh
cd backend
uv sync --locked
uv run --locked uvicorn breakwater.api:app --port 8008
```

```sh
cd frontend
npm ci
npm run dev
```

Open the URL printed by Vite. Use **Run scenario** to inspect individual
trials, **Suite results** for repeated trials, or **Judge demo** to open the
submission view. [Development guide](docs/development.md)

## Reproduce the results

From the repository root, run `make eval-replay` to compare a fresh run with
the published benchmark or `make ci-regression` to check the eight quick
scenarios. Both work without model keys or a database service. [Evaluation](EVALUATION.md#reproduce-the-measurements)

Run `uv run --locked pytest` in `backend/` and `npm run build` in `frontend/`
to check the application. Set `BREAKWATER_TEST_POSTGRES_DSN` to a test database
to include the worker and quota integration tests. The tests use isolated
schemas. Run `make secret-scan` from the root for the CI history scan.

## Deploy the judge demo

The Render Blueprint serves the UI and API together in judge mode and
checks `/healthz`. Set `BREAKWATER_POSTGRES_DSN` in the web service to
enable live runs. The development guide covers proxy settings, retention,
and the post-deploy smoke test. [Render Blueprint](render.yaml) ·
[Deployment instructions](docs/development.md#deploy-on-render)

## Project documentation

- [Architecture](ARCHITECTURE.md) and [diagram](docs/architecture.png)
- [Scenario catalog](docs/scenarios.md) and [Kestrel finance policy](policy/kestrel-finance-policy.md)
- [Threat model](THREAT_MODEL.md)
- [Devpost write-up](docs/devpost.md) and [demo script](docs/demo-script.md)
- [Credits](CREDITS.md) and [MIT License](LICENSE)
