#!/usr/bin/env bash
# Gate de build/release, reproducible y local. No despliega nada, no toca DNS,
# dominios, facturación ni secretos: instala en un virtualenv desechable, mide y
# se va.
#
#   ops/gate.sh              # usa .gate-venv/ dentro del repo (gitignoreado)
#   GATE_VENV=/tmp/v ops/gate.sh
#
# Sale 0 sólo si todas las etapas pasan. Cada etapa imprime su propio recuento,
# y las pruebas saltadas se informan aparte de las que pasan: un total verde con
# la mitad saltada no es lo mismo que uno verde de verdad.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${GATE_VENV:-$ROOT/.gate-venv}"
PY="$VENV/bin/python"
failures=0

step() { printf '\n=== %s\n' "$1"; }
result() {
  if [ "$1" -eq 0 ]; then
    printf '    OK   %s\n' "$2"
  else
    printf '    FALLA %s\n' "$2"
    failures=$((failures + 1))
  fi
}

step "1/6 entorno"
python3 --version
node --version
if [ ! -x "$PY" ]; then
  python3 -m venv "$VENV"
fi

step "2/6 install congelado"
# El pin de clawbus en pyproject.toml es por commit, así que esto es
# reproducible mientras el commit exista.
"$VENV/bin/pip" install -q -e "$ROOT[dev]"
result $? "pip install -e .[dev]"
"$PY" - "$ROOT" <<'PY'
import pathlib, re, sys, tomllib
root = pathlib.Path(sys.argv[1])
project = tomllib.loads((root / "pyproject.toml").read_text())
pinned = [d for d in project["project"]["dependencies"] if "@" in d and "git+" in d]
lock = (root / "versions.lock.yaml").read_text()
bad = []
for dep in pinned:
    commit = dep.rsplit("@", 1)[1].strip()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        bad.append(f"{dep}: el pin no es un commit completo")
    elif commit not in lock:
        bad.append(f"{dep}: el commit no figura en versions.lock.yaml")
for line in bad:
    print("   ", line)
sys.exit(1 if bad else 0)
PY
result $? "pin de dependencias git == versions.lock.yaml"

step "3/6 build"
"$PY" -m build --outdir "$ROOT/dist" >/dev/null
result $? "sdist + wheel"

step "4/6 lint / typecheck"
# El repositorio no declara ruff, mypy ni eslint. Lo que hay es comprobación de
# sintaxis, y se informa como tal para no vender un análisis que no ocurre.
"$PY" -m compileall -q "$ROOT/src" "$ROOT/tests" "$ROOT/ops" >/dev/null
result $? "compileall (python)"
( cd "$ROOT/vercel" && npm run --silent check >/dev/null )
result $? "node --check (superficie vercel)"

step "5/6 suites"
set +e
pytest_log="$(mktemp)"
# `-o addopts=` anula el `-q` del pyproject: con `-q` pytest NO imprime la línea
# de totales y el recuento se perdía en silencio. `-rs` lista cada salto con su
# motivo, que es lo que distingue un verde real de un verde con la mitad sin
# ejecutar.
"$PY" -m pytest "$ROOT" -p no:warnings -rs -o addopts= >"$pytest_log" 2>&1
pytest_rc=$?
set -e
totals="$(grep -oE '[0-9]+ (passed|failed)[^=]*' "$pytest_log" | tail -1 || true)"
printf '    %s\n' "${totals:-sin línea de totales: revisá $pytest_log}"
if grep -q '^SKIPPED' "$pytest_log"; then
  printf '    motivo de cada salto:\n'
  grep '^SKIPPED' "$pytest_log" | sed 's/^/      /' || true
fi
[ "$pytest_rc" -eq 0 ] || tail -30 "$pytest_log"
rm -f "$pytest_log"
result "$pytest_rc" "pytest"
( cd "$ROOT/vercel" && node --test tests/*.test.js | grep -E '^# (tests|pass|fail|skipped)' )
result $? "node --test (control surface)"

step "6/6 smoke HTTP de las rutas públicas"
node "$ROOT/ops/local-smoke.mjs" "$ROOT/vercel" | tail -3
result $? "smoke /api/health, /api/specs, /api/validate, /"

printf '\n'
if [ "$failures" -eq 0 ]; then
  printf 'GATE VERDE\n'
else
  printf 'GATE EN ROJO: %s etapa(s) fallan\n' "$failures"
fi
exit "$failures"
