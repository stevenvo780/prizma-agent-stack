import {validatePublicSpec} from "../lib/contract.js";
import {json, methodNotAllowed} from "../lib/http.js";

const MAX_BODY_BYTES = 64 * 1024;

export default function handler(req, res) {
  if (req.method !== "POST") return methodNotAllowed(res, ["POST"]);
  const contentLength = Number(req.headers?.["content-length"] ?? 0);
  if (contentLength > MAX_BODY_BYTES) {
    return json(res, 413, {ok: false, error: "payload_too_large"});
  }

  let spec = req.body;
  if (typeof spec === "string") {
    try {
      spec = JSON.parse(spec);
    } catch {
      return json(res, 400, {ok: false, error: "invalid_json"});
    }
  }
  const errors = validatePublicSpec(spec);
  return json(res, errors.length ? 422 : 200, {
    ok: errors.length === 0,
    errors,
    note: "Pure public validation only. Docker lifecycle and secret-path checks remain local to agentctl."
  });
}
