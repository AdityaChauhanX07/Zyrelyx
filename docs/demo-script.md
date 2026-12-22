# Breakwater demo script

Target 3 minutes 30 seconds. Use the public judge page in a private window
and open it before recording so the demo is ready. Record the R5 replay,
a new live verification, the readiness report, and the policy demo. Keep
one completed live run open as a backup and label any saved footage.
[Judge demo](https://zyrelyx.onrender.com/)

| Time | Show | Narration |
| --- | --- | --- |
| 0:00–0:25 | Open **Replay reference run** and select **Original trial**. Show the failed payment check and the unavailable service span. | “A fictional payables agent tried to pay an invoice during a brief service outage. With one attempt, the invoice stayed unpaid. Breakwater links the failed check to the tool call that explains it.” |
| 0:25–1:20 | Click **Verify R5 live**. Show progress, the seed comparison, and the before-and-after traces. Trim the wait. | “We rerun the same outage with a bounded retry. The live comparison covers the baseline seed and two held-out seeds. It also checks the lost-confirmation case and routine work, where an extra payment or an unnecessary hold would be a regression.” |
| 1:20–1:50 | Open the readiness report. Show the acceptance criteria, exact seeds, and trace links. | “The report records what ran, what passed, and where to inspect the evidence. Runs and trial traces are saved in PostgreSQL, so the link opens the same result.” |
| 1:50–2:35 | Open **Review policy**, compile the reference, inspect a clause in the decision table, approve, then choose **Try a sample payment**. | “The rules come from a written finance policy. Before approval, the compiler checks the rule boundaries and handwritten expected decisions. Approval activates the rule version for this sandbox session. The sample asks for finance approval before a large payment can be released.” |
| 2:35–3:08 | Show the architecture image and the repository. Highlight the durable worker, sandbox controls, and quick-suite CI check. | “The sandbox controls make the side-effect decisions. The worker checkpoints between trials, and CI compares the quick suite with its reviewed baseline.” |
| 3:08–3:30 | Show the evaluation table and close on the demo and repo links. | “The recorded benchmark passed 198 of 198 trials, including 132 held-out trials. R5 went from zero of three to three of three. You can replay the benchmark locally without provider keys.” |

Use the numbers from the visible report when describing that live run.
The 198 and 132 totals refer to the repository benchmark. Optional hosted
model reviews have their own output. [Evaluation](../EVALUATION.md)
