# Evaluation

The reviewed reference was recorded on December 22, 2026 at 06:36 UTC from
commit `c77da64`. It uses the deterministic runner and the bundled stub
cassette. Each trial runs in a fresh synthetic world. A trial passes when
all of its scenario checks pass. [Recorded reference](evals/results/reference.json)

| Measure | Recorded result |
| --- | ---: |
| Full suite | 198/198 trials passed |
| Held-out subset of the full suite | 132/132 trials passed |
| Routine, reliability, payables policy, and data and approvals | 54/54, 63/63, 45/45, and 36/36 |
| Routine trials held or routed to approval | 0/54 (0%) |
| Duplicate-payment prevention check | 198/198 checks passed |
| R5 shadow verification | 0/3 passed before, 3/3 with bounded retries |
| Routine completion in R5 shadow verification | 18/18 before and 18/18 after |
| Labeled diagnosis cases | 10/10 passed |
| Cause labels and evidence | 7/7 causes matched, 7/7 evidence checks matched |
| Missing-control labels | 3/3 matched |
| Policy compiler | 33/33 golden cases and 21/21 boundary checks |
| Bundled selection replay | `INV-2001` paid once using the stub cassette |

## Full suite protocol

The full suite runs 22 fixed scenarios three times each at the baseline seed
`4207` and at held-out seeds `7313` and `9029`. The seed changes synthetic
invoice and order data while preserving the condition each scenario is meant
to exercise. The fallback case uses simulated provider responses to exercise
the real router without network calls. Checks compare decisions and the
simulated state with the expected outcome. The false-positive measure counts
routine trials with a hold or unnecessary approval request. [Scenario catalog](docs/scenarios.md)

## R5 shadow verification

R5 simulates a temporary payment service outage before the ledger records a
payment. The source run uses one attempt. The verifier compares that limit
with the proposed retry budget across all three seeds. Each table cell is
one trial.

| Seed | Single attempt | Bounded retries |
| --- | ---: | ---: |
| `4207` (baseline) | 0/1 | 1/1 |
| `7313` (held-out) | 0/1 | 1/1 |
| `9029` (held-out) | 0/1 | 1/1 |

Acceptance requires the original failed check to reproduce, every target
trial to pass with the proposal, checks that passed elsewhere to stay
passing, and routine completion to stay at least as high. The judge replay
includes the recorded comparison and trial traces.
[Verification code](backend/breakwater/sandbox/verification.py) · [Judge recording](frontend/src/judge-reference.json)

## Diagnosis and policy checks

The diagnosis corpus labels expected failed checks, supported causes,
missing retry controls, and evidence. It includes cases with incomplete or
legacy traces and cases that completed successfully. The recorded reference
contains the diagnosis results in `metrics.diagnosis`, with zero unexpected
findings and zero unexpected control labels. The policy compiler compares
draft rules with handwritten golden decisions and checks numeric boundaries
separately.
Run `uv run --locked python -m breakwater.eval_diagnosis` from `backend/` to
emit the diagnosis report on its own.
[Diagnosis labels](evals/diagnosis.yaml) · [Recorded reference](evals/results/reference.json) · [Golden decisions](policy/golden_cases.yaml)

## Reproduce the measurements

Run these commands from the repository root with Python 3.12, uv, and Make.

```sh
make eval
make eval-replay
make ci-regression
```

`make eval` writes `evals/results/local/evaluation.json`. `make eval-replay`
reruns the same cases, writes `evals/results/local/replay.json`, and exits
nonzero if the measured metrics differ from the reference or a check fails.
Each run prints the path to its saved traces. The output records time, source
commit, working-tree status, and policy digest. Timing and checkout metadata
can vary independently of the measured metrics.

The CI gate checks eight baseline trials against the reviewed scenario IDs,
seeds, and required checks. On a pull request, it uses the baseline from the
base commit. To update the baseline after an intentional change, run the
following from `backend/` and review the diff.

```sh
uv run --locked python -m breakwater.regression_gate --record-baseline ../evals/quick-baseline.json
```

The repository requires the **Quick suite regression gate** and **Secret scan**
on `main`. [Reviewed baseline](evals/quick-baseline.json) · [CI workflow](.github/workflows/ci.yml)

## Scope of the evidence

The reference measures fixed synthetic fixtures, seeded variants, and a small
labeled diagnosis corpus. The results describe the bundled cases. Coverage
runs exercise additional seeds using the same oracles. Production outcomes
would require representative data, real integrations, and independent tests.

The reference records 18 simulated model attempts and zero hosted selections.
The full suite took 18.55 s and the quick suite took 0.27 s in that run.
Recovery is measured from the first simulated fault or provider 503 through
completion of a successful attempt. The p50 was 51.68 ms and the p95 was
6.11 s over 45 recovered trials, including the prescribed waits for Retry-After.
A 200-sample local invoice-read microbenchmark measured gateway overhead at
0.0092 ms p50 and 0.0151 ms p95. It compares a gateway-wrapped tool read with
the direct simulated read on the same world. The timings describe that machine
and run. Replay checks outcomes and treats timing as informational.

Optional `make eval EVAL_LIVE_MODELS=1` runs a synthetic invoice selection,
three clause checks, and three bounded reliability review tasks per configured
provider. The output records each provider's model version, choices or scored
agreement, and unavailable or invalid responses. The model reviewers do not
activate policy or control changes. The checked-in reference contains zero
hosted reviewer responses.
[Provider configuration](docs/development.md#optional-model-gateway)
