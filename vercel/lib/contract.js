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
    image: "prizma-agent-stack-runtime:local",
    command: ["prizma-demo-agent"],
    network: "prizma-stack-bus",
    env: {AGENT_ROLE: agent}
  },
  bus: {
    alias: agent,
    room: "grp.demo",
    url: "ws://prizma-stack-clawbus:18791"
  },
  ultimateTerminal: {
    enabled: false,
    workerName: `demo-${agent}`
  },
  doctor: {
    heartbeat: {
      path: "/agent/state/heartbeat",
      maxAgeSeconds: 30
    }
  }
}));

const NAME = /^[a-z][a-z0-9-]{0,62}$/;
const ROOM = /^[a-z][a-z0-9._-]{0,127}$/;
const BUS_URL = /^wss?:\/\/\S+$/;
const NEXUS_URL = /^https?:\/\/\S+$/;
const ENV_NAME = /^[A-Z_][A-Z0-9_]*$/;
const NETWORK = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;
const LABEL_NAME = /^[A-Za-z0-9._-]+$/;
const ABSOLUTE_PATH = /^\/[^\0]*$/;
const ADAPTERS = new Set(["exec", "claude", "codex", "openclaw"]);
const ROOT_FIELDS = new Set([
  "apiVersion", "tenant", "agent", "runtime", "bus",
  "ultimateTerminal", "doctor", "secrets"
]);
const RUNTIME_FIELDS = new Set(["adapter", "image", "command", "env", "network"]);
const BUS_FIELDS = new Set(["alias", "room", "url"]);
const TERMINAL_FIELDS = new Set(["enabled", "workerName", "nexusUrl", "labels"]);
const DOCTOR_FIELDS = new Set(["heartbeat"]);
const HEARTBEAT_FIELDS = new Set(["path", "maxAgeSeconds"]);

function object(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function rejectUnknown(errors, value, allowed, field) {
  for (const key of Object.keys(value)) {
    if (!allowed.has(key)) errors.push(`${field} has unsupported field: ${key}`);
  }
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
    rejectUnknown(errors, value.runtime, RUNTIME_FIELDS, "runtime");
    if (!ADAPTERS.has(value.runtime.adapter)) errors.push("runtime.adapter is unsupported");
    if (typeof value.runtime.image !== "string" || !value.runtime.image.trim() ||
        value.runtime.image.length > 512 || /[\r\n\0]/.test(value.runtime.image)) {
      errors.push("runtime.image must be a non-empty string");
    }
    if (!Array.isArray(value.runtime.command) || value.runtime.command.length === 0 ||
        value.runtime.command.some((item) => typeof item !== "string" || !item)) {
      errors.push("runtime.command must be a non-empty string array");
    }
    if (value.runtime.env !== undefined) {
      if (!object(value.runtime.env)) {
        errors.push("runtime.env must be an object");
      } else {
        for (const [key, envValue] of Object.entries(value.runtime.env)) {
          if (!ENV_NAME.test(key)) errors.push(`runtime.env has invalid key: ${key}`);
          if (typeof envValue !== "string") errors.push(`runtime.env.${key} must be a string`);
        }
      }
    }
    if (value.runtime.network !== undefined &&
        (typeof value.runtime.network !== "string" || !NETWORK.test(value.runtime.network))) {
      errors.push("runtime.network has an invalid value");
    }
  }

  if (!object(value.bus)) {
    errors.push("bus must be an object");
  } else {
    rejectUnknown(errors, value.bus, BUS_FIELDS, "bus");
    if (value.bus.alias !== value.agent) errors.push("bus.alias must equal agent");
    if (!ROOM.test(value.bus.room ?? "")) errors.push("bus.room has an invalid value");
    if (!BUS_URL.test(value.bus.url ?? "")) errors.push("bus.url must use ws:// or wss://");
  }

  if (value.ultimateTerminal !== undefined) {
    if (!object(value.ultimateTerminal)) {
      errors.push("ultimateTerminal must be an object");
    } else {
      const terminal = value.ultimateTerminal;
      rejectUnknown(errors, terminal, TERMINAL_FIELDS, "ultimateTerminal");
      if (terminal.enabled !== undefined && typeof terminal.enabled !== "boolean") {
        errors.push("ultimateTerminal.enabled must be a boolean");
      }
      if (terminal.workerName !== undefined &&
          (typeof terminal.workerName !== "string" || !terminal.workerName.trim() || terminal.workerName.length > 128)) {
        errors.push("ultimateTerminal.workerName has an invalid value");
      }
      if (terminal.nexusUrl !== undefined &&
          (typeof terminal.nexusUrl !== "string" || !NEXUS_URL.test(terminal.nexusUrl))) {
        errors.push("ultimateTerminal.nexusUrl must use http:// or https://");
      }
      if (terminal.enabled === true && !Object.hasOwn(terminal, "workerName")) {
        errors.push("ultimateTerminal.workerName is required when enabled");
      }
      if (terminal.enabled === true && !Object.hasOwn(terminal, "nexusUrl")) {
        errors.push("ultimateTerminal.nexusUrl is required when enabled");
      }
      if (terminal.labels !== undefined) {
        if (!object(terminal.labels)) {
          errors.push("ultimateTerminal.labels must be an object");
        } else {
          for (const [key, labelValue] of Object.entries(terminal.labels)) {
            if (!LABEL_NAME.test(key) || typeof labelValue !== "string") {
              errors.push(`ultimateTerminal.labels has an invalid entry: ${key}`);
            }
          }
        }
      }
    }
  }

  if (value.doctor !== undefined) {
    if (!object(value.doctor)) {
      errors.push("doctor must be an object");
    } else {
      rejectUnknown(errors, value.doctor, DOCTOR_FIELDS, "doctor");
      const heartbeat = value.doctor.heartbeat;
      if (heartbeat !== undefined) {
        if (!object(heartbeat)) {
          errors.push("doctor.heartbeat must be an object");
        } else {
          rejectUnknown(errors, heartbeat, HEARTBEAT_FIELDS, "doctor.heartbeat");
          if (typeof heartbeat.path !== "string" || !ABSOLUTE_PATH.test(heartbeat.path)) {
            errors.push("doctor.heartbeat.path must be absolute");
          }
          if (!Number.isInteger(heartbeat.maxAgeSeconds) ||
              heartbeat.maxAgeSeconds < 1 || heartbeat.maxAgeSeconds > 86400) {
            errors.push("doctor.heartbeat.maxAgeSeconds must be between 1 and 86400");
          }
        }
      }
    }
  }
  return errors;
}
