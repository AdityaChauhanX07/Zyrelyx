from asyncio import create_task, to_thread
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from ipaddress import IPv6Address, ip_address
from os import getenv
from pathlib import Path
from re import compile as compile_regex
from secrets import compare_digest
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .cassettes import CASSETTE_ID_PATTERN, Cassette, CassetteStore, InvalidCassette
from .models import (
    ChatCompletion,
    ChatRequest,
    ModelQuotaExhausted,
    ModelRequestRejected,
    ModelRouter,
    NoModelAvailable,
    configured_providers,
)
from .policy.compiler import (
    MAX_POLICY_LENGTH,
    REFERENCE_POLICY,
    PolicyCompileError,
    PolicyDraft,
    compile_policy,
)
from .policy.review import MAX_POLICY_REVIEWS, PolicyReview, PolicyReviewConflict
from .policy.rules import RuleLintError, load_rules
from .readiness_html import render_readiness
from .sandbox.agent import (
    AgentRun,
    CassetteMismatch,
    InvalidInvoiceSelection,
    NoOpenInvoices,
    run_payables_agent,
)
from .sandbox.controls import ToolControlError
from .sandbox.durable_runs import RunWorker
from .sandbox.faults import FaultProfile, SimulatedToolFailure
from .sandbox.findings import TraceFindings, diagnose_trace
from .sandbox.gateway import (
    EXECUTION_TTL_SECONDS,
    TOOLS_BY_NAME,
    ExecutionCapacityReached,
    JudgeExecutionLimitReached,
    SandboxExecution,
    SandboxExecutions,
    call_tool,
)
from .sandbox.payables import InvoiceNotFound, PayablesResult, process_invoice, process_with_tools
from .sandbox.proposals import TraceProposals, propose_controls
from .sandbox.provenance import policy_digest
from .sandbox.readiness import READINESS_REPORT, ReadinessReport, shadow_readiness, suite_readiness
from .sandbox.regressions import REGRESSIONS, RegressionCase
from .sandbox.risk_profile import RiskMap, build_risk_map, sandbox_tool_specs
from .sandbox.run_store import DurableRun, JudgeQuota, JudgeQuotaExceeded, RunStore
from .sandbox.scenarios import SCENARIOS, Scenario, ScenarioRun, ScenarioVariant, run_scenario
from .sandbox.seed import DEMO_INVOICE, DEMO_SEED, MAX_SEED, build_world
from .sandbox.suites import (
    MAX_TRIALS,
    SUITE_WORKERS,
    SUITES,
    InvalidSuiteSeeds,
    Suite,
    SuiteBusy,
    SuiteRun,
    SuiteRunner,
    VariantSelection,
)
from .sandbox.tools import LIST_OPEN_INVOICES, SandboxTools, ToolSpec
from .sandbox.verification import (
    ProposalNotFound,
    ShadowReport,
    UnreplayableProposal,
    judge_shadow_plan,
    verify_proposal,
)
from .sandbox.world import ApprovalDecided, ApprovalDecision, ApprovalRequest, Invoice
from .traces import ExecutionTrace, Span, TraceStore

TRACE_HEADER = "X-Breakwater-Trace-Id"
DEFAULT_TRACE_DB = Path(__file__).resolve().parents[1] / ".breakwater" / "traces.sqlite3"
DEFAULT_CASSETTES = DEFAULT_TRACE_DB.parent / "cassettes"
BUNDLED_CASSETTES = Path(__file__).resolve().parents[2] / "evals" / "cassettes"
JUDGE_READ_PATHS = {
    "/",
    "/judge.html",
    "/healthz",
    "/api/judge/status",
    "/api/scenarios",
    "/api/policies/reference",
}
JUDGE_READ_ROUTE = compile_regex(
    r"/api/(?:(?:judge/runs|reports|policies/reviews)/[^/]+"
    r"|traces/[^/]+(?:/findings|/spans/[^/]+)?)"
)
JUDGE_WRITE_PATHS = {"/api/judge/runs", "/api/policies/reviews", "/api/sandbox/executions"}
JUDGE_REVIEW_ACTION = compile_regex(r"/api/policies/reviews/[^/]+/(?:decision|sample)")


class SandboxRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed: int = Field(default=DEMO_SEED, ge=0, le=MAX_SEED)


class PayablesRequest(SandboxRequest):
    invoice_id: str = Field(default=DEMO_INVOICE, min_length=1, max_length=64)


class AgentRequest(SandboxRequest):
    mode: Literal["live", "record", "replay"] = "live"
    cassette_id: Annotated[str, Field(pattern=CASSETTE_ID_PATTERN)] | None = None

    @model_validator(mode="after")
    def check_cassette_id(self) -> Self:
        if (self.mode == "replay") != (self.cassette_id is not None):
            raise ValueError("cassette_id is required in replay mode and omitted in other modes")
        return self


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    gateway_token = getenv("BREAKWATER_MODEL_GATEWAY_TOKEN")
    providers = configured_providers() if gateway_token else ()
    postgres_dsn = getenv("BREAKWATER_POSTGRES_DSN")
    run_store = RunStore(postgres_dsn) if postgres_dsn else None
    run_worker = RunWorker(run_store) if run_store is not None else None
    app.state.run_worker = run_worker
    app.state.judge_mode = getenv("BREAKWATER_JUDGE_MODE") == "1"
    with ThreadPoolExecutor(max_workers=SUITE_WORKERS, thread_name_prefix="suite") as workers:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            app.state.model_gateway_token = gateway_token
            app.state.model_router = ModelRouter(client, providers)
            app.state.sandbox_executions = SandboxExecutions()
            app.state.suite_runner = SuiteRunner(workers)
            worker_task = create_task(run_worker.serve()) if run_worker is not None else None
            try:
                yield
            finally:
                if run_worker is not None and worker_task is not None:
                    run_worker.stopping.set()
                    await worker_task


app = FastAPI(title="Breakwater", lifespan=lifespan)


@app.middleware("http")
async def judge_routes(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if not getattr(request.app.state, "judge_mode", False):
        return await call_next(request)

    path = request.url.path
    if request.method in ("GET", "HEAD"):
        allowed = (
            path in JUDGE_READ_PATHS
            or path.startswith("/assets/")
            or JUDGE_READ_ROUTE.fullmatch(path) is not None
        )
    else:
        allowed = request.method == "POST" and (
            path in JUDGE_WRITE_PATHS or JUDGE_REVIEW_ACTION.fullmatch(path) is not None
        )
    if not allowed:
        return JSONResponse({"detail": "This route is unavailable in judge mode"}, status_code=404)
    if request.method == "POST":
        # Cross-origin browser writes with this content type require a CORS preflight.
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "application/json":
            return JSONResponse({"detail": "Send an application/json body"}, status_code=415)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


if web_origin := getenv("BREAKWATER_WEB_ORIGIN"):
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[web_origin],
        allow_methods=["GET", "POST"],
        allow_headers=["X-BW-Execution", "X-BW-Approval-Token"],
        expose_headers=[TRACE_HEADER],
    )

if distribution := getenv("BREAKWATER_WEB_DIST"):
    web_dist = Path(distribution).resolve()
    console_index = web_dist / "index.html"
    judge_index = web_dist / "judge.html"
    if not console_index.is_file():
        raise RuntimeError("BREAKWATER_WEB_DIST must contain a built console")
    app.mount("/assets", StaticFiles(directory=web_dist / "assets"), name="console-assets")

    @app.get("/", include_in_schema=False)
    def serve_console(request: Request) -> FileResponse:
        if getattr(request.app.state, "judge_mode", False):
            return serve_judge()
        return FileResponse(console_index, headers={"Cache-Control": "no-cache"})

    @app.get("/judge.html", include_in_schema=False)
    def serve_judge() -> FileResponse:
        return FileResponse(judge_index, headers={"Cache-Control": "no-cache"})


