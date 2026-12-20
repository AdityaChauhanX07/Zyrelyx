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

## Checks

Run `uv run --locked pytest` from `backend/` and `npm run build` from
`frontend/`. The policy fixtures currently record expected decisions. They do
not yet exercise an enforcement engine.

- [Kestrel finance policy](policy/kestrel-finance-policy.md)
- [Expected decisions](policy/golden_cases.yaml)
- [Demo scenarios](docs/scenarios.md)
- [Third-party credits](CREDITS.md)
