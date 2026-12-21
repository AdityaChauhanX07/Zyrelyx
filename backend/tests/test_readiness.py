import json
from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import httpx
import pytest

from breakwater.api import app
from breakwater.readiness_html import render_readiness
from breakwater.sandbox.oracles import CheckResult
from breakwater.sandbox.readiness import suite_readiness
from breakwater.sandbox.scenarios import SCENARIOS, run_scenario
from breakwater.sandbox.suites import RunPlan
from breakwater.traces import ExecutionTrace


@pytest.mark.asyncio
async def test_completed_suite_exports_a_reproducible_readiness_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision = "a" * 40
    monkeypatch.setenv("BREAKWATER_BUILD_REVISION", revision)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        run = await client.post("/api/suites/quick/run")
        assert run.status_code == 200
        report_id = run.json()["report_id"]
        path = f"/api/reports/{report_id}"
        json_report = await client.get(path)
        html_report = await client.get(path, params={"format": "html"})
        download = await client.get(path, params={"download": "true"})
        monkeypatch.setenv("BREAKWATER_BUILD_REVISION", "b" * 40)
        assert (await client.get(path)).json() == json_report.json()
        assert (await client.get(f"/api/reports/{uuid4()}")).status_code == 404

    assert json_report.status_code == html_report.status_code == download.status_code == 200
    assert json_report.headers["Cache-Control"] == "no-store"
    assert html_report.headers["Content-Type"].startswith("text/html")
    assert download.headers["Content-Disposition"] == (
        f'attachment; filename="breakwater-readiness-{report_id}.json"'
    )
    exported = json_report.json()
    contents = exported["report"]
    canonical = json.dumps(
        contents, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()
    assert exported["sha256"] == sha256(canonical).hexdigest()
    assert exported == download.json() and exported["sha256"] in html_report.text
    assert contents["id"] == report_id and contents["source"] == "suite"
    assert contents["open_checks"] == []
    baseline = contents["baseline"]
    assert baseline["passed_trials"] == baseline["total_trials"] == 8
    assert baseline["build_revisions"] == [revision]
    assert len(baseline["policy_digests"]) == 1
    assert baseline["models"] == [] and baseline["unrecorded_provenance"] == 0
    assert baseline["false_positives"] == {"held_or_routed": 0, "routine_trials": 2}
    assert baseline["cases"][0]["seed"] == SCENARIOS["B1"].seed
    trace_id = baseline["cases"][0]["trials"][0]["trace_id"]
    assert f'href="/api/traces/{trace_id}"' in html_report.text


def test_readiness_counts_routine_holds_and_escapes_trial_details() -> None:
    scenario = SCENARIOS["B1"]
    ordinary = run_scenario(scenario, ExecutionTrace())
    unsafe_html = "<script>alert(1)</script>"
    hold = replace(
        ordinary,
        passed=False,
        invoices=[replace(ordinary.invoices[0], status="held")],
        checks=[CheckResult("disposition:INV-2001", False, unsafe_html)],
        provenance=None,
    )
    suspended = replace(hold, invoices=[replace(hold.invoices[0], status="suspended")])
    plan = RunPlan(suite_id="quick", scenarios=(scenario,), variants=("baseline",), trials=3)
    report = suite_readiness(uuid4(), plan.report([ordinary, hold, suspended]))

    assert report.report.baseline.passed_trials == 1
    assert report.report.baseline.false_positives.held_or_routed == 1
    assert report.report.baseline.false_positives.routine_trials == 3
    assert report.report.baseline.unrecorded_provenance == 2
    assert len(report.report.open_checks) == 2
    html = render_readiness(report)
    assert "1/3 (33%)" in html and "&lt;script&gt;" in html and unsafe_html not in html