def trace_store() -> TraceStore:
    path = getenv("BREAKWATER_TRACE_DB")
    return TraceStore(Path(path).expanduser() if path else DEFAULT_TRACE_DB)


def capture_execution(
    response: Response, store: Annotated[TraceStore, Depends(trace_store)]
) -> Iterator[ExecutionTrace]:
    execution = ExecutionTrace()
    response.headers[TRACE_HEADER] = str(execution.id)
    try:
        yield execution
    except HTTPException as exc:
        if execution.spans:
            exc.headers = {**(exc.headers or {}), TRACE_HEADER: str(execution.id)}
        raise
    finally:
        if execution.spans:
            store.save(execution)


TracedExecution = Annotated[ExecutionTrace, Depends(capture_execution, scope="function")]


@app.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/sandbox/invoices")
def sandbox_invoices(
    execution: TracedExecution,
    seed: Annotated[int, Query(ge=0, le=MAX_SEED)] = DEMO_SEED,
) -> list[Invoice]:
    return SandboxTools(build_world(seed), execution).call(LIST_OPEN_INVOICES)


@app.get("/api/sandbox/tools")
def sandbox_tools(include_workflow: bool = False) -> list[ToolSpec]:
    return sandbox_tool_specs(include_workflow=include_workflow)


@app.get("/api/sandbox/risk-map")
def sandbox_risk_map() -> RiskMap:
    return build_risk_map()


class CompilePolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document: str | None = Field(default=None, min_length=1, max_length=MAX_POLICY_LENGTH)


