import { useEffect, useRef, useState } from "react";
import { ApiError, requestJson } from "./api";
import type { DurableRun, SeedSelection, SuiteRun } from "./api";

interface SuiteRequest {
  suite_id: string;
  trials: number;
  seeds: SeedSelection;
  coverage_seed?: number;
}

function durableDisabled(error: unknown) {
  return error instanceof ApiError && error.status === 503
    && error.detail === "Durable suite runs are disabled";
}

function rememberRun(id: string | null, mode: "suite" | "judge") {
  const url = new URL(location.href);
  if (mode === "suite") url.searchParams.set("view", "suites");
  if (id) url.searchParams.set("run", id);
  else url.searchParams.delete("run");
  history.replaceState(history.state, "", url);
}

export function useSuiteRun(mode: "suite" | "judge" = "suite") {
  const [runId, setRunId] = useState(() => new URLSearchParams(location.search).get("run") || null);
  const [durable, setDurable] = useState<DurableRun | null>(null);
  const [localReport, setLocalReport] = useState<SuiteRun | null>(null);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState("");
  const [pollError, setPollError] = useState<{ message: string; retrying: boolean } | null>(null);
  const request = useRef<AbortController | null>(null);
  const runsPath = mode === "judge" ? "/api/judge/runs" : "/api/runs";

  useEffect(() => () => request.current?.abort(), []);

  useEffect(() => {
    if (!runId) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    const path = `${runsPath}/${encodeURIComponent(runId)}?include_progress=true`;

    async function poll() {
      try {
        const run = await requestJson<DurableRun>(path, signal);
        if (signal.aborted) return;
        setDurable(run);
        setPollError(null);
        if (run.status === "queued" || run.status === "running") {
          timer = window.setTimeout(() => void poll(), 1000);
        }
      } catch (error) {
        if (signal.aborted) return;
        if (error instanceof ApiError && (error.status === 404 || error.status === 422)) {
          setPollError({ message: "This saved suite run could not be found.", retrying: false });
        } else if (durableDisabled(error)) {
          setPollError({ message: "Saved suite runs are unavailable on this server.", retrying: false });
        } else {
          setPollError({ message: "Lost contact with the run. Reconnecting…", retrying: true });
          timer = window.setTimeout(() => void poll(), 2500);
        }
      }
    }

    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [runId, runsPath]);

  async function start(settings: SuiteRequest) {
    if (request.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    request.current = controller;
    setStarting(true);
    setStartError("");
    try {
      const queued = await requestJson<DurableRun>(runsPath, signal, "POST", 8000, {
        body: mode === "suite" ? settings : { suite_id: settings.suite_id },
      })
        .catch((error: unknown) => {
          if (mode === "suite" && durableDisabled(error)) return null;
          throw error;
        });
      if (signal.aborted) return;
      if (queued) {
        rememberRun(queued.id, mode);
        setRunId(queued.id);
        setDurable(queued);
        setLocalReport(null);
        setPollError(null);
      } else {
        const query = new URLSearchParams({ trials: String(settings.trials), seeds: settings.seeds });
        if (settings.coverage_seed !== undefined) query.set("coverage_seed", String(settings.coverage_seed));
        const report = await requestJson<SuiteRun>(
          `/api/suites/${encodeURIComponent(settings.suite_id)}/run?${query}`, signal, "POST", 60000,
        );
        if (signal.aborted) return;
        rememberRun(null, mode);
        setRunId(null);
        setDurable(null);
        setLocalReport(report);
        setPollError(null);
      }
    } catch (error) {
      if (!signal.aborted) {
        setStartError(error instanceof ApiError && error.detail
          ? error.detail
          : "Could not confirm the suite run. Try again after checking the connection.");
      }
    } finally {
      request.current = null;
      if (!signal.aborted) setStarting(false);
    }
  }

  const following = !!runId && pollError?.retrying !== false
    && (!durable || durable.status === "queued" || durable.status === "running");
  const failure = durable?.status === "failed" ? "The suite stopped before it could finish." : "";
  return {
    start,
    starting,
    following,
    durable,
    report: durable?.result ?? durable?.progress ?? localReport,
    error: startError || pollError?.message || failure,
  };
}
