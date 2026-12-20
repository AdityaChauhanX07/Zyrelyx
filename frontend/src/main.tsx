import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";

const apiUrl = (import.meta.env.VITE_API_URL ?? "").replace(/\/$/, "");
const statusLabel = {
  checking: "Checking connection",
  online: "API online",
  offline: "API unavailable",
};

function Console() {
  const [status, setStatus] = useState<keyof typeof statusLabel>("checking");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const request = new AbortController();
    const timedRequest = AbortSignal.any([request.signal, AbortSignal.timeout(5000)]);

    async function checkApi() {
      try {
        const response = await fetch(apiUrl + "/healthz", {
          signal: timedRequest,
          cache: "no-store",
        });
        if (!response.ok) {
          throw new Error("Health check failed");
        }
        const health = await response.json();
        setStatus(health?.status === "ok" ? "online" : "offline");
      } catch {
        if (!request.signal.aborted) {
          setStatus("offline");
        }
      }
    }

    void checkApi();
    return () => request.abort();
  }, [attempt]);

  return (
    <main>
      <h1>Breakwater</h1>
      <p className="intro">Reliability testing for the Kestrel payables agent.</p>
      <section aria-label="Service status">
        <p className="status" data-state={status} role="status">
          {statusLabel[status]}
        </p>
        <button
          disabled={status === "checking"}
          onClick={() => {
            setStatus("checking");
            setAttempt(attempt + 1);
          }}
        >
          Check again
        </button>
      </section>
    </main>
  );
}

createRoot(document.getElementById("root")!).render(<Console />);
