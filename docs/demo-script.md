# Breakwater demo script

Target 3 minutes 30 seconds. Record the public judge page in a private
browser window at 1080p. Load the page before filming and trim the queue
wait from the edit. Keep a completed run open as a backup and identify any
saved footage as a previously recorded run. [Judge demo](https://zyrelyx.onrender.com/) ·
[Saved R5 verification](https://zyrelyx.onrender.com/?run=6d4c39e3-146b-412d-ba67-10271d5f3434)

| Time | Show | Narration |
| --- | --- | --- |
| 0:00–0:25 | On **Overview**, show the paired R5 receipts. | “A fictional payables agent tried to pay an invoice during a brief service outage. With one attempt, it stayed unpaid. With bounded retries, the invoice was paid once. Breakwater shows how we know.” |
| 0:25–0:55 | Select **Verify R5 live**. Show progress briefly, then **Verified**, 48 completed trials, three target trials before and after, and routine completion. | “We compare the same outage across the original seed and two held-out seeds. We also rerun routine payments and replies to check for regressions.” |
| 0:55–1:25 | Open the single-attempt **Trace** for seed `4207`. Select the red **payment unavailable** marker to show HTTP 503. Open the corresponding **Bounded retries** trace and show the second attempt and the paid outcome. | “The trace shows where the service failed before it recorded the payment. The second attempt succeeded, and the ledger recorded one payment.” |
| 1:25–1:50 | Return to the results. Select **Open full report** beside **Verified**, then show the acceptance checks and evidence links. | “The readiness report records what ran, which checks passed, and where to inspect the evidence. You can open the same report again from the saved run.” |
| 1:50–2:35 | Open **Review policy** and select **Compile draft**. Under **Review the draft**, inspect clause 4.1, choose **Approve draft**, then **Try a sample payment**. | “The compiler checks the written payment rules against expected decisions and boundaries. Approval applies the rules to this sandbox session. This sample invoice now needs its own finance approval before payment.” |
| 2:35–3:05 | Open **How it works** or show the architecture diagram. Point to the gateway, checks, and durable worker. | “Typed tools enforce the payment rules in a seeded ledger. Checks read the resulting state, and the worker saves each trial and trace before advancing. CI checks the quick suite against the reviewed baseline.” |
| 3:05–3:30 | Show the evaluation table, then close on the demo and repository URLs. | “The published benchmark passed 198 of 198 trials, including 132 held-out trials. You can run the judge demo or reproduce the benchmark locally without provider keys.” |

Use the counts on screen for the live run. The 198 and 132 totals refer to
the published benchmark. [Architecture diagram](architecture.png) ·
[Evaluation](../EVALUATION.md) · [Repository](https://github.com/AdityaChauhanX07/Zyrelyx)
