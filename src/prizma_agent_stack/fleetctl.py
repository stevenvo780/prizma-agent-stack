"""Small, deterministic fleet controller built on agentctl and Docker."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Callable, Iterator, Sequence, TextIO

from prizma_agent_stack import agentctl


STATE_SCHEMA_VERSION = 1
STATE_DIRECTORY = ".fleet"
STATE_FILE = "desired.json"
LOCK_FILE = "operation.lock"
TENANT_LABEL = "io.prizma.tenant"
AGENT_LABEL = "io.prizma.agent"
STACK_VALUE = "agent-stack"

Runner = Callable[..., subprocess.CompletedProcess[str]]
Spawner = Callable[..., dict[str, Any]]
Doctor = Callable[..., dict[str, Any]]
Stopper = Callable[..., dict[str, Any]]


class FleetError(RuntimeError):
    """A stable, operator-facing fleet error."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: int = 2,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.details = details

    def payload(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            error["details"] = self.details
        return {"ok": False, "error": error}


class FleetParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # pragma: no cover - argparse supplies text
        del message
        raise FleetError("usage", "invalid fleetctl arguments")


def _run(argv: Sequence[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(argv), check=check, text=True, capture_output=True)


def _emit(stream: TextIO, payload: dict[str, Any]) -> None:
    json.dump(payload, stream, indent=2, sort_keys=True)
    stream.write("\n")


def _state_dir(base_dir: Path) -> Path:
    return base_dir / STATE_DIRECTORY


@contextmanager
def fleet_lock(base_dir: Path) -> Iterator[None]:
    """Serialize fleet operations using a non-following, process-scoped flock."""
    state_dir = _state_dir(base_dir)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = state_dir / LOCK_FILE
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        raise FleetError("lock_unavailable", "fleet operation lock is unavailable") from exc
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise FleetError("fleet_locked", "another fleet operation is already running") from exc
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _docker_preflight(runner: Runner) -> None:
    try:
        result = runner(["docker", "info", "--format", "{{json .ServerVersion}}"], check=False)
    except OSError as exc:
        raise FleetError("docker_unavailable", "Docker daemon is unavailable") from exc
    if result.returncode != 0:
        raise FleetError("docker_unavailable", "Docker daemon is unavailable")


def _docker(runner: Runner, argv: Sequence[str], operation: str) -> subprocess.CompletedProcess[str]:
    try:
        result = runner(argv, check=False)
    except OSError as exc:
        raise FleetError("docker_unavailable", "Docker daemon is unavailable") from exc
    if result.returncode != 0:
        raise FleetError("docker_error", f"Docker {operation} failed")
    return result


def _identity(spec: dict[str, Any]) -> str:
    return f"{spec['tenant']}/{spec['agent']}"


def _discover_specs(spec_dir: Path) -> list[tuple[str, dict[str, Any]]]:
    if not spec_dir.is_dir():
        raise FleetError("spec_directory_missing", "spec directory does not exist")
    paths = sorted(
        (path for path in spec_dir.rglob("*") if path.is_file() and path.suffix in {".yaml", ".yml"}),
        key=lambda path: path.relative_to(spec_dir).as_posix(),
    )
    if not paths:
        raise FleetError("spec_directory_empty", "spec directory contains no YAML specs")

    discovered: list[tuple[str, dict[str, Any]]] = []
    identities: set[str] = set()
    for path in paths:
        relative = path.relative_to(spec_dir).as_posix()
        try:
            spec = agentctl.load_spec(path)
        except (agentctl.SpecError, OSError) as exc:
            raise FleetError("invalid_spec", f"invalid agent spec: {relative}") from exc
        identity = _identity(spec)
        if identity in identities:
            raise FleetError("duplicate_identity", f"duplicate agent identity: {identity}")
        identities.add(identity)
        discovered.append((relative, spec))
    return sorted(discovered, key=lambda item: (item[1]["tenant"], item[1]["agent"], item[0]))


def _write_desired(base_dir: Path, discovered: list[tuple[str, dict[str, Any]]]) -> None:
    state_dir = _state_dir(base_dir)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = {
        "schemaVersion": STATE_SCHEMA_VERSION,
        "agents": [
            {"source": source, "spec": spec}
            for source, spec in discovered
        ],
    }
    fd, temporary = tempfile.mkstemp(prefix=".desired-", suffix=".tmp", dir=state_dir)
    temporary_path = Path(temporary)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, state_dir / STATE_FILE)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise


def _load_desired(base_dir: Path) -> list[tuple[str, dict[str, Any]]]:
    path = _state_dir(base_dir) / STATE_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FleetError("desired_state_missing", "apply a spec directory before running fleet doctor") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise FleetError("desired_state_invalid", "durable desired state is unreadable") from exc
    if not isinstance(raw, dict) or raw.get("schemaVersion") != STATE_SCHEMA_VERSION:
        raise FleetError("desired_state_invalid", "durable desired state has an unsupported schema")
    agents = raw.get("agents")
    if not isinstance(agents, list):
        raise FleetError("desired_state_invalid", "durable desired state is malformed")
    loaded: list[tuple[str, dict[str, Any]]] = []
    identities: set[str] = set()
    for item in agents:
        if not isinstance(item, dict) or not isinstance(item.get("source"), str):
            raise FleetError("desired_state_invalid", "durable desired state is malformed")
        try:
            spec = agentctl.validate_spec(item.get("spec"))
        except agentctl.SpecError as exc:
            raise FleetError("desired_state_invalid", "durable desired state contains an invalid spec") from exc
        identity = _identity(spec)
        if identity in identities:
            raise FleetError("desired_state_invalid", "durable desired state contains duplicate identities")
        identities.add(identity)
        loaded.append((item["source"], spec))
    return sorted(loaded, key=lambda item: (item[1]["tenant"], item[1]["agent"], item[0]))


def apply_directory(
    base_dir: Path,
    spec_dir: Path,
    *,
    replace: bool = False,
    runner: Runner = _run,
    spawner: Spawner = agentctl.spawn,
) -> dict[str, Any]:
    """Validate the whole directory, then deploy each identity deterministically."""
    with fleet_lock(base_dir):
        discovered = _discover_specs(spec_dir)
        _docker_preflight(runner)
        # This file represents the operator's intended state, not a
        # last-known-success snapshot. Persist it before the first mutation so
        # doctor remains useful after a partial rollout.
        _write_desired(base_dir, discovered)
        applied: list[dict[str, Any]] = []
        for source, spec in discovered:
            try:
                result = spawner(
                    agentctl.Context(base_dir, replace=replace),
                    spec,
                    runner,
                )
            except (agentctl.SpecError, RuntimeError, OSError) as exc:
                raise FleetError(
                    "apply_failed",
                    f"failed to deploy {_identity(spec)}",
                    details={
                        "failedTarget": _identity(spec),
                        "failedSource": source,
                        "applied": applied,
                        "desiredCount": len(discovered),
                    },
                ) from exc
            applied.append({
                "target": _identity(spec),
                "source": source,
                "action": result.get("action", "unchanged"),
                "changed": bool(result.get("changed")),
            })
        return {
            "ok": True,
            "command": "apply",
            "count": len(applied),
            "agents": applied,
            "pruned": False,
        }


def _inspect_lines(output: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise FleetError("docker_protocol_error", "Docker inspect returned invalid JSON") from exc
        if not isinstance(item, dict):
            raise FleetError("docker_protocol_error", "Docker inspect returned invalid data")
        items.append(item)
    return items


def list_managed(base_dir: Path, *, runner: Runner = _run, locked: bool = False) -> dict[str, Any]:
    def operation() -> dict[str, Any]:
        _docker_preflight(runner)
        listed = _docker(
            runner,
            [
                "docker", "ps", "-aq",
                "--filter", f"label={agentctl.STACK_LABEL}={STACK_VALUE}",
                "--filter", f"label={agentctl.BASE_ID_LABEL}={agentctl.base_id(base_dir)}",
            ],
            "list",
        )
        ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
        if not ids:
            return {"ok": True, "command": "list", "count": 0, "agents": []}
        inspected = _docker(
            runner,
            ["docker", "inspect", "--format", "{{json .}}", *ids],
            "inspect",
        )
        items = _inspect_lines(inspected.stdout)
        if len(items) != len(ids):
            raise FleetError("docker_protocol_error", "Docker inspect returned an incomplete result")
        agents: list[dict[str, Any]] = []
        for item in items:
            config = item.get("Config")
            state = item.get("State")
            labels = config.get("Labels") if isinstance(config, dict) else None
            if not isinstance(labels, dict) or not isinstance(state, dict):
                raise FleetError("docker_protocol_error", "Docker inspect omitted required state")
            if labels.get(agentctl.STACK_LABEL) != STACK_VALUE:
                continue
            if labels.get(agentctl.BASE_ID_LABEL) != agentctl.base_id(base_dir):
                continue
            tenant = labels.get(TENANT_LABEL)
            agent = labels.get(AGENT_LABEL)
            raw_id = item.get("Id")
            if (
                not isinstance(tenant, str)
                or not agentctl.NAME_RE.fullmatch(tenant)
                or not isinstance(agent, str)
                or not agentctl.NAME_RE.fullmatch(agent)
                or not isinstance(raw_id, str)
                or not raw_id
            ):
                raise FleetError("docker_protocol_error", "managed container has invalid identity labels")
            name = item.get("Name")
            agents.append({
                "target": f"{tenant}/{agent}",
                "tenant": tenant,
                "agent": agent,
                "id": raw_id,
                "name": name.lstrip("/") if isinstance(name, str) else "",
                "image": config.get("Image"),
                "running": bool(state.get("Running")),
                "status": str(state.get("Status", "unknown")),
            })
        agents.sort(key=lambda item: (item["tenant"], item["agent"], item["id"]))
        return {"ok": True, "command": "list", "count": len(agents), "agents": agents}

    if locked:
        return operation()
    with fleet_lock(base_dir):
        return operation()


def doctor_fleet(
    base_dir: Path,
    *,
    runner: Runner = _run,
    doctor_fn: Doctor = agentctl.doctor,
) -> dict[str, Any]:
    with fleet_lock(base_dir):
        desired = _load_desired(base_dir)
        _docker_preflight(runner)
        agents: list[dict[str, Any]] = []
        for source, spec in desired:
            try:
                result = doctor_fn(agentctl.Context(base_dir), spec, runner)
            except (RuntimeError, OSError) as exc:
                raise FleetError("doctor_failed", f"doctor failed for {_identity(spec)}") from exc
            agents.append({
                "target": _identity(spec),
                "source": source,
                "ok": bool(result.get("ok")),
                "checks": result.get("checks", {}),
            })
        ok = all(item["ok"] for item in agents)
        return {"ok": ok, "command": "doctor", "count": len(agents), "agents": agents}


def stop_fleet(
    base_dir: Path,
    spec_dir: Path | None = None,
    *,
    runner: Runner = _run,
    stopper: Stopper = agentctl.stop,
) -> dict[str, Any]:
    """Stop an intended fleet while sharing the same lifecycle lock as apply."""
    with fleet_lock(base_dir):
        desired = _discover_specs(spec_dir) if spec_dir is not None else _load_desired(base_dir)
        _docker_preflight(runner)
        agents: list[dict[str, Any]] = []
        for source, spec in desired:
            try:
                result = stopper(spec, runner=runner, base_dir=base_dir)
            except (RuntimeError, OSError) as exc:
                raise FleetError(
                    "stop_failed",
                    f"failed to stop {_identity(spec)}",
                    details={"stopped": agents, "failedTarget": _identity(spec)},
                ) from exc
            agents.append({
                "target": _identity(spec),
                "source": source,
                "action": result.get("action", "unchanged"),
                "changed": bool(result.get("changed")),
            })
        return {"ok": True, "command": "stop", "count": len(agents), "agents": agents}


def _parse_target(value: str) -> tuple[str, str]:
    if value.count("/") != 1:
        raise FleetError("invalid_target", "target must be TENANT/AGENT")
    tenant, agent = value.split("/", 1)
    if not agentctl.NAME_RE.fullmatch(tenant) or not agentctl.NAME_RE.fullmatch(agent):
        raise FleetError("invalid_target", "target has an invalid identity")
    return tenant, agent


def _resolve_target(listing: dict[str, Any], target: str) -> dict[str, Any]:
    tenant, agent = _parse_target(target)
    matches = [
        item for item in listing["agents"]
        if item["tenant"] == tenant and item["agent"] == agent
    ]
    if not matches:
        raise FleetError("agent_not_found", "managed agent was not found")
    if len(matches) != 1:
        raise FleetError("agent_ambiguous", "managed agent identity is ambiguous")
    return matches[0]


def logs(base_dir: Path, target: str, *, tail: int = 200, runner: Runner = _run) -> dict[str, Any]:
    with fleet_lock(base_dir):
        listing = list_managed(base_dir, runner=runner, locked=True)
        agent = _resolve_target(listing, target)
        result = _docker(
            runner,
            ["docker", "logs", "--tail", str(tail), agent["id"]],
            "logs",
        )
        return {
            "ok": True,
            "command": "logs",
            "target": target,
            "tail": tail,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }


def restart(base_dir: Path, target: str, *, timeout: int = 10, runner: Runner = _run) -> dict[str, Any]:
    with fleet_lock(base_dir):
        listing = list_managed(base_dir, runner=runner, locked=True)
        agent = _resolve_target(listing, target)
        _docker(
            runner,
            ["docker", "restart", "--time", str(timeout), agent["id"]],
            "restart",
        )
        inspected = _docker(
            runner,
            ["docker", "inspect", "--format", "{{json .}}", agent["id"]],
            "inspect",
        )
        items = _inspect_lines(inspected.stdout)
        if len(items) != 1 or not isinstance(items[0].get("State"), dict):
            raise FleetError("docker_protocol_error", "Docker inspect returned invalid restart state")
        state = items[0]["State"]
        running = bool(state.get("Running"))
        if not running:
            raise FleetError("restart_failed", "managed agent did not stay running after restart")
        return {
            "ok": True,
            "command": "restart",
            "target": target,
            "id": agent["id"],
            "running": True,
            "status": str(state.get("Status", "running")),
        }


def build_parser() -> argparse.ArgumentParser:
    parser = FleetParser(
        prog="prizma-fleet",
        description="Operate a deterministic Prizma agent fleet",
        allow_abbrev=False,
    )
    parser.add_argument("--base-dir", default=os.getenv("AGENTCTL_BASE_DIR", ".runtime"))
    sub = parser.add_subparsers(dest="command", required=True)
    apply_parser = sub.add_parser("apply", allow_abbrev=False)
    apply_parser.add_argument("spec_dir")
    apply_parser.add_argument("--replace", action="store_true")
    sub.add_parser("list", allow_abbrev=False)
    sub.add_parser("doctor", allow_abbrev=False)
    stop_parser = sub.add_parser("stop", allow_abbrev=False)
    stop_parser.add_argument("spec_dir", nargs="?")
    logs_parser = sub.add_parser("logs", allow_abbrev=False)
    logs_parser.add_argument("target")
    logs_parser.add_argument("--tail", type=int, default=200)
    restart_parser = sub.add_parser("restart", allow_abbrev=False)
    restart_parser.add_argument("target")
    restart_parser.add_argument("--timeout", type=int, default=10)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: Runner = _run,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    try:
        args = build_parser().parse_args(argv)
        base_dir = Path(args.base_dir).expanduser().resolve()
        if args.command == "apply":
            result = apply_directory(base_dir, Path(args.spec_dir).expanduser().resolve(), replace=args.replace, runner=runner)
        elif args.command == "list":
            result = list_managed(base_dir, runner=runner)
        elif args.command == "doctor":
            result = doctor_fleet(base_dir, runner=runner)
        elif args.command == "stop":
            spec_dir = Path(args.spec_dir).expanduser().resolve() if args.spec_dir else None
            result = stop_fleet(base_dir, spec_dir, runner=runner)
        elif args.command == "logs":
            if not 0 <= args.tail <= 100000:
                raise FleetError("usage", "--tail must be between 0 and 100000")
            result = logs(base_dir, args.target, tail=args.tail, runner=runner)
        else:
            if not 0 <= args.timeout <= 600:
                raise FleetError("usage", "--timeout must be between 0 and 600")
            result = restart(base_dir, args.target, timeout=args.timeout, runner=runner)
        _emit(stdout, result)
        return 0 if result.get("ok") else 1
    except KeyboardInterrupt:
        error = FleetError("interrupted", "fleet operation was interrupted", exit_code=130)
        _emit(stderr, error.payload())
        return error.exit_code
    except FleetError as exc:
        _emit(stderr, exc.payload())
        return exc.exit_code
    except OSError:
        error = FleetError("operation_failed", "fleet operation failed")
        _emit(stderr, error.payload())
        return error.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
