# Breakwater

**Test whether an AI agent can recover from service failures and still follow finance policy.**

## Inspiration

A payment agent can finish its turn while an invoice is still unpaid. A
confirmation can also go missing after a payment has already been recorded.
We wanted a way to tell these cases apart using the ledger, approval state,
and tool trace before trusting the workflow with real business actions.

## What it does

Breakwater runs a fictional accounts-payable workflow against service failures
and finance rules. Each scenario starts from a seeded sandbox with explicit
expectations. When a check fails, the result links to the tool calls and
policy decisions that explain it. The judge demo reruns a payment outage
with a bounded retry and checks whether the same change preserves routine work.

Reviewers can also compile the Kestrel finance policy and inspect the
decisions attached to each clause. Approving a draft activates its rules
for that sandbox session. A sample invoice then shows which finance approval
is needed before the payment can be released. All records are synthetic.

## How we built it

React and TypeScript render the runs, trace timelines, and policy review.
FastAPI exposes a typed tool gateway and a seeded simulation of invoices,
purchase orders, budgets, approvals, and payments. The simulator returns
the original payment on a retry if the ledger already recorded it. The
verifier judges the control against the resulting state and trace evidence.

LangGraph checkpoints the trial cursor in PostgreSQL. The worker saves
each trial and its trace before moving on, so a run can resume after a
restart. SQLite stores local synchronous runs. Render hosts the packaged
app and judge mode limits public live runs to the fixed demo suites.
[Architecture diagram](architecture.png) · [Architecture notes](../ARCHITECTURE.md)

## Challenges we ran into

A temporary outage before the write and a missing confirmation after it
both look like failures to the agent. Retrying can recover the first case.
For the second, we check the ledger directly to show that the retry returns
the original payment and records no additional write. The shadow comparison
also checks routine payments and replies so the proposed retry budget does
not silently break work that already passed.

## What we’re proud of

The published benchmark passed **198 of 198** trials, including **132
held-out trials**, across 22 synthetic scenarios. For the R5 outage, the
single attempt passed **0 of 3** target trials and bounded retries passed
**3 of 3**. All **18 routine trials** passed with each retry setting.

The public demo can rerun that comparison and generate a downloadable
readiness report. You can reproduce the published benchmark locally.
It uses simulated model responses. [Evaluation](../EVALUATION.md)

## What’s next for Breakwater

Evaluate the same controls with independent test data and representative
workflows from a second domain. Measure how the controls hold up when the
sandbox is replaced by real integrations.

## Built with

Python, FastAPI, Pydantic, React, TypeScript, Vite, LangGraph, PostgreSQL,
SQLite, Docker, and Render. Groq and OpenRouter are optional local model
providers. [Credits](../CREDITS.md)

## Project links

- [Live judge demo](https://zyrelyx.onrender.com/)
- [Saved R5 verification](https://zyrelyx.onrender.com/?run=6d4c39e3-146b-412d-ba67-10271d5f3434) with **Open full report**
- [Source repository and setup](https://github.com/AdityaChauhanX07/Zyrelyx)

## Before submitting

- Add the recorded demo video URL. Confirm it opens in a private window.
- Add the team details and upload the architecture diagram or a current
  screenshot showing the R5 comparison.
- Open the demo and saved result in a private window. Check **Open full
  report** and one trace from the report. Refresh the saved result link
  if it no longer opens.
- Confirm judges can access the repository using the visibility required by
  the event.
