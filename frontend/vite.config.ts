import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const api = "http://127.0.0.1:8008";
const proxy = {
  "/healthz": api, "/api/scenarios": api, "/api/suites": api, "/api/traces": api,
  "/api/policies": api, "/api/sandbox/executions": api,
  "/api/runs": api, "/api/reports": api,
};

export default defineConfig({
  plugins: [react()],
  server: { proxy },
  preview: { proxy },
});
