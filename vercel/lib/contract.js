export const STACK_VERSION = "0.1.0";

export const components = [
  {
    name: "Vercel Mirror/Demo",
    role: "Public dashboard, contract discovery and pure validation",
    state: "online",
    location: "vercel"
  },
  {
    name: "agentctl",
    role: "Desired-state Docker lifecycle and credential-file bridge",
    state: "not-observed",
    location: "durable-host"
  },
  {
    name: "Clawbus",
    role: "Agent messages, presence and delegation metadata",
    state: "not-observed",
    location: "durable-host"
  },
  {
    name: "Ultimate Terminal",
    role: "Browser terminal, Nexus relay and Worker PTY transport",
    state: "not-observed",
    location: "durable-host"
  }
];

export const demoSpecs = ["alpha", "beta", "gamma"].map((agent) => ({
  apiVersion: "prizma.agent/v1",
  tenant: "demo",
  agent,
  runtime: {
    adapter: "exec",
    image: "alpine:3.20",
    command: ["sh", "-lc", "sleep 3600"],
    env: {AGENT_ROLE: agent}
  },
  bus: {
    alias: agent,
    room: "grp.demo",
    url: "ws://127.0.0.1:18791"
  },
  ultimateTerminal: {
    enabled: false,
    workerName: `demo-${agent}`
  }
}));

const NAME = /^[a-z][a-z0-9-]{0,62}$/;
const ROOM = /^[a-z][a-z0-9._-]{0,127}$/;
const BUS_URL = /^wss?:\/\/\S+$/;
const ADAPTERS = new Set(["exec", "claude", "codex", "openclaw"]);
const ROOT_FIELDS = new Set([
  "apiVersion", "tenant", "agent", "runtime", "bus",
  "ultimateTerminal", "doctor"
]);

function object(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function validatePublicSpec(value) {
  const errors = [];
  if (!object(value)) return ["spec must be a JSON object"];

  for (const key of Object.keys(value)) {
    if (!ROOT_FIELDS.has(key)) errors.push(`unsupported public field: ${key}`);
  }
  if (Object.hasOwn(value, "secrets")) {
    errors.push("secrets are validated only by local agentctl and are never accepted by the public API");
  }
  if (value.apiVersion !== "prizma.agent/v1") errors.push("apiVersion must be prizma.agent/v1");
  if (!NAME.test(value.tenant ?? "")) errors.push("tenant has an invalid name");
  if (!NAME.test(value.agent ?? "")) errors.push("agent has an invalid name");

  if (!object(value.runtime)) {
    errors.push("runtime must be an object");
  } else {
    if (!ADAPTERS.has(value.runtime.adapter)) errors.push("runtime.adapter is unsupported");
    if (typeof value.runtime.image !== "string" || !value.runtime.image.trim()) {
      errors.push("runtime.image must be a non-empty string");
    }
    if (!Array.isArray(value.runtime.command) || value.runtime.command.length === 0 ||
        value.runtime.command.some((item) => typeof item !== "string" || !item)) {
      errors.push("runtime.command must be a non-empty string array");
    }
    if (value.runtime.env !== undefined && !object(value.runtime.env)) {
      errors.push("runtime.env must be an object");
    }
  }

  if (!object(value.bus)) {
    errors.push("bus must be an object");
  } else {
    if (value.bus.alias !== value.agent) errors.push("bus.alias must equal agent");
    if (!ROOM.test(value.bus.room ?? "")) errors.push("bus.room has an invalid value");
    if (!BUS_URL.test(value.bus.url ?? "")) errors.push("bus.url must use ws:// or wss://");
  }
  return errors;
}
