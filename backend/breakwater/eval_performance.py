from dataclasses import dataclass
from math import ceil
from time import perf_counter_ns

from .sandbox.seed import DEMO_INVOICE, DEMO_SEED, build_world
from .sandbox.suites import SuiteRun
from .sandbox.tools import GET_INVOICE, InvoiceRef, SandboxTools
from .traces import TraceStore


@dataclass(frozen=True, slots=True)
class Latency:
    samples: int
    p50_ms: float
    p95_ms: float


@dataclass(frozen=True, slots=True)
class Performance:
    full_suite_seconds: float
    quick_suite_seconds: float
    simulated_model_attempts: int
    recovery: Latency | None
    invoice_gateway_overhead: Latency


def latency(values: list[float]) -> Latency:
    ordered = sorted(values)
    return Latency(
        len(ordered),
        round(ordered[ceil(len(ordered) * 0.50) - 1], 4),
        round(ordered[ceil(len(ordered) * 0.95) - 1], 4),
    )


def measure_performance(
    full: SuiteRun, full_seconds: float, quick_seconds: float, store: TraceStore
) -> Performance:
    recoveries = []
    model_attempts = 0
    for case in full.results:
        for trial in case.trials:
            if not trial.passed or not any(invoice.status == "paid" for invoice in trial.invoices):
                continue
            trace = store.load(trial.trace_id)
            if trace is None:
                raise ValueError(f"Missing evidence for trial {trial.trace_id}")
            model_attempts += sum(span.kind == "model" for span in trace.spans)
            fault = next(
                (
                    span
                    for span in trace.spans
                    if span.kind == "fault" or (span.kind == "model" and span.http_status == 503)
                ),
                None,
            )
            if fault is not None:
                completed = next(span for span in reversed(trace.spans) if span.kind == "attempt")
                if (
                    completed.monotonic_start_ns is not None
                    and fault.monotonic_start_ns is not None
                ):
                    elapsed = (completed.monotonic_start_ns - fault.monotonic_start_ns) / 1_000_000
                    recoveries.append(max(0, elapsed + completed.duration_ms))

    world = build_world(DEMO_SEED)
    args = InvoiceRef(invoice_id=DEMO_INVOICE)
    overhead = []
    for _ in range(200):
        tools = SandboxTools(world)
        start = perf_counter_ns()
        GET_INVOICE.run(world, args)
        called = perf_counter_ns()
        tools.call(GET_INVOICE, invoice_id=DEMO_INVOICE)
        finished = perf_counter_ns()
        overhead.append(max(0, (finished - called) - (called - start)) / 1_000_000)
    return Performance(
        round(full_seconds, 3),
        round(quick_seconds, 3),
        model_attempts,
        latency(recoveries) if recoveries else None,
        latency(overhead),
    )