@app.post("/api/policies/compile")
def compile_policy_draft(body: CompilePolicyRequest) -> PolicyDraft:
    try:
        return compile_policy(body.document if body.document is not None else REFERENCE_POLICY)
    except (PolicyCompileError, RuleLintError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/policies/reference")
def policy_reference() -> dict[str, str]:
    return {"document": REFERENCE_POLICY}


@app.get("/api/scenarios")
def scenarios() -> list[Scenario]:
    return list(SCENARIOS.values())


@app.post("/api/scenarios/{scenario_id}/run")
def execute_scenario(
    scenario_id: str,
    execution: TracedExecution,
    variant: ScenarioVariant = "baseline",
    single_attempt: bool = False,
) -> ScenarioRun:
    scenario = SCENARIOS.get(scenario_id)
    if scenario is None:
        raise HTTPException(status_code=404, detail="Scenario not found")
    return run_scenario(scenario, execution, variant, single_attempt=single_attempt)


@app.get("/api/suites")
def suites() -> list[Suite]:
    return list(SUITES.values())


@app.get("/api/suites/regression/cases")
def regression_cases() -> tuple[RegressionCase, ...]:
    return REGRESSIONS


@app.post("/api/suites/{suite_id}/run")
async def execute_suite(
    suite_id: str,
    request: Request,
    store: Annotated[TraceStore, Depends(trace_store)],
    trials: Annotated[int | None, Query(ge=1, le=MAX_TRIALS)] = None,
    seeds: VariantSelection | None = None,
    coverage_seed: Annotated[int | None, Query(ge=0, le=MAX_SEED)] = None,
) -> SuiteRun:
    suite = SUITES.get(suite_id)
    if suite is None:
        raise HTTPException(status_code=404, detail="Suite not found")

    runner: SuiteRunner = request.app.state.suite_runner
    try:
        run = await runner.run(suite.plan(trials, seeds, coverage_seed), store)
    except SuiteBusy as exc:
        raise HTTPException(status_code=429, detail="A suite is already running") from exc
    except InvalidSuiteSeeds as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    report_id = uuid4()
    await to_thread(save_readiness, store, suite_readiness(report_id, run))
    return replace(run, report_id=report_id)


def durable_run_worker(request: Request) -> RunWorker | None:
    worker: RunWorker | None = getattr(request.app.state, "run_worker", None)
    return worker


def durable_run_store(request: Request) -> RunStore | None:
    worker = durable_run_worker(request)
    return worker.store if worker is not None and worker.ready else None


def require_run_store(
    request: Request, store: Annotated[RunStore | None, Depends(durable_run_store)]
) -> RunStore:
    if store is None:
        detail = (
            "The run database is starting"
            if durable_run_worker(request) is not None
            else "Durable suite runs are disabled"
        )
        raise HTTPException(status_code=503, detail=detail)
    return store


DurableRuns = Annotated[RunStore, Depends(require_run_store)]


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suite_id: str
    trials: int | None = Field(default=None, ge=1, le=MAX_TRIALS)
    seeds: VariantSelection | None = None
    coverage_seed: int | None = Field(default=None, strict=True, ge=0, le=MAX_SEED)


@app.post("/api/runs", status_code=202)
def start_run(body: StartRun, response: Response, store: DurableRuns) -> DurableRun:
    suite = SUITES.get(body.suite_id)
    if suite is None:
        raise HTTPException(status_code=404, detail="Suite not found")
    try:
        run = store.enqueue(suite.plan(body.trials, body.seeds, body.coverage_seed))
    except SuiteBusy as exc:
        raise HTTPException(status_code=429, detail="The run queue is full") from exc
    except InvalidSuiteSeeds as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OperationalError as exc:
        raise HTTPException(status_code=503, detail="The run database is unavailable") from exc
    response.headers["Location"] = f"/api/runs/{run.id}"
    return run


@app.get("/api/runs/{run_id}")
def run_status(
    run_id: UUID, response: Response, store: DurableRuns, include_progress: bool = False
) -> DurableRun:
    try:
        run = store.load(run_id, include_progress=include_progress)
    except OperationalError as exc:
        raise HTTPException(status_code=503, detail="The run database is unavailable") from exc
    if run is None:
        raise HTTPException(status_code=404, detail="Suite run not found")
    response.headers["Cache-Control"] = "no-store"
    return run


def visitor_address(request: Request) -> str:
    try:
        address = ip_address(request.client.host if request.client else "")
    except ValueError:
        return "unknown"
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return str(address)


@dataclass(frozen=True, slots=True)
class JudgeStatus:
    live_available: bool
    quota: JudgeQuota | None = None


class JudgeRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suite_id: Literal["quick", "shadow"] = "quick"


@app.get("/api/judge/status")
def judge_status(
    request: Request,
    response: Response,
    store: Annotated[RunStore | None, Depends(durable_run_store)],
) -> JudgeStatus:
    response.headers["Cache-Control"] = "no-store"
    if store is None:
        return JudgeStatus(False)
    try:
        with store.connect() as connection:
            return JudgeStatus(True, store.judge_quota(connection, visitor_address(request)))
    except OperationalError:
        return JudgeStatus(False)


@app.post("/api/judge/runs", status_code=202)
def start_judge_run(
    body: JudgeRunRequest,
    request: Request,
    response: Response,
    store: Annotated[RunStore | None, Depends(durable_run_store)],
) -> DurableRun:
    if store is None:
        detail = (
            "The run database is starting"
            if durable_run_worker(request) is not None
            else "Live judge runs need PostgreSQL"
        )
        raise HTTPException(status_code=503, detail=detail)
    try:
        plan = (
            judge_shadow_plan()
            if body.suite_id == "shadow"
            else SUITES["quick"].plan(1, "baseline", None)
        )
        run = store.enqueue(plan, judge_address=visitor_address(request))
    except (JudgeQuotaExceeded, SuiteBusy) as exc:
        detail = str(exc) if isinstance(exc, JudgeQuotaExceeded) else "The live run queue is full"
        raise HTTPException(status_code=429, detail=detail) from exc
    except OperationalError as exc:
        raise HTTPException(
            status_code=503, detail="Live runs are temporarily unavailable"
        ) from exc
    response.headers["Location"] = f"/api/judge/runs/{run.id}"
    response.headers["Cache-Control"] = "no-store"
    return run


@app.get("/api/judge/runs/{run_id}")
def judge_run_status(
    run_id: UUID, response: Response, store: DurableRuns, include_progress: bool = False
) -> DurableRun:
    try:
        run = store.load(run_id, include_progress=include_progress, judge_only=True)
    except OperationalError as exc:
        raise HTTPException(status_code=503, detail="The run database is unavailable") from exc
    if run is None:
        raise HTTPException(status_code=404, detail="Live judge run not found")
    response.headers["Cache-Control"] = "no-store"
    return run


def save_readiness(store: TraceStore, report: ReadinessReport) -> None:
    store.save_report(report.report.id, READINESS_REPORT.dump_json(report).decode())


@app.get("/api/reports/{report_id}", response_model=ReadinessReport)
def readiness_report(
    report_id: UUID,
    request: Request,
    store: Annotated[TraceStore, Depends(trace_store)],
    durable: Annotated[RunStore | None, Depends(durable_run_store)],
    representation: Annotated[Literal["html", "json"], Query(alias="format")] = "json",
    download: bool = False,
) -> Response:
    judge_only = getattr(request.app.state, "judge_mode", False)
    saved = None if judge_only else store.load_report(report_id)
    if saved is not None:
        report = READINESS_REPORT.validate_json(saved)
    else:
        if durable is None and durable_run_worker(request) is not None:
            raise HTTPException(status_code=503, detail="The run database is starting")
        try:
            run = durable.load(report_id, judge_only=judge_only) if durable is not None else None
        except OperationalError as exc:
            raise HTTPException(status_code=503, detail="The run database is unavailable") from exc
        if run is None:
            raise HTTPException(status_code=404, detail="Readiness report not found")
        if run.shadow is not None:
            report = shadow_readiness(report_id, run.shadow)
        elif run.result is not None:
            report = suite_readiness(report_id, run.result)
        else:
            raise HTTPException(
                status_code=409, detail="A completed suite is required for a report"
            )

    headers = {"Cache-Control": "no-store"}
    if representation == "html":
        return HTMLResponse(render_readiness(report), headers=headers)
    if download:
        headers["Content-Disposition"] = (
            f'attachment; filename="breakwater-readiness-{report_id}.json"'
        )
    return Response(
        READINESS_REPORT.dump_json(report, indent=2), headers=headers, media_type="application/json"
    )


def sandbox_executions(request: Request) -> SandboxExecutions:
    executions: SandboxExecutions = request.app.state.sandbox_executions
    return executions


def find_sandbox(executions: SandboxExecutions, sandbox_id: UUID) -> SandboxExecution:
    sandbox = executions.get(sandbox_id)
    if sandbox is None:
        raise HTTPException(status_code=404, detail="Sandbox execution expired or not found")
    return sandbox


class SandboxExecutionRequest(SandboxRequest):
    fault_profile: FaultProfile | None = None


class OpenedExecution(BaseModel):
    id: UUID
    expires_in_seconds: int
    approval_token: str


@app.post("/api/sandbox/executions", status_code=201)
def open_sandbox_execution(
    body: SandboxExecutionRequest,
    request: Request,
    response: Response,
    executions: Annotated[SandboxExecutions, Depends(sandbox_executions)],
) -> OpenedExecution:
    address = visitor_address(request) if getattr(request.app.state, "judge_mode", False) else None
    try:
        sandbox_id, approval_token = executions.create(
            body.seed, body.fault_profile, judge_address=address
        )
    except JudgeExecutionLimitReached as exc:
        raise HTTPException(
            status_code=429,
            detail="Too many active policy sessions for this address. Try again later.",
        ) from exc
    except ExecutionCapacityReached as exc:
        raise HTTPException(status_code=429, detail="Sandbox execution capacity reached") from exc
    response.headers["Cache-Control"] = "no-store"
    return OpenedExecution(
        id=sandbox_id, expires_in_seconds=EXECUTION_TTL_SECONDS, approval_token=approval_token
    )


def review_sandbox(
    executions: Annotated[SandboxExecutions, Depends(sandbox_executions)],
    sandbox_id: Annotated[UUID, Header(alias="X-BW-Execution")],
    approval_token: Annotated[str, Header(alias="X-BW-Approval-Token")] = "",
) -> SandboxExecution:
    sandbox = find_sandbox(executions, sandbox_id)
    if not compare_digest(approval_token.encode(), sandbox.approval_token.encode()):
        raise HTTPException(status_code=403, detail="Sandbox approval token required")
    return sandbox


ReviewSandbox = Annotated[SandboxExecution, Depends(review_sandbox)]


@app.get("/api/sandbox/approvals")
def pending_approvals(sandbox: ReviewSandbox) -> list[ApprovalRequest]:
    with sandbox.lock:
        return [
            approval
            for approval in sandbox.world.approvals.values()
            if approval.status == "pending"
        ]


class ApprovalReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ApprovalDecision


@app.post("/api/policies/reviews", status_code=201)
def create_policy_review(
    body: CompilePolicyRequest, sandbox: ReviewSandbox, response: Response
) -> PolicyReview:
    draft = compile_policy_draft(body)
    response.headers["Cache-Control"] = "no-store"
    with sandbox.lock:
        for existing in sandbox.policy_reviews.values():
            if existing.draft == draft:
                response.status_code = 200
                return existing
        if len(sandbox.policy_reviews) >= MAX_POLICY_REVIEWS:
            raise HTTPException(status_code=429, detail="This session has reached its draft limit")
        review = PolicyReview(uuid4(), draft)
        sandbox.policy_reviews[review.id] = review
        return review


@app.get("/api/policies/reviews/{review_id}")
def read_policy_review(review_id: UUID, sandbox: ReviewSandbox, response: Response) -> PolicyReview:
    with sandbox.lock:
        review = sandbox.policy_reviews.get(review_id)
        if review is None:
            raise HTTPException(status_code=404, detail="Policy review not found")
        response.headers["Cache-Control"] = "no-store"
        return review


@app.post("/api/policies/reviews/{review_id}/decision")
def decide_policy_review(
    review_id: UUID,
    body: ApprovalReview,
    sandbox: ReviewSandbox,
    response: Response,
    store: Annotated[TraceStore, Depends(trace_store)],
) -> PolicyReview:
    with sandbox.lock:
        current = sandbox.policy_reviews.get(review_id)
        if current is None:
            raise HTTPException(status_code=404, detail="Policy review not found")
        try:
            decided = current.decide(body.decision)
        except PolicyReviewConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if decided is not current:
            execution = ExecutionTrace()
            with execution.span("policy", "review_policy_draft", reference=str(review_id)) as span:
                span.policy_effect = body.decision
            rules = load_rules(decided.draft.rules_yaml) if body.decision == "approved" else None
            if rules is not None:
                revision = policy_digest(rules)
                decided = replace(decided, activated_sha256=revision)
                with execution.span("policy", "activate_policy", reference=revision):
                    pass
            store.save(execution)
            if rules is not None:
                sandbox.policy_rules = rules
                sandbox.policy_sha256 = decided.activated_sha256
            sandbox.policy_reviews[review_id] = decided
            response.headers[TRACE_HEADER] = str(execution.id)
        response.headers["Cache-Control"] = "no-store"
        return decided


@app.post("/api/policies/reviews/{review_id}/sample")
def sample_policy_payment(
    review_id: UUID, sandbox: ReviewSandbox, response: Response
) -> PayablesResult:
    with sandbox.lock:
        review = sandbox.policy_reviews.get(review_id)
        if review is None:
            raise HTTPException(status_code=404, detail="Policy review not found")
        if review.activated_sha256 is None or review.activated_sha256 != sandbox.policy_sha256:
            raise HTTPException(status_code=409, detail="Approve and activate this draft first")
        rules = sandbox.policy_rules
    response.headers["Cache-Control"] = "no-store"
    return process_with_tools(SandboxTools(build_world(DEMO_SEED)), "INV-2015", rules=rules)


@app.post("/api/sandbox/approvals/{approval_id}/decision")
def decide_approval(
    approval_id: str, body: ApprovalReview, sandbox: ReviewSandbox, execution: TracedExecution
) -> ApprovalRequest:
    action = "approve_payment" if body.decision == "approved" else "reject_payment"
    with sandbox.lock, execution.span("control", action, reference=approval_id):
        try:
            return sandbox.world.decide_approval(approval_id, body.decision)
        except ApprovalDecided as exc:
            raise HTTPException(status_code=409, detail="Approval already decided") from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Approval request not found") from exc


@app.post("/gw/tools/{tool_name}")
def sandbox_tool(
    tool_name: str,
    arguments: dict[str, object],
    execution: TracedExecution,
    executions: Annotated[SandboxExecutions, Depends(sandbox_executions)],
    sandbox_id: Annotated[UUID, Header(alias="X-BW-Execution")],
) -> object:
    if tool_name not in TOOLS_BY_NAME:
        raise HTTPException(status_code=404, detail="Sandbox tool not found")
    sandbox = find_sandbox(executions, sandbox_id)

    with execution.span("gateway", tool_name), sandbox.lock:
        if sandbox.policy_sha256 is not None:
            with execution.span("policy", "active_policy", reference=sandbox.policy_sha256):
                pass
        try:
            tools = SandboxTools(
                sandbox.world, execution, faults=sandbox.tool_faults, controls=sandbox.controls
            )
            return call_tool(tools, tool_name, arguments, sandbox.policy_rules)
        except (SimulatedToolFailure, ToolControlError) as exc:
            headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after is not None else None
            raise HTTPException(status_code=exc.status, detail=str(exc), headers=headers) from exc
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=exc.errors(include_url=False, include_context=False, include_input=False),
            ) from exc
        except (KeyError, InvoiceNotFound) as exc:
            raise HTTPException(status_code=404, detail="Sandbox record not found") from exc


