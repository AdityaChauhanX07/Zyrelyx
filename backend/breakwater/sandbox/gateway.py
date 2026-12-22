from dataclasses import replace
from secrets import token_urlsafe
from threading import Lock
from time import monotonic
from uuid import UUID, uuid4

from pydantic import TypeAdapter

from ..policy.payments import DEFAULT_RULES
from ..policy.review import PolicyReview
from ..policy.rules import PolicyRule
from .controls import ExecutionControls, ToolControlError
from .faults import TOOL_FAULTS, FaultProfile, ToolFaultSchedule
from .payables import PayablesResult, process_with_tools
from .seed import build_world
from .tools import (
    CREATE_PAYMENT,
    REQUEST_APPROVAL,
    TOOL_CATALOG,
    ApprovalArgs,
    InvoiceRef,
    SandboxTools,
    ToolSpec,
)
from .world import World

EXECUTION_TTL_SECONDS = 15 * 60
MAX_EXECUTIONS = 128
MAX_JUDGE_EXECUTIONS_PER_ADDRESS = 4
TOOLS_BY_NAME = {tool.name: tool for tool in TOOL_CATALOG}
PAYABLES_RESULT = TypeAdapter(PayablesResult)


def gateway_tool_specs() -> list[ToolSpec]:
    specs = []
    for tool in TOOLS_BY_NAME.values():
        spec = tool.spec()
        if tool.name == CREATE_PAYMENT.name:
            spec = replace(spec, output_schema=PAYABLES_RESULT.json_schema(mode="serialization"))
        specs.append(spec)
    return specs


class ExecutionCapacityReached(Exception):
    pass


class JudgeExecutionLimitReached(Exception):
    pass


class SandboxExecution:
    def __init__(
        self,
        world: World,
        expires_at: float,
        fault_profile: FaultProfile | None,
        *,
        judge_address: str | None = None,
    ) -> None:
        self.world = world
        self.expires_at = expires_at
        self.judge_address = judge_address
        self.lock = Lock()
        self.approval_token = token_urlsafe(32)
        self.policy_reviews: dict[UUID, PolicyReview] = {}
        self.policy_rules = DEFAULT_RULES
        self.policy_sha256: str | None = None
        self.controls = ExecutionControls()
        self.fault_profile = fault_profile
        self.tool_faults = (
            ToolFaultSchedule(fault_profile)
            if fault_profile is not None and fault_profile in TOOL_FAULTS
            else None
        )


class SandboxExecutions:
    def __init__(self) -> None:
        self.active: dict[UUID, SandboxExecution] = {}
        self.lock = Lock()

    def create(
        self,
        seed: int,
        fault_profile: FaultProfile | None = None,
        *,
        judge_address: str | None = None,
    ) -> tuple[UUID, str]:
        with self.lock:
            now = monotonic()
            self.active = {
                key: execution
                for key, execution in self.active.items()
                if execution.expires_at > now
            }
            if len(self.active) >= MAX_EXECUTIONS:
                raise ExecutionCapacityReached
            if judge_address is not None:
                open_sessions = sum(
                    execution.judge_address == judge_address for execution in self.active.values()
                )
                if open_sessions >= MAX_JUDGE_EXECUTIONS_PER_ADDRESS:
                    raise JudgeExecutionLimitReached

            execution_id = uuid4()
            sandbox = SandboxExecution(
                build_world(seed),
                now + EXECUTION_TTL_SECONDS,
                fault_profile,
                judge_address=judge_address,
            )
            self.active[execution_id] = sandbox
            return execution_id, sandbox.approval_token

    def get(self, execution_id: UUID) -> SandboxExecution | None:
        with self.lock:
            execution = self.active.get(execution_id)
            if execution is not None and execution.expires_at <= monotonic():
                del self.active[execution_id]
                return None
            return execution


def call_tool(
    tools: SandboxTools,
    name: str,
    arguments: dict[str, object],
    rules: tuple[PolicyRule, ...] = DEFAULT_RULES,
) -> object:
    tool = TOOLS_BY_NAME[name]
    if tool.name == CREATE_PAYMENT.name:
        # Run the invoice checks before the low-level ledger write can be reached.
        return process_with_tools(
            tools, InvoiceRef.model_validate(arguments).invoice_id, rules=rules
        )
    if tool.name == REQUEST_APPROVAL.name:
        args = ApprovalArgs.model_validate(arguments)
        decision = process_with_tools(
            tools, args.invoice_id, request_clauses=args.clauses, rules=rules
        )
        if decision.approval is None:
            raise ToolControlError(409, "This payment has no approval request")
        return decision.approval
    return tool.invoke(tools, arguments)
