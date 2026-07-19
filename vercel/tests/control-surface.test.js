import assert from "node:assert/strict";
import test from "node:test";

import health from "../api/health.js";
import specs from "../api/specs.js";
import validate from "../api/validate.js";
import {demoSpecs, validatePublicSpec} from "../lib/contract.js";

function response() {
  return {
    headers: {},
    setHeader(key, value) { this.headers[key] = value; },
    end(value) { this.body = JSON.parse(value); }
  };
}

test("health exposes only the optional Vercel mirror", () => {
  const res = response();
  health({method: "GET"}, res);
  assert.equal(res.statusCode, 200);
  assert.equal(res.body.ok, true);
  assert.equal(res.body.deployment.provider, "vercel");
  assert.equal(res.body.deployment.source, "direct-upload");
  assert.equal(res.body.deployment.gitIntegration, false);
  assert.equal(res.body.scope, "vercel-only");
  assert.equal(res.body.fleetObserved, false);
  assert.equal(res.body.runtimeBoundary.docker, "external-durable-host");
  assert.equal(res.body.components.find(item => item.name === "agentctl").state, "not-observed");
});

test("public demos validate and contain no secret fields", () => {
  assert.equal(demoSpecs.length, 3);
  for (const spec of demoSpecs) {
    assert.deepEqual(validatePublicSpec(spec), []);
    assert.equal(Object.hasOwn(spec, "secrets"), false);
  }
  const res = response();
  specs({method: "GET"}, res);
  assert.equal(res.body.count, 3);
});

test("validate rejects identity drift and secret-bearing payloads", () => {
  const drifted = structuredClone(demoSpecs[0]);
  drifted.bus.alias = "beta";
  drifted.secrets = {provider: "/host/private"};
  const res = response();
  validate({method: "POST", headers: {}, body: drifted}, res);
  assert.equal(res.statusCode, 422);
  assert.equal(res.body.ok, false);
  assert.ok(res.body.errors.some(item => item.includes("bus.alias")));
  assert.ok(res.body.errors.some(item => item.includes("secrets")));
});

test("public validation rejects structures that agentctl rejects", () => {
  const invalid = structuredClone(demoSpecs[0]);
  invalid.runtime.privileged = true;
  invalid.runtime.env.NUMERIC = 42;
  invalid.ultimateTerminal = {enabled: true};
  invalid.doctor = {heartbeat: {path: "relative", maxAgeSeconds: 0}};

  const errors = validatePublicSpec(invalid).join(" ");
  assert.match(errors, /runtime has unsupported field: privileged/);
  assert.match(errors, /runtime.env.NUMERIC must be a string/);
  assert.match(errors, /workerName is required/);
  assert.match(errors, /nexusUrl is required/);
  assert.match(errors, /heartbeat.path must be absolute/);
  assert.match(errors, /maxAgeSeconds must be between/);
});
