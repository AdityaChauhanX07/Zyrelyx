from html import escape

from .sandbox.readiness import ReadinessReport, RunSummary
from .sandbox.suites import ScenarioTrials

STYLES = """
  :root { font-family: system-ui, sans-serif; color: #172f2b; background: #f3f5f1; }
  * { box-sizing: border-box; }
  body { max-width: 68rem; margin: auto; padding: 2rem clamp(1rem, 4vw, 2.5rem) 3rem; }
  h1 { margin: .25rem 0; font-size: clamp(1.75rem, 6vw, 2.6rem); letter-spacing: -.04em; }
  h2 { margin: 0 0 .65rem; font-size: 1.2rem; }
  h3 { margin: 1rem 0 .45rem; font-size: .95rem; }
  p { margin: .45rem 0; }
  header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: end; gap: 1rem; }
  a { color: #07564b; }
  a:focus-visible, .scroll:focus-visible { outline: 2px solid #13796b; outline-offset: 3px; }
  header a { padding: .65rem .9rem; border: 1px solid #b5cbbd; border-radius: .4rem; background: #fffefa; }
  section { margin-top: 1rem; padding: clamp(1rem, 3vw, 1.45rem); background: #fffefa; border: 1px solid #d4dfd8; border-radius: .75rem; }
  .overview { display: grid; gap: 1rem; grid-template-columns: repeat(auto-fit, minmax(min(100%, 22rem), 1fr)); }
  .subtle, dt { color: #4f665e; font-size: .85rem; }
  .score { margin: .35rem 0 .7rem; font-size: 1.35rem; font-weight: 700; }
  dl { display: grid; gap: .55rem; margin-bottom: 0; }
  dd { margin: .18rem 0 0; overflow-wrap: anywhere; }
  code { font-size: .85em; overflow-wrap: anywhere; }
  .scroll { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; text-align: left; font-size: .89rem; }
  .scenarios { min-width: 28rem; }
  th, td { padding: .6rem .65rem; border-bottom: 1px solid #d4dfd8; vertical-align: top; }
  thead th { background: #edf3ed; }
  tbody th { font-weight: 600; }
  .traces { display: flex; flex-wrap: wrap; gap: .4rem; margin-top: .25rem; font-size: .8rem; }
  li { padding-block: .3rem; overflow-wrap: anywhere; }
"""


def ratio(passed: int, total: int) -> str:
    return f"{passed}/{total} ({passed / total:.0%})" if total else "Unavailable"


def provenance(summary: RunSummary) -> str:
    revisions = ", ".join(
        f"<code>{escape(revision)}</code>" for revision in summary.build_revisions
    )
    if summary.unversioned_trials:
        revisions += (
            ", " if revisions else ""
        ) + f"{summary.unversioned_trials} trials without a build revision"
    policies = "<br>".join(f"<code>{escape(digest)}</code>" for digest in summary.policy_digests)
    models = ", ".join(
        f"{escape(version.provider)} / {escape(version.model)}" for version in summary.models
    )
    if summary.unrecorded_provenance:
        models += (
            ", " if models else ""
        ) + f"Metadata unavailable for {summary.unrecorded_provenance} trials"
    return f"""<dl>
      <div><dt>Build revision</dt><dd>{revisions or "Unavailable"}</dd></div>
      <div><dt>Policy SHA-256</dt><dd>{policies or "Unavailable"}</dd></div>
      <div><dt>Model providers and versions</dt><dd>{models or "Deterministic runner · zero model calls"}</dd></div>
    </dl>"""


def overview(title: str, summary: RunSummary) -> str:
    families = "".join(
        f'<tr><th scope="row">{escape(row.family)}</th><td>{ratio(row.passed, row.total)}</td></tr>'
        for row in summary.families
    )
    rate = summary.false_positives
    return f"""<section>
      <h2>{title}</h2>
      <p class="score">{ratio(summary.passed_trials, summary.total_trials)} trials passed</p>
      <table aria-label="Pass rate by family">
        <thead><tr><th scope="col">Family</th><th scope="col">Passed</th></tr></thead>
        <tbody>{families}</tbody>
      </table>
      <p>False positives on routine trials <strong>{ratio(rate.held_or_routed, rate.routine_trials)}</strong></p>
      {provenance(summary)}
    </section>"""


