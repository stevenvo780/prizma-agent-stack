// Smoke HTTP local de la superficie pública de prizma-agent-stack.
// Levanta las funciones de vercel/api/ detrás de un servidor node real y las
// ejerce por HTTP, que es como las va a ver un cliente. Los tests del repo
// invocan los handlers en proceso; esto comprueba además el enrutado, los
// códigos de estado, las cabeceras y el cuerpo JSON.
//
// Uso: node prizma-smoke.mjs /ruta/al/repo/vercel

import http from "node:http";
import {readFile} from "node:fs/promises";
import path from "node:path";

const ROOT = process.argv[2];
if (!ROOT) {
  console.error("falta la ruta a vercel/");
  process.exit(2);
}

const handlers = {
  "/api/health": (await import(path.join(ROOT, "api/health.js"))).default,
  "/api/specs": (await import(path.join(ROOT, "api/specs.js"))).default,
  "/api/validate": (await import(path.join(ROOT, "api/validate.js"))).default,
};

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://127.0.0.1");
  const handler = handlers[url.pathname];
  if (handler) {
    // Vercel entrega el cuerpo ya parseado; acá lo replicamos.
    if (req.method === "POST") {
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      const raw = Buffer.concat(chunks).toString("utf8");
      try {
        req.body = raw ? JSON.parse(raw) : undefined;
      } catch {
        req.body = raw;
      }
    }
    return handler(req, res);
  }
  if (url.pathname === "/" || url.pathname === "/index.html") {
    const html = await readFile(path.join(ROOT, "public/index.html"), "utf8");
    res.statusCode = 200;
    res.setHeader("Content-Type", "text/html; charset=utf-8");
    return res.end(html);
  }
  res.statusCode = 404;
  res.end("not found");
});

const results = [];
function check(name, condition, detail) {
  results.push({name, ok: Boolean(condition), detail});
}

await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const base = `http://127.0.0.1:${server.address().port}`;

try {
  // 1. health
  const health = await fetch(`${base}/api/health`);
  const healthBody = await health.json();
  check("GET /api/health -> 200", health.status === 200, `status=${health.status}`);
  check("health.ok === true", healthBody.ok === true, JSON.stringify(healthBody.ok));
  check("health declara versión", typeof healthBody.version === "string" && healthBody.version.length > 0, healthBody.version);
  check(
    "health con nosniff",
    health.headers.get("x-content-type-options") === "nosniff",
    health.headers.get("x-content-type-options"),
  );
  check(
    "health no filtra credenciales",
    !JSON.stringify(healthBody).match(/(?:password|secret|token|BEGIN [A-Z ]*PRIVATE KEY)/i),
    "sin coincidencias",
  );

  // 2. specs
  const specs = await fetch(`${base}/api/specs`);
  const specsBody = await specs.json();
  check("GET /api/specs -> 200", specs.status === 200, `status=${specs.status}`);
  check(
    "specs.count coincide con el array",
    specsBody.count === specsBody.specs.length,
    `count=${specsBody.count} len=${specsBody.specs?.length}`,
  );

  // 3. validate: método incorrecto
  const wrongMethod = await fetch(`${base}/api/validate`);
  check("GET /api/validate -> 405", wrongMethod.status === 405, `status=${wrongMethod.status}`);
  check(
    "405 trae cabecera Allow",
    (wrongMethod.headers.get("allow") ?? "").includes("POST"),
    wrongMethod.headers.get("allow"),
  );

  // 4. validate: spec del propio repo (tiene que ser válido)
  const demo = specsBody.specs?.[0];
  const good = await fetch(`${base}/api/validate`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(demo),
  });
  const goodBody = await good.json();
  check("POST /api/validate con spec del repo -> 200", good.status === 200, `status=${good.status}`);
  check("ese spec se declara válido", goodBody.valid === true || goodBody.ok === true, JSON.stringify(goodBody).slice(0, 160));

  // 5. validate: basura
  const bad = await fetch(`${base}/api/validate`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({esto: "no es un spec"}),
  });
  const badBody = await bad.json();
  check(
    "un spec inválido no pasa como válido",
    badBody.valid !== true,
    `status=${bad.status} body=${JSON.stringify(badBody).slice(0, 160)}`,
  );

  // 6. JSON roto
  const broken = await fetch(`${base}/api/validate`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: "{no-json",
  });
  check("JSON roto -> 4xx", broken.status >= 400 && broken.status < 500, `status=${broken.status}`);

  // 7. raíz pública
  const home = await fetch(`${base}/`);
  const homeText = await home.text();
  check("GET / -> 200", home.status === 200, `status=${home.status}`);
  check("la home trae HTML", homeText.includes("<"), `${homeText.length} bytes`);
} finally {
  server.close();
}

let failed = 0;
for (const {name, ok, detail} of results) {
  if (!ok) failed += 1;
  console.log(`${ok ? "PASS" : "FALLA"}  ${name}${ok ? "" : `   -> ${detail}`}`);
}
console.log(`\n${results.length - failed} pasan / ${failed} fallan de ${results.length}`);
process.exit(failed === 0 ? 0 : 1);
