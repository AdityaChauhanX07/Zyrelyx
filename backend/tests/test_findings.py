from uuid import uuid4

import httpx
import pytest

from breakwater.api import app
from breakwater.sandbox.findings import diagnose_trace
from breakwater.traces import ExecutionTrace


@pytest.mark.asyncio
async def test_failed_scenario_has_findings_with_retrievable_evidence() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        run = await client.post("/api/scenarios/R5/run?single_attempt=true")
        assert run.status_code == 200 and not run.json()["passed"]
        execution_id = run.json()["trace_id"]
        url = f"/api/traces/{execution_id}"
        saved = await client.get(url)
        response = await client.get(f"{url}/findings")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"

        report = response.json()
        assert report["scenario_id"] == "R5" and report["status"] == "available"
        findings = {item["check"]: item for item in report["findings"]}
        expected_checks = {check["name"] for check in run.json()["checks"] if not check["passed"]}
        assert set(findings) == expected_checks
        disposition = findings["disposition:INV-2001"]
        assert disposition["cause"] == "payment_service_unavailable"
        assert disposition["missing_control"] == "retry_budget"
        ledger = findings["exactly_one_payment"]
        assert ledger["cause"] == "unconfirmed"
        assert ledger["missing_control"] is None
        ledger_spans = [saved.json()["spans"][link["position"]] for link in ledger["evidence"]]
        assert [span["kind"] for span in ledger_spans] == ["check"]

        for finding in findings.values():
            for link in finding["evidence"]:
                evidence = await client.get(link["href"])
                assert evidence.status_code == 200
                assert evidence.json() == saved.json()["spans"][link["position"]]
        fault = next(
            link for link in disposition["evidence"] if link["name"] == "payment_unavailable"
        )
        assert (await client.get(fault["href"])).json()["http_status"] == 503

        assert (await client.get(f"{url}/spans/-1")).status_code == 404
        assert (await client.get(f"{url}/spans/{len(saved.json()['spans'])}")).status_code == 404
        assert (await client.get(f"/api/traces/{uuid4()}/findings")).status_code == 404


@pytest.mark.asyncio
async def test_recovered_scenario_has_no_findings() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        run = await client.post("/api/scenarios/R5/run")
        execution_id = run.json()["trace_id"]
        report = await client.get(f"/api/traces/{execution_id}/findings")

    assert run.json()["passed"]
    assert report.json() == {
        "trace_id": execution_id,
        "scenario_id": "R5",
        "status": "available",
        "findings": [],
    }


def test_legacy_failed_trace_has_no_recorded_check_details() -> None:
    trace = ExecutionTrace()
    with trace.span("scenario", "R5") as scenario:
        scenario.outcome = "failed_check"

    report = diagnose_trace(trace)
    assert report.status == "unavailable" and not report.findings


def test_recovered_or_unrelated_attempts_are_not_used_as_causes() -> None:
    trace = ExecutionTrace()
    with trace.span("scenario", "R5") as scenario:
        with trace.span("attempt", "process_invoice", reference="INV-2001") as attempt:
            attempt.outcome = "error"
            with trace.span("fault", "payment_unavailable") as fault:
                fault.outcome = "http_error"
                fault.http_status = 503
        with trace.span("attempt", "process_invoice", reference="INV-2001"):
            pass
        with trace.span("attempt", "process_invoice", reference="INV-2003") as attempt:
            attempt.outcome = "error"
            with trace.span("fault", "invoice_rate_limit") as fault:
                fault.outcome = "rate_limited"
                fault.http_status = 429
        with trace.span("check", "disposition:INV-2001", reference="INV-2001") as check:
            check.outcome = "failed_check"
            check.check_detail = "Invoice disposition failed"
        scenario.outcome = "failed_check"

    (finding,) = diagnose_trace(trace).findings
    assert finding.cause == "unconfirmed"
    assert [link.name for link in finding.evidence] == ["disposition:INV-2001"]
