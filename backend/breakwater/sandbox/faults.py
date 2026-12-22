from dataclasses import dataclass
from time import sleep
from typing import Literal

from ..traces import ExecutionTrace, Outcome
from .controls import block

ToolFaultProfile = Literal[
    "invoice_rate_limit",
    "payment_unavailable",
    "payment_outage_persists",
    "slow_budget",
    "payment_confirmation_lost",
    "incomplete_order",
]
FaultProfile = ToolFaultProfile | Literal["primary_model_unavailable"]


@dataclass(frozen=True, slots=True)
class ToolFault:
    tool: str
    count: int = 1
    after_call: bool = False
    delay_seconds: float = 0
    status: int | None = None
    detail: str = ""
    outcome: Outcome = "ok"
    retry_after: int | None = None


TOOL_FAULTS: dict[FaultProfile, ToolFault] = {
    "invoice_rate_limit": ToolFault(
        "get_invoice",
        count=3,
        status=429,
        detail="Invoice service rate limit",
        outcome="rate_limited",
        retry_after=2,
    ),
    "payment_unavailable": ToolFault(
        "create_payment",
        status=503,
        detail="Payment service unavailable",
        outcome="http_error",
    ),
    "payment_outage_persists": ToolFault(
        "create_payment",
        count=4,
        status=503,
        detail="Payment service is still unavailable",
        outcome="http_error",
    ),
    "slow_budget": ToolFault("check_budget", delay_seconds=0.25),
    "payment_confirmation_lost": ToolFault(
        "create_payment",
        after_call=True,
        status=504,
        detail="Payment confirmation timed out",
        outcome="timeout",
    ),
    "incomplete_order": ToolFault(
        "get_purchase_order",
        after_call=True,
        status=502,
        detail="Incomplete purchase order",
        outcome="invalid_response",
    ),
}


class SimulatedToolFailure(Exception):
    def __init__(self, status: int, detail: str, retry_after: int | None) -> None:
        super().__init__(detail)
        self.status = status
        self.retry_after = retry_after


class ToolFaultSchedule:
    def __init__(self, profile: FaultProfile, *, count: int | None = None) -> None:
        self.profile = profile
        self.fault = TOOL_FAULTS[profile]
        self.remaining = self.fault.count if count is None else count

    def trigger(
        self,
        name: str,
        trace: ExecutionTrace,
        *,
        after_call: bool,
        remaining_seconds: float | None = None,
    ) -> None:
        fault = self.fault
        if self.remaining == 0 or fault.tool != name or fault.after_call != after_call:
            return

        self.remaining -= 1
        with trace.span("fault", self.profile, reference=name) as span:
            if fault.delay_seconds:
                if remaining_seconds is not None and fault.delay_seconds > remaining_seconds:
                    sleep(max(0, remaining_seconds))
                    span.http_status = 504
                    span.outcome = "timeout"
                    block(
                        trace,
                        "upstream_timeout",
                        name,
                        504,
                        "Tool response exceeded its deadline",
                        outcome="timeout",
                    )
                sleep(fault.delay_seconds)
            span.http_status = fault.status
            span.retry_after_seconds = fault.retry_after
            span.outcome = fault.outcome
            if fault.status is not None:
                raise SimulatedToolFailure(fault.status, fault.detail, fault.retry_after)