@app.post("/api/sandbox/payables")
def sandbox_payables(request: PayablesRequest, execution: TracedExecution) -> PayablesResult:
    world = build_world(request.seed)
    try:
        return process_invoice(world, request.invoice_id, execution)
    except ToolControlError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except InvoiceNotFound as exc:
        raise HTTPException(status_code=404, detail="Invoice not found in this sandbox") from exc


def saved_trace(
    execution_id: UUID,
    request: Request,
    response: Response,
    store: Annotated[TraceStore, Depends(trace_store)],
    durable: Annotated[RunStore | None, Depends(durable_run_store)],
) -> ExecutionTrace:
    judge_only = getattr(request.app.state, "judge_mode", False)
    execution = None if judge_only else store.load(execution_id)
    if execution is None and durable is not None:
        try:
            execution = durable.load_trace(execution_id, judge_only=judge_only)
        except OperationalError as exc:
            raise HTTPException(status_code=503, detail="The run database is unavailable") from exc
    if execution is None:
        if durable is None and durable_run_worker(request) is not None:
            raise HTTPException(status_code=503, detail="The run database is starting")
        raise HTTPException(status_code=404, detail="Execution trace not found")
    response.headers["Cache-Control"] = "no-store"
    return execution


SavedTrace = Annotated[ExecutionTrace, Depends(saved_trace)]


