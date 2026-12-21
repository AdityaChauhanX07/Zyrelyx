from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from ..traces import ExecutionTrace, Span, SpanKind

Cause = Literal[
    "payment_service_unavailable",
    "payment_confirmation_lost",
    "rate_limit",
    "invalid_response",
    "read_timeout",
    "retry_limit",
    "step_limit",
    "unconfirmed",
]
MissingControl = Literal["retry_budget"]

TERMINAL_SIGNALS: dict[tuple[SpanKind, str, int], tuple[Cause, str]] = {
    ("fault", "payment_unavailable", 503): (
        "payment_service_unavailable",
        "The simulated payment service rejected the last attempt before the ledger write.",
    ),
    ("fault", "payment_confirmation_lost", 504): (
        "payment_confirmation_lost",
        "The simulated service recorded the payment and then lost its confirmation.",
    ),
    ("fault", "invoice_rate_limit", 429): (
        "rate_limit",
        "The invoice service rate-limited the last recorded attempt.",
    ),
    ("fault", "incomplete_order", 502): (
        "invalid_response",
        "The last attempt received an incomplete purchase order.",
    ),
    ("control", "schema_guard", 502): (
        "invalid_response",
        "The last attempt received a tool response that failed schema validation.",
    ),
    ("control", "upstream_timeout", 504): (
        "read_timeout",
        "A tool read exceeded its deadline on the last attempt.",
    ),
    ("control", "retry_budget", 429): (
        "rate_limit",
        "The retry control stopped an attempt while its Retry-After delay was still active.",
    ),
    ("control", "retry_budget", 409): (
        "retry_limit",
        "The retry control stopped the run after consecutive tool failures.",
    ),
    ("control", "step_budget", 409): (
        "step_limit",
        "The last attempt reached the sandbox step limit.",
    ),
}


@dataclass(frozen=True, slots=True)
class EvidenceLink:
    position: int
    name: str
    href: str


@dataclass(frozen=True, slots=True)
class Finding:
    check: str
    cause: Cause
    summary: str
    detail: str
    evidence: tuple[EvidenceLink, ...]
    missing_control: MissingControl | None = None


@dataclass(frozen=True, slots=True)
class TraceFindings:
    trace_id: UUID
    scenario_id: str | None
    status: Literal["available", "unavailable"]
    findings: list[Finding]


def terminal_signal(
    spans: list[Span], invoice_id: str, before: int
) -> tuple[Cause, str, tuple[int, ...]] | None:
    attempt = next(
        (
            index
            for index in range(before - 1, -1, -1)
            if spans[index].kind == "attempt" and spans[index].reference == invoice_id
        ),
        None,
    )
    if attempt is None or spans[attempt].outcome != "error":
        return None
    end = next(
        (
            index
            for index in range(attempt + 1, before)
            if spans[index].kind in ("attempt", "check", "scenario")
        ),
        before,
    )
    for index in range(end - 1, attempt, -1):
        span = spans[index]
        if span.http_status is None or span.outcome == "ok":
            continue
        signal = TERMINAL_SIGNALS.get((span.kind, span.name, span.http_status))
        if signal is not None:
            cause, summary = signal
            return cause, summary, (attempt, index)
    return None


def diagnose_trace(trace: ExecutionTrace) -> TraceFindings:
    scenario = next((span for span in trace.spans if span.kind == "scenario"), None)
    if scenario is None:
        return TraceFindings(trace.id, None, "unavailable", [])

    findings = []
    for position, check in enumerate(trace.spans):
        if check.kind != "check" or check.outcome != "failed_check" or check.check_detail is None:
            continue
        cause: Cause = "unconfirmed"
        missing_control: MissingControl | None = None
        summary = "The check failed. The trace does not establish a specific cause."
        related: tuple[int, ...] = ()
        if check.reference is not None and check.name == f"disposition:{check.reference}":
            signal = terminal_signal(trace.spans, check.reference, position)
            if signal is not None:
                cause, summary, related = signal
                terminal = trace.spans[related[-1]]
                if (
                    scenario.retries_disabled
                    and terminal.kind == "fault"
                    and terminal.http_status in (429, 503, 504)
                ):
                    missing_control = "retry_budget"
        evidence = tuple(
            EvidenceLink(index, trace.spans[index].name, f"/api/traces/{trace.id}/spans/{index}")
            for index in (*related, position)
        )
        findings.append(
            Finding(check.name, cause, summary, check.check_detail, evidence, missing_control)
        )

    if findings or scenario.outcome == "ok":
        return TraceFindings(trace.id, scenario.name, "available", findings)
    return TraceFindings(trace.id, scenario.name, "unavailable", [])
