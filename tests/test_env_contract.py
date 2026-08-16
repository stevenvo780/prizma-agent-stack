"""`.env.example` no puede documentar variables que nadie lee.

Un fichero de referencia con una variable inventada es peor que no tener el
fichero: el operador la exporta, cree que configuró algo y el stack sigue
tomando el valor de otro lado. Este test ata el fichero al código.

Hay dos clases de variables y la distinción importa:

* Las que pone el operador en el host — las que `.env.example` describe.
* Las que el runtime **inyecta** en el contenedor del agente a partir del spec
  (`agentctl.RESERVED_ENV`). Ésas no se configuran por entorno: un spec ni
  siquiera puede sobrescribirlas. Documentarlas en `.env.example` invita a
  exportarlas a mano, que no hace nada.
"""

from __future__ import annotations

from pathlib import Path
import re

from prizma_agent_stack.agentctl import RESERVED_ENV

ROOT = Path(__file__).resolve().parent.parent
ENV_EXAMPLE = ROOT / ".env.example"

# Nombres que el proceso recibe de su entorno de ejecución, no del operador.
PROVIDED_BY_RUNTIME = frozenset({"SSH_ORIGINAL_COMMAND"})

_PYTHON_READ = re.compile(
    r"""(?:os\.environ(?:\.get)?\(\s*["']([A-Z0-9_]+)"""
    r"""|os\.getenv\(\s*["']([A-Z0-9_]+)"""
    r"""|os\.environ\[\s*["']([A-Z0-9_]+))"""
)
# ${VAR:-default}, ${VAR:?}, ${VAR} y $VAR en los scripts de ops/.
_SHELL_READ = re.compile(r"\$\{([A-Z][A-Z0-9_]{2,})[:\-?}]|\$([A-Z][A-Z0-9_]{2,})\b")
# Una línea de .env.example: `NOMBRE=valor`, con o sin `# ` delante.
_DECLARED = re.compile(r"^\s*#?\s*([A-Z][A-Z0-9_]+)=")


def _declared_in_example() -> set[str]:
    names = set()
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").split("\n"):
        match = _DECLARED.match(line)
        if match:
            names.add(match.group(1))
    return names


def _read_by_code() -> set[str]:
    names: set[str] = set()
    for path in (ROOT / "src").rglob("*.py"):
        for match in _PYTHON_READ.finditer(path.read_text(encoding="utf-8")):
            names.add(next(group for group in match.groups() if group))
    for path in (ROOT / "ops").iterdir():
        if path.is_file() and not path.suffix == ".md":
            text = path.read_text(encoding="utf-8", errors="ignore")
            for match in _SHELL_READ.finditer(text):
                names.add(match.group(1) or match.group(2))
    return names


def test_every_documented_variable_is_read_somewhere() -> None:
    documented = _declared_in_example()
    known = _read_by_code() | RESERVED_ENV | PROVIDED_BY_RUNTIME
    orphans = sorted(documented - known)
    assert orphans == [], (
        f".env.example documenta variables que ningún código lee: {orphans}. "
        "O el código dejó de usarlas, o el nombre del fichero está mal escrito."
    )


def test_documented_variables_are_not_runtime_injected() -> None:
    # Las de RESERVED_ENV las pone agentctl dentro del contenedor a partir del
    # spec; ponerlas en el fichero del operador sugiere que se configuran así.
    documented = _declared_in_example()
    injected = sorted(documented & RESERVED_ENV)
    assert injected == [], (
        f".env.example documenta variables que inyecta el runtime: {injected}. "
        "Ésas salen del spec del agente, no del entorno del operador."
    )


def test_variables_required_without_default_are_documented_or_injected() -> None:
    # `os.environ["X"]` revienta si falta: o lo pone el runtime, o el operador
    # necesita saber que existe.
    required: set[str] = set()
    for path in (ROOT / "src").rglob("*.py"):
        for line in path.read_text(encoding="utf-8").split("\n"):
            for match in re.finditer(r"""os\.environ\[\s*["']([A-Z0-9_]+)""", line):
                required.add(match.group(1))

    undocumented = sorted(required - _declared_in_example() - RESERVED_ENV - PROVIDED_BY_RUNTIME)
    assert undocumented == [], (
        f"variables obligatorias sin documentar ni inyectar: {undocumented}"
    )