@app.get("/api/traces/{execution_id}")
def get_trace(execution: SavedTrace) -> ExecutionTrace:
    return execution


@app.get("/api/traces/{execution_id}/findings")
def trace_findings(execution: SavedTrace) -> TraceFindings:
    return diagnose_trace(execution)


@app.get("/api/traces/{execution_id}/proposals")
def trace_proposals(execution: SavedTrace) -> TraceProposals:
    return propose_controls(diagnose_trace(execution))


@app.post("/api/traces/{execution_id}/proposals/verify")
async def verify_trace_proposal(
    execution: SavedTrace,
    check: Annotated[str, Query(min_length=1, max_length=128)],
    request: Request,
    store: Annotated[TraceStore, Depends(trace_store)],
    trials: Annotated[int, Query(ge=1, le=MAX_TRIALS)] = 1,
) -> ShadowReport:
    runner: SuiteRunner = request.app.state.suite_runner
    try:
        run = await verify_proposal(execution, check, trials, runner, store)
    except ProposalNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except UnreplayableProposal as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SuiteBusy as exc:
        raise HTTPException(status_code=429, detail="A suite is already running") from exc
    report_id = uuid4()
    await to_thread(save_readiness, store, shadow_readiness(report_id, run))
    return replace(run, report_id=report_id)


