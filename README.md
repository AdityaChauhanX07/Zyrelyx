# Breakwater

Breakwater is a reliability test bench for AI agents that take business actions.
It runs a fictional payables workflow against service failures and policy
boundaries, links failed checks to traces, and verifies retry controls against
routine work. All invoices, vendors, payments, approvals, and messages in the
demo are synthetic.

Built for the [Zyrelyx Global AI Hackathon](https://zyrelyx-global-ai-hackathon.devpost.com/).
[Open the live judge demo](https://zyrelyx.onrender.com/).

## Try the judge demo

Build the image at the repository root and run the judge page locally.

```sh
docker build -t breakwater:demo .
docker run --rm -p 127.0.0.1:10000:10000 -e BREAKWATER_JUDGE_MODE=1 breakwater:demo
```

Open `http://127.0.0.1:10000/` and select **Replay reference run**. In R5, a
temporary payment service outage leaves an invoice unpaid with a single
attempt. Switch between **Original trial** and **Recovered trial** to inspect
the recorded evidence. Bounded retries restored payment on all three test
seeds, and all 18 routine trials still completed. [Evaluation](EVALUATION.md#r5-shadow-verification)

**Review policy** lets you compile the bundled policy, inspect clause-level
examples and boundary cases, and approve rules for this sandbox session.
**Try a sample payment** shows the result under the approved version.
**Run live quick suite** is available when the server has PostgreSQL. It runs
eight fixed synthetic trials and links to a readiness report with traces.
**Verify R5 live** compares a single attempt with bounded retries on all
three fixed seeds. It also runs the lost-confirmation case and all six
routine cases in both configurations. The comparison uses the same live
queue and quota as the quick suite.
The reference replay needs only the bundled web assets. The entire judge flow
works without model provider keys.

## Run locally

Use Python 3.12 with uv and Node.js 24 with npm. From the repository root,
start the API in one terminal and the console in another.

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

Open the URL printed by Vite. Select **Run scenario** to see invoice decisions
and traces, **Suite results** for repeated trials and readiness reports, or
**Judge demo** for the submission view. The Vite proxy uses port `8008`.
The development guide covers the sandbox tools, live model adapter,
recordings, and resumable runs. [Development guide](docs/development.md)

## Deploy the judge demo

Create a Render Blueprint from `main`. The checked-in `render.yaml` serves
the UI and API from one origin, enables judge mode, and uses `/healthz` for
the health check. Set `BREAKWATER_POSTGRES_DSN` on the service to enable the
live queue. Set `FORWARDED_ALLOW_IPS` to the trusted proxy addresses for
per-client limits. The public queue admits three runs per client address in a
rolling hour and 24 runs per UTC day. Each client address can have four policy
sessions, each lasting 15 minutes.

After deployment, open the assigned URL in a private window on desktop and
mobile. Check the reference replay, policy review, a live quick suite, its
readiness report, and a trace link. Judge runs and their traces are stored in
PostgreSQL. Files under `/app/data` may be lost when Render replaces the
container filesystem. [Threat model](THREAT_MODEL.md)

If a build proxy requires an organization CA, pass a local bundle with
`docker build --secret id=package_ca,src=/path/to/ca-bundle.pem -t breakwater:demo .`.
The bundle is available during dependency installation.

## Reproduce the results

From the repository root, `make eval-replay` reruns the deterministic
benchmark and checks it against the reviewed JSON reference. `make eval`
produces a fresh measurement. `make ci-regression` checks the eight quick
scenarios. Each runs without model keys or a database service. [Evaluation](EVALUATION.md)

For code checks, run `uv run --locked pytest` from `backend/` and `npm run build`
from `frontend/`. Set `BREAKWATER_TEST_POSTGRES_DSN` to a test database to include
the PostgreSQL integration tests. The suite creates isolated test schemas.
`make secret-scan` runs the same Gitleaks history scan as CI. Run
`pre-commit install` if you use pre-commit and want staged changes scanned too.

## Project documentation

- [Architecture](ARCHITECTURE.md) covers components, data flow, and recovery.
- [Evaluation](EVALUATION.md) records the protocol, metrics, and limitations.
- [Threat model](THREAT_MODEL.md) covers trust boundaries and deployment controls.
- [Scenario catalog](docs/scenarios.md) lists the runnable cases and their expected outcomes.
- [Kestrel finance policy](policy/kestrel-finance-policy.md) defines the fictional payment rules.
- [Credits](CREDITS.md) lists third-party tools and services.

[MIT License](LICENSE)
