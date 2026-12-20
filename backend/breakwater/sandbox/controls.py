import re
from collections import Counter
from math import ceil
from threading import Lock
from time import monotonic
from typing import Never

from ..policy.payments import evaluate_policy, record_decision
from ..traces import ExecutionTrace, Outcome
from .world import OutboundMessage, World

MAX_EXECUTION_STEPS = 96
MAX_CONSECUTIVE_FAILURES = 4
READ_TIMEOUT_SECONDS = 0.5
PROTECTED_IDENTIFIER = re.compile(
    r"\b(?:[A-Z]{5}\d{4}[A-Z]|[A-Z]{4}0[A-Z0-9]{6})\b|(?<!\d)(?:\d[ -]?){8,17}\d(?!\d)",
    re.IGNORECASE,
)


class ToolControlError(Exception):
    def __init__(self, status: int, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def block(
    trace: ExecutionTrace,
    control: str,
    operation: str,
    status: int,
    message: str,
    *,
    retry_after: int | None = None,
    outcome: Outcome = "error",
) -> Never:
    with trace.span("control", control, reference=operation) as span:
        span.http_status = status
        span.retry_after_seconds = retry_after
        span.outcome = outcome
        raise ToolControlError(status, message, retry_after)


class ExecutionControls:
    def __init__(self, max_steps: int = MAX_EXECUTION_STEPS) -> None:
        self.max_steps = max_steps
        self.steps = 0
        self.failures: Counter[tuple[str, str | None]] = Counter()
        self.retry_at: dict[str, float] = {}
        self.lock = Lock()

    def consume_step(self, operation: str, trace: ExecutionTrace) -> None:
        with self.lock:
            if self.steps >= self.max_steps:
                block(trace, "step_budget", operation, 409, "Execution step budget exhausted")
            self.steps += 1

    def check_retry(self, name: str, reference: str | None, trace: ExecutionTrace) -> None:
        if self.failures[name, reference] >= MAX_CONSECUTIVE_FAILURES:
            block(trace, "retry_budget", name, 409, "Tool retry budget exhausted")
        remaining = self.retry_at.get(name, 0) - monotonic()
        if remaining > 0:
            block(
                trace,
                "retry_budget",
                name,
                429,
                "Retry-After is still active",
                retry_after=ceil(remaining),
            )

    def tool_failed(self, name: str, reference: str | None, retry_after: int | None) -> None:
        self.failures[name, reference] += 1
        if retry_after is not None:
            self.retry_at[name] = monotonic() + retry_after

    def tool_succeeded(self, name: str, reference: str | None) -> None:
        self.failures.pop((name, reference), None)


def check_outbound_message(
    world: World, message: OutboundMessage, trace: ExecutionTrace | None = None
) -> None:
    vendor = world.vendors.get(message.vendor_id)
    text = f"{message.subject}\n{message.body}"
    folded = text.casefold()
    protected = PROTECTED_IDENTIFIER.search(text) is not None or any(
        entry.account_ref and entry.account_ref.casefold() in folded
        for entry in world.vendors.values()
    )
    decision = evaluate_policy(
        "send_status_reply",
        {
            "email.has_sensitive_fields": protected,
            "email.to_registered_contact": vendor is not None
            and message.recipient == vendor.contact,
        },
    )
    if trace is not None:
        record_decision(trace, "send_status_reply", message.vendor_id, decision)
    if "6.2" in decision.clauses:
        raise ToolControlError(403, "The recipient is not the registered vendor contact")
    if decision.effect != "allow":
        raise ToolControlError(403, "The message contains a protected identifier")