@app.get("/api/traces/{execution_id}/spans/{position}")
def trace_span(position: int, execution: SavedTrace) -> Span:
    if not 0 <= position < len(execution.spans):
        raise HTTPException(status_code=404, detail="Trace span not found")
    return execution.spans[position]


def require_model_router(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> ModelRouter:
    gateway_token: str | None = request.app.state.model_gateway_token
    if not gateway_token:
        raise HTTPException(status_code=503, detail="Model gateway is disabled")
    if not compare_digest((authorization or "").encode(), f"Bearer {gateway_token}".encode()):
        raise HTTPException(
            status_code=401, detail="Invalid gateway token", headers={"WWW-Authenticate": "Bearer"}
        )

    router: ModelRouter = request.app.state.model_router
    return router


@contextmanager
def model_errors() -> Iterator[None]:
    try:
        yield
    except ModelQuotaExhausted as exc:
        raise HTTPException(status_code=429, detail="Model quota exhausted") from exc
    except NoModelAvailable as exc:
        raise HTTPException(status_code=503, detail="No model provider available") from exc
    except ModelRequestRejected as exc:
        raise HTTPException(status_code=502, detail="Model provider rejected the request") from exc
    except ToolControlError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.post("/gw/llm/v1/chat/completions")
async def chat_completion(
    body: ChatRequest,
    response: Response,
    router: Annotated[ModelRouter, Depends(require_model_router)],
    execution: TracedExecution,
    executions: Annotated[SandboxExecutions, Depends(sandbox_executions)],
    sandbox_id: Annotated[UUID | None, Header(alias="X-BW-Execution")] = None,
) -> ChatCompletion:
    sandbox = find_sandbox(executions, sandbox_id) if sandbox_id is not None else None
    with model_errors():
        provider, completion = await router.complete(
            body,
            execution,
            primary_unavailable=sandbox is not None
            and sandbox.fault_profile == "primary_model_unavailable",
            controls=sandbox.controls if sandbox is not None else None,
        )

    response.headers["X-Breakwater-Provider"] = provider
    return completion


@app.post("/api/sandbox/payables/agent")
async def sandbox_payables_agent(
    body: AgentRequest,
    request: Request,
    execution: TracedExecution,
    authorization: Annotated[str | None, Header()] = None,
) -> AgentRun:
    directory = getenv("BREAKWATER_CASSETTE_DIR")
    store = CassetteStore(
        Path(directory).expanduser() if directory else DEFAULT_CASSETTES, BUNDLED_CASSETTES
    )
    model: ModelRouter | Cassette
    try:
        if body.cassette_id is not None:
            cassette = await to_thread(store.load, body.cassette_id)
            if cassette is None:
                raise HTTPException(status_code=404, detail="Model cassette not found")
            model = cassette
        else:
            model = require_model_router(request, authorization)
        with model_errors():
            return await run_payables_agent(
                build_world(body.seed),
                model,
                execution,
                seed=body.seed,
                record_to=store if body.mode == "record" else None,
            )
    except InvalidCassette as exc:
        raise HTTPException(status_code=409, detail="Model cassette failed validation") from exc
    except CassetteMismatch as exc:
        raise HTTPException(
            status_code=409, detail="Model cassette does not match this run"
        ) from exc
    except NoOpenInvoices as exc:
        raise HTTPException(status_code=409, detail="No open invoices in this sandbox") from exc
    except InvalidInvoiceSelection as exc:
        raise HTTPException(status_code=502, detail="Model did not select an open invoice") from exc
