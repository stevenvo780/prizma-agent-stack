import {components, STACK_VERSION} from "../lib/contract.js";
import {json, methodNotAllowed} from "../lib/http.js";

export default function handler(req, res) {
  if (req.method !== "GET") return methodNotAllowed(res, ["GET"]);
  return json(res, 200, {
    ok: true,
    service: "prizma-agent-stack-public-mirror",
    version: STACK_VERSION,
    scope: "vercel-only",
    fleetObserved: false,
    deployment: {
      provider: "vercel",
      source: "direct-upload",
      gitIntegration: false,
      executionModel: "stateless-http"
    },
    runtimeBoundary: {
      docker: "external-durable-host",
      clawbus: "external-durable-host",
      ultimateTerminal: "external-durable-host"
    },
    note: "Optional public mirror. Fleet health is available from the VPS over SSH.",
    components,
    generatedAt: new Date().toISOString()
  }, "public, max-age=0, s-maxage=30, stale-while-revalidate=120");
}