def trial_cell(case: ScenarioTrials) -> str:
    traces = "".join(
        f'<a href="/api/traces/{trial.trace_id}">Trace {index}</a>'
        for index, trial in enumerate(case.trials, start=1)
    )
    return (
        f'<td>{case.passed_trials}/{len(case.trials)} passed<div class="traces">{traces}</div></td>'
    )


def scenario_table(baseline: RunSummary, candidate: RunSummary | None) -> str:
    rows = []
    matching = (
        zip(baseline.cases, candidate.cases, strict=True)
        if candidate
        else ((case, None) for case in baseline.cases)
    )
    for before, after in matching:
        rows.append(
            f'<tr><th scope="row">{escape(before.scenario_id)}</th>'
            f"<td>{escape(before.variant)}</td><td>{before.seed}</td>"
            f"{trial_cell(before)}{trial_cell(after) if after else ''}</tr>"
        )
    before_label = "Before" if candidate else "Outcome"
    after_header = '<th scope="col">With proposal</th>' if candidate else ""
    return f"""<section>
      <h2 id="seeds">Scenario seeds and traces</h2>
      <div class="scroll" role="region" aria-labelledby="seeds" tabindex="0">
        <table class="scenarios">
          <thead><tr><th scope="col">Scenario</th><th scope="col">Variant</th><th scope="col">Seed</th>
          <th scope="col">{before_label}</th>{after_header}</tr></thead>
          <tbody>{"".join(rows)}</tbody>
        </table>
      </div>
    </section>"""


def render_readiness(envelope: ReadinessReport) -> str:
    report = envelope.report
    title = (
        "Shadow verification"
        if report.source == "shadow"
        else f"{escape(report.suite_id.title())} suite"
    )
    trial_label = "trial" if report.trials_per_seed == 1 else "trials"
    metadata = f"{title} · {report.trials_per_seed} {trial_label} per seed"
    if report.coverage_seed is not None:
        metadata += f" · Coverage seed {report.coverage_seed}"
    comparison = ""
    if report.candidate is not None:
        comparison = overview("With proposal", report.candidate)
    criteria = ""
    if report.criteria:
        verdict = "Verified" if report.accepted else "Verification blocked"
        decision_checks = "".join(f"<li>{escape(check.detail)}</li>" for check in report.criteria)
        criteria = f"""<section><h2>{verdict}</h2>
          <p><a href="/api/traces/{report.source_trace_id}">Original failure trace</a></p>
          <ul>{decision_checks}</ul>
        </section>"""
    findings = "".join(
        f'<li><a href="/api/traces/{item.trace_id}">{escape(item.scenario_id)} · {item.seed}</a> '
        f"<strong>{escape(item.check.replace('_', ' '))}</strong><p>{escape(item.detail)}</p></li>"
        for item in report.open_checks
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Readiness report · Breakwater</title><style>{STYLES}</style></head>
<body>
  <header>
    <div><p class="subtle">Breakwater</p><h1>Readiness report</h1><p>{metadata}</p></div>
    <a href="?download=true">Download JSON</a>
  </header>
  <main>
    {criteria}
    <div class="overview">{overview("Before" if comparison else "Suite results", report.baseline)}{comparison}</div>
    {scenario_table(report.baseline, report.candidate)}
    <section><h2>Open checks</h2>{f"<ul>{findings}</ul>" if findings else "<p>All assessed checks passed.</p>"}</section>
    <section><h2>Report SHA-256</h2><p><code>{escape(envelope.sha256)}</code></p>
    <p><a href="/api/policies/reference">Kestrel policy source</a></p></section>
  </main>
</body></html>"""
