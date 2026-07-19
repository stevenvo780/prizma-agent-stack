import {demoSpecs} from "../lib/contract.js";
import {json, methodNotAllowed} from "../lib/http.js";

export default function handler(req, res) {
  if (req.method !== "GET") return methodNotAllowed(res, ["GET"]);
  return json(res, 200, {
    ok: true,
    count: demoSpecs.length,
    specs: demoSpecs,
    redaction: "public demos contain no secrets or host credential paths"
  }, "public, max-age=0, s-maxage=300, stale-while-revalidate=600");
}
