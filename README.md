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

Open the URL printed by Vite. The first screen checks whether it can reach the
API. For a separately hosted frontend, set `VITE_API_URL` to the API origin at
build time and `BREAKWATER_WEB_ORIGIN` to the frontend origin on the API server.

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

## Checks

Run `uv run --locked pytest` from `backend/` and `npm run build` from
`frontend/`. The policy fixtures currently record expected decisions. They do
not yet exercise an enforcement engine.

- [Kestrel finance policy](policy/kestrel-finance-policy.md)
- [Expected decisions](policy/golden_cases.yaml)
- [Demo scenarios](docs/scenarios.md)
- [Third-party credits](CREDITS.md)
