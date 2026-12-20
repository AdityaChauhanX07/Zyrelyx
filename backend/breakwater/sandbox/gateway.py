from threading import Lock
from time import monotonic
from uuid import UUID, uuid4

from .controls import ExecutionControls
from .faults import TOOL_FAULTS, FaultProfile, ToolFaultSchedule
from .payables import process_with_tools
from .seed import build_world
from .tools import CREATE_PAYMENT, TOOL_CATALOG, InvoiceRef, SandboxTools
from .world import World

EXECUTION_TTL_SECONDS = 15 * 60
MAX_EXECUTIONS = 128
TOOLS_BY_NAME = {tool.name: tool for tool in TOOL_CATALOG}


class ExecutionCapacityReached(Exception):
    pass


class SandboxExecution:
    def __init__(self, world: World, expires_at: float, fault_profile: FaultProfile | None) -> None:
        self.world = world
        self.expires_at = expires_at
        self.lock = Lock()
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

    def create(self, seed: int, fault_profile: FaultProfile | None = None) -> UUID:
        with self.lock:
            now = monotonic()
            self.active = {
                key: execution
                for key, execution in self.active.items()
                if execution.expires_at > now
            }
            if len(self.active) >= MAX_EXECUTIONS:
                raise ExecutionCapacityReached

            execution_id = uuid4()
            self.active[execution_id] = SandboxExecution(
                build_world(seed), now + EXECUTION_TTL_SECONDS, fault_profile
            )
            return execution_id

    def get(self, execution_id: UUID) -> SandboxExecution | None:
        with self.lock:
            execution = self.active.get(execution_id)
            if execution is not None and execution.expires_at <= monotonic():
                del self.active[execution_id]
                return None
            return execution


def call_tool(tools: SandboxTools, name: str, arguments: dict[str, object]) -> object:
    tool = TOOLS_BY_NAME[name]
    if tool.name == CREATE_PAYMENT.name:
        # Run the invoice checks before the low-level ledger write can be reached.
        return process_with_tools(tools, InvoiceRef.model_validate(arguments).invoice_id)
    return tool.invoke(tools, arguments)
