# Breakwater submission draft

## Inspiration

A tool-using agent can finish a chat while a payment is still pending. A lost
confirmation can also make a retry look like a second payment. We wanted a way
to tell what happened from the ledger, approval state, and tool trace before
putting that workflow in front of real users.

## What it does

Breakwater tests a fictional payables agent against service failures and
finance policy. Each scenario starts from a seeded sandbox and checks its
outcome against explicit expectations. A failed check links to trace evidence.
The judge demo can rerun a payment outage with a bounded retry and compare
both versions across fixed seeds and routine cases.

A reviewer can compile the Kestrel finance policy, inspect clause-level
examples, and approve a rules version for their sandbox session. A sample
payment then shows the decision under that version. All invoices, budgets,
payments, and messages in the demo are synthetic.

## How it was built

FastAPI serves the React judge UI, typed tool gateway, and model adapter.
The sandbox checks policy before writes and returns the existing payment
when a release is retried. LangGraph checkpoints the durable trial cursor in
PostgreSQL. Each trial and its trace are saved before the worker advances.
The deployment serves the frontend and API together on Render.
[Architecture image](architecture.png) · [Architecture notes](../ARCHITECTURE.md)

## Challenges and results

We had to distinguish failures that happen before a write from missing
confirmations after it. The same retry policy must recover the first case
and preserve the ledger in the second. We verified the outcomes directly
against the simulated ledger and kept approval decisions tied to the invoice
being reviewed.

The reproducible benchmark passed 198 of 198 trials, including 132 held-out
trials. For the R5 outage, one attempt passed 0 of 3 trials and the bounded
retry passed 3 of 3. All 18 routine trials still passed in that comparison.
The benchmark uses simulated provider responses. Optional hosted-model
measurements are recorded separately. [Evaluation](../EVALUATION.md)

## What’s next

Evaluate controls against representative workflows in a second domain and
measure how they behave with real integrations and independent test data.

## Links and credits

- [Live demo](https://zyrelyx.onrender.com/)
- [Source repository and setup](https://github.com/AdityaChauhanX07/Zyrelyx)
- [Architecture image](architecture.png)
- [Third-party credits](../CREDITS.md)

Before publishing, add the unlisted video URL, team details, and a verified
sample readiness report link. The main stack is Python, FastAPI, Pydantic,
React, TypeScript, Vite, LangGraph, PostgreSQL, SQLite, Docker, and Render.
Groq and OpenRouter are optional local model providers.
