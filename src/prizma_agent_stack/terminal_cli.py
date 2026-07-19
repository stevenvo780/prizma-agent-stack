"""Authenticated local/SSH terminal access to Prizma-managed containers."""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import sys
from typing import Any, Callable, Sequence, TextIO

from prizma_agent_stack.agentctl import NAME_RE, STACK_LABEL
from prizma_agent_stack import fleetctl


TENANT_LABEL = "io.prizma.tenant"
AGENT_LABEL = "io.prizma.agent"
STACK_VALUE = "agent-stack"
TMUX_SOCKET = "prizma-agent-stack"
TMUX_SESSION_PREFIX = "prizma-"
# Metadata values are restricted to names, targets and hex IDs, so a printable
# delimiter is unambiguous. tmux escapes control characters in format strings.
TMUX_RECORD_SEPARATOR = "|"
TMUX_RECORD_FORMAT = TMUX_RECORD_SEPARATOR.join((
    "#{session_name}",
    "#{@prizma_stack}",
    "#{@prizma_target}",
    "#{@prizma_name}",
    "#{@prizma_container_id}",
    "#{session_attached}",
    "#{session_windows}",
    "#{session_created}",
))
REMOTE_ACTIONS = frozenset({"list", "shell", "sessions", "new", "attach", "kill", "fleet"})
CaptureRunner = Callable[..., subprocess.CompletedProcess[str]]
SessionRunner = Callable[[Sequence[str]], int]


class TerminalError(RuntimeError):
    """Raised when discovery or terminal attachment cannot proceed."""


def _capture(argv: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    kwargs.setdefault("check", False)
    return subprocess.run(list(argv), text=True, capture_output=True, **kwargs)


def _session(argv: Sequence[str]) -> int:
    return _normalize_returncode(subprocess.run(list(argv), check=False).returncode)


def _normalize_returncode(returncode: int) -> int:
    """Translate subprocess signal results to conventional shell exit codes."""
    return 128 - returncode if returncode < 0 else returncode


def _bounded_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port must be an integer") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def _reject_controls(value: str, field: str, *, allow_newline: bool = False) -> str:
    forbidden = "\0\r" + ("" if allow_newline else "\n")
    if not value or any(char in value for char in forbidden):
        raise TerminalError(f"{field} contains an invalid value")
    return value


def parse_target(value: str) -> tuple[str, str]:
    if value.count("/") != 1:
        raise TerminalError("target must be TENANT/AGENT")
    tenant, agent = value.split("/", 1)
    if not NAME_RE.fullmatch(tenant) or not NAME_RE.fullmatch(agent):
        raise TerminalError(f"target names must match {NAME_RE.pattern}")
    return tenant, agent


def parse_session_name(value: str) -> str:
    if not NAME_RE.fullmatch(value):
        raise TerminalError(f"session name must match {NAME_RE.pattern}")
    return value


def tmux_session_id(target: str, name: str) -> str:
    """Return an opaque, deterministic tmux name without delimiter ambiguity."""
    tenant, agent = parse_target(target)
    checked_name = parse_session_name(name)
    identity = f"{tenant}\0{agent}\0{checked_name}".encode()
    return TMUX_SESSION_PREFIX + hashlib.sha256(identity).hexdigest()[:24]


def _tmux_argv(*args: str) -> list[str]:
    return ["tmux", "-L", TMUX_SOCKET, *args]


def _tmux_missing(result: subprocess.CompletedProcess[str]) -> bool:
    if result.returncode != 1:
        return False
    stderr = result.stderr.lower()
    return any(marker in stderr for marker in (
        "no server running",
        "no sessions",
        "can't find session",
        "can't find pane",
        "failed to connect to server",
        "error connecting to",
    ))


def _parse_tmux_record(line: str) -> dict[str, Any] | None:
    fields = line.split(TMUX_RECORD_SEPARATOR)
    if len(fields) != 8:
        return None
    session_id, stack, target, name, container_id, attached, windows, created = fields
    if stack != STACK_VALUE:
        return None
    try:
        expected_id = tmux_session_id(target, name)
        attached_count = int(attached)
        window_count = int(windows)
        created_at = int(created)
    except (TerminalError, ValueError):
        return None
    if session_id != expected_id or not container_id:
        return None
    return {
        "id": session_id,
        "target": target,
        "name": name,
        "containerId": container_id,
        "shortContainerId": container_id[:12],
        "attached": attached_count,
        "windows": window_count,
        "createdAt": created_at,
    }


def list_terminal_sessions(
    target: str | None = None,
    runner: CaptureRunner = _capture,
) -> list[dict[str, Any]]:
    checked_target = None
    if target is not None:
        tenant, agent = parse_target(target)
        checked_target = f"{tenant}/{agent}"
    result = runner(_tmux_argv("list-sessions", "-F", TMUX_RECORD_FORMAT), check=False)
    if result.returncode != 0:
        if _tmux_missing(result):
            return []
        raise TerminalError(result.stderr.strip() or "tmux list-sessions failed")
    sessions = []
    for line in result.stdout.splitlines():
        record = _parse_tmux_record(line)
        if record is not None and (checked_target is None or record["target"] == checked_target):
            sessions.append(record)
    return sorted(sessions, key=lambda item: (item["target"], item["name"], item["id"]))


def _find_terminal_session(
    target: str,
    name: str,
    runner: CaptureRunner = _capture,
) -> dict[str, Any]:
    session_id = tmux_session_id(target, name)
    result = runner(
        _tmux_argv("display-message", "-p", "-t", session_id, TMUX_RECORD_FORMAT),
        check=False,
    )
    if result.returncode != 0:
        if _tmux_missing(result):
            raise TerminalError(f"terminal session not found: {target}/{name}")
        raise TerminalError(result.stderr.strip() or "tmux display-message failed")
    record = _parse_tmux_record(result.stdout.strip())
    if record is None or record["target"] != target or record["name"] != name:
        raise TerminalError(f"terminal session is not owned by Prizma: {target}/{name}")
    return record


def create_terminal_session(
    target: str,
    name: str,
    command: Sequence[str],
    *,
    user: str | None = None,
    workdir: str | None = None,
    runner: CaptureRunner = _capture,
) -> dict[str, Any]:
    resolved = resolve_target(target, runner)
    checked_target = f"{resolved['tenant']}/{resolved['agent']}"
    checked_name = parse_session_name(name)
    session_id = tmux_session_id(checked_target, checked_name)

    probe = runner(
        _tmux_argv("display-message", "-p", "-t", session_id, TMUX_RECORD_FORMAT),
        check=False,
    )
    if probe.returncode == 0:
        existing = _parse_tmux_record(probe.stdout.strip())
        if existing is None:
            raise TerminalError(f"tmux session name collision is not Prizma-owned: {session_id}")
        raise TerminalError(f"terminal session already exists: {checked_target}/{checked_name}")
    if not _tmux_missing(probe):
        raise TerminalError(probe.stderr.strip() or "tmux session probe failed")

    created = runner(
        _tmux_argv("new-session", "-d", "-s", session_id, "--", "sleep", "60"),
        check=False,
    )
    if created.returncode != 0:
        raise TerminalError(created.stderr.strip() or "tmux new-session failed")

    try:
        metadata = {
            "@prizma_stack": STACK_VALUE,
            "@prizma_target": checked_target,
            "@prizma_name": checked_name,
            "@prizma_container_id": resolved["id"],
        }
        for option, value in metadata.items():
            tagged = runner(
                _tmux_argv("set-option", "-t", session_id, option, value),
                check=False,
            )
            if tagged.returncode != 0:
                raise TerminalError(tagged.stderr.strip() or "tmux metadata setup failed")

        exec_argv = docker_exec_argv(
            resolved["id"],
            command,
            tty=True,
            user=user,
            workdir=workdir,
        )
        started = runner(
            _tmux_argv(
                "respawn-pane", "-k", "-t", f"{session_id}:0.0", "--", *exec_argv
            ),
            check=False,
        )
        if started.returncode != 0:
            raise TerminalError(started.stderr.strip() or "tmux respawn-pane failed")
        return {
            "id": session_id,
            "target": checked_target,
            "name": checked_name,
            "containerId": resolved["id"],
            "shortContainerId": resolved["shortId"],
            "attached": 0,
        }
    except (TerminalError, OSError):
        runner(_tmux_argv("kill-session", "-t", session_id), check=False)
        raise


def attach_terminal_session_argv(target: str, name: str, runner: CaptureRunner = _capture) -> list[str]:
    record = _find_terminal_session(target, name, runner)
    return _tmux_argv("attach-session", "-t", record["id"])


def kill_terminal_session(
    target: str,
    name: str,
    runner: CaptureRunner = _capture,
) -> dict[str, Any]:
    record = _find_terminal_session(target, name, runner)
    result = runner(_tmux_argv("kill-session", "-t", record["id"]), check=False)
    if result.returncode != 0:
        raise TerminalError(result.stderr.strip() or "tmux kill-session failed")
    return {"id": record["id"], "target": record["target"], "name": record["name"], "killed": True}


def _parse_inspect_line(line: str) -> dict[str, Any]:
    try:
        value = json.loads(line)
    except json.JSONDecodeError as exc:
        raise TerminalError("docker inspect returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise TerminalError("docker inspect returned an invalid object")
    return value


def list_managed(runner: CaptureRunner = _capture) -> list[dict[str, Any]]:
    listed = runner(
        ["docker", "ps", "-aq", "--filter", f"label={STACK_LABEL}={STACK_VALUE}"],
        check=False,
    )
    if listed.returncode != 0:
        raise TerminalError(listed.stderr.strip() or "docker ps failed")
    container_ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    if not container_ids:
        return []

    inspected = runner(
        ["docker", "inspect", "--format", "{{json .}}", *container_ids],
        check=False,
    )
    if inspected.returncode != 0:
        raise TerminalError(inspected.stderr.strip() or "docker inspect failed")
    lines = [line for line in inspected.stdout.splitlines() if line.strip()]
    if len(lines) != len(container_ids):
        raise TerminalError("docker inspect returned an incomplete result")

    agents: list[dict[str, Any]] = []
    for line in lines:
        item = _parse_inspect_line(line)
        config = item.get("Config")
        state = item.get("State")
        labels = config.get("Labels") if isinstance(config, dict) else None
        if not isinstance(labels, dict) or not isinstance(state, dict):
            raise TerminalError("docker inspect omitted configuration or state")
        if labels.get(STACK_LABEL) != STACK_VALUE:
            continue
        tenant = labels.get(TENANT_LABEL)
        agent = labels.get(AGENT_LABEL)
        if not isinstance(tenant, str) or not NAME_RE.fullmatch(tenant):
            raise TerminalError("managed container has an invalid tenant label")
        if not isinstance(agent, str) or not NAME_RE.fullmatch(agent):
            raise TerminalError("managed container has an invalid agent label")
        raw_id = item.get("Id")
        if not isinstance(raw_id, str) or not raw_id:
            raise TerminalError("docker inspect omitted the container id")
        raw_name = item.get("Name", "")
        name = raw_name.lstrip("/") if isinstance(raw_name, str) else ""
        status = str(state.get("Status", "unknown"))
        agents.append({
            "target": f"{tenant}/{agent}",
            "tenant": tenant,
            "agent": agent,
            "id": raw_id,
            "shortId": raw_id[:12],
            "name": name,
            "image": config.get("Image"),
            "running": bool(state.get("Running")),
            "status": status,
        })
    return sorted(agents, key=lambda item: (item["tenant"], item["agent"], item["id"]))


def resolve_target(target: str, runner: CaptureRunner = _capture) -> dict[str, Any]:
    tenant, agent = parse_target(target)
    matches = [
        item for item in list_managed(runner)
        if item["tenant"] == tenant and item["agent"] == agent
    ]
    if not matches:
        raise TerminalError(f"managed agent not found: {target}")
    if len(matches) != 1:
        raise TerminalError(f"managed agent identity is ambiguous: {target}")
    if not matches[0]["running"]:
        raise TerminalError(f"managed agent is not running: {target}")
    return matches[0]


def docker_exec_argv(
    container_id: str,
    command: Sequence[str],
    *,
    tty: bool,
    user: str | None = None,
    workdir: str | None = None,
) -> list[str]:
    argv = ["docker", "exec", "-i"]
    if tty:
        argv.append("-t")
    if user is not None:
        argv.extend(("--user", _reject_controls(user, "user")))
    if workdir is not None:
        checked = _reject_controls(workdir, "workdir")
        if not checked.startswith("/"):
            raise TerminalError("workdir must be an absolute container path")
        argv.extend(("--workdir", checked))
    checked_command = []
    for value in command or ["/bin/sh"]:
        if not isinstance(value, str) or "\0" in value:
            raise TerminalError("command contains an invalid value")
        checked_command.append(value)
    return [*argv, container_id, *checked_command]


def _validate_host(value: str) -> str:
    checked = _reject_controls(value, "host")
    if checked.startswith("-") or any(char.isspace() for char in checked):
        raise TerminalError("host must be an SSH destination, not an option")
    return checked


def remote_argv(
    host: str,
    inner: Sequence[str],
    *,
    tty: bool,
    port: int | None = None,
    identity_file: str | None = None,
) -> list[str]:
    argv = ["ssh"]
    if port is not None:
        if not 1 <= port <= 65535:
            raise TerminalError("port must be between 1 and 65535")
        argv.extend(("-p", str(port)))
    if identity_file is not None:
        argv.extend(("-i", _reject_controls(identity_file, "identity file")))
    argv.append("-t" if tty else "-T")
    argv.extend(("--", _validate_host(host), shlex.join(list(inner))))
    return argv


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="prizma-terminal",
        description="List or enter Prizma-managed containers locally or through SSH.",
        allow_abbrev=False,
    )
    parser.add_argument("--host", help="OpenSSH destination, for example user@vps")
    parser.add_argument("--port", type=_bounded_port, help="OpenSSH destination port")
    parser.add_argument("--identity-file", help="private key path passed directly to OpenSSH")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser(
        "list", help="list Prizma-managed agent containers as JSON", allow_abbrev=False
    )
    shell = sub.add_parser(
        "shell", help="open a command or shell inside TENANT/AGENT", allow_abbrev=False
    )
    shell.add_argument("target")
    shell.add_argument("--user", help="container user passed to docker exec")
    shell.add_argument("--workdir", help="absolute working directory inside the container")
    sessions = sub.add_parser(
        "sessions", help="list persistent Prizma terminal sessions as JSON", allow_abbrev=False
    )
    sessions.add_argument("target", nargs="?", help="optional TENANT/AGENT filter")
    new = sub.add_parser(
        "new", help="create a detached persistent terminal session", allow_abbrev=False
    )
    new.add_argument("target")
    new.add_argument("name")
    new.add_argument("--user", help="container user passed to docker exec")
    new.add_argument("--workdir", help="absolute working directory inside the container")
    for action, help_text in (
        ("attach", "attach to a persistent terminal session"),
        ("kill", "terminate a persistent terminal session"),
    ):
        item = sub.add_parser(action, help=help_text, allow_abbrev=False)
        item.add_argument("target")
        item.add_argument("name")
    fleet = sub.add_parser(
        "fleet", help="run an allowlisted fleet lifecycle operation", allow_abbrev=False
    )
    fleet.add_argument("--base-dir")
    fleet_sub = fleet.add_subparsers(dest="fleet_action", required=True)
    fleet_apply = fleet_sub.add_parser("apply", allow_abbrev=False)
    fleet_apply.add_argument("spec_dir")
    fleet_apply.add_argument("--replace", action="store_true")
    fleet_sub.add_parser("list", allow_abbrev=False)
    fleet_sub.add_parser("doctor", allow_abbrev=False)
    fleet_stop = fleet_sub.add_parser("stop", allow_abbrev=False)
    fleet_stop.add_argument("spec_dir", nargs="?")
    fleet_logs = fleet_sub.add_parser("logs", allow_abbrev=False)
    fleet_logs.add_argument("target")
    fleet_logs.add_argument("--tail", type=int, default=200)
    fleet_restart = fleet_sub.add_parser("restart", allow_abbrev=False)
    fleet_restart.add_argument("target")
    fleet_restart.add_argument("--timeout", type=int, default=10)
    return parser


def _fleet_argv(args: argparse.Namespace) -> list[str]:
    argv: list[str] = []
    if args.base_dir is not None:
        argv.extend(("--base-dir", args.base_dir))
    argv.append(args.fleet_action)
    if args.fleet_action == "apply":
        argv.append(args.spec_dir)
        if args.replace:
            argv.append("--replace")
    elif args.fleet_action == "stop":
        if args.spec_dir is not None:
            argv.append(args.spec_dir)
    elif args.fleet_action == "logs":
        argv.extend((args.target, "--tail", str(args.tail)))
    elif args.fleet_action == "restart":
        argv.extend((args.target, "--timeout", str(args.timeout)))
    return argv


def _inner_argv(args: argparse.Namespace, command: Sequence[str]) -> list[str]:
    inner = ["prizma-terminal", args.action]
    if args.action in {"shell", "new"}:
        inner.append(args.target)
        if args.action == "new":
            inner.append(args.name)
        if args.user is not None:
            inner.extend(("--user", args.user))
        if args.workdir is not None:
            inner.extend(("--workdir", args.workdir))
        if command:
            inner.extend(("--", *command))
    elif args.action == "sessions":
        if args.target is not None:
            inner.append(args.target)
    elif args.action in {"attach", "kill"}:
        inner.extend((args.target, args.name))
    elif args.action == "fleet":
        inner.extend(_fleet_argv(args))
    return inner


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: CaptureRunner = _capture,
    session_runner: SessionRunner = _session,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    try:
        raw_argv = list(sys.argv[1:] if argv is None else argv)
        if "--" in raw_argv:
            boundary = raw_argv.index("--")
            control_argv = raw_argv[:boundary]
            command = raw_argv[boundary + 1:]
        else:
            control_argv = raw_argv
            command = []
        args = build_parser().parse_args(control_argv)
        if command and args.action not in {"shell", "new"}:
            raise TerminalError("only shell and new accept a command after --")
        local_tty = bool(stdin.isatty() and stdout.isatty())

        if args.action == "attach" and not local_tty:
            raise TerminalError("attach requires terminal input and output")

        if args.host is not None:
            inner = _inner_argv(args, command)
            ssh_argv = remote_argv(
                args.host,
                inner,
                tty=local_tty if args.action in {"shell", "attach"} else False,
                port=args.port,
                identity_file=args.identity_file,
            )
            return session_runner(ssh_argv)
        if args.port is not None or args.identity_file is not None:
            raise TerminalError("--port and --identity-file require --host")

        if args.action == "fleet":
            return fleetctl.main(
                _fleet_argv(args),
                runner=runner,
                stdout=stdout,
                stderr=stderr,
            )

        if args.action == "list":
            json.dump({"ok": True, "agents": list_managed(runner)}, stdout, indent=2, sort_keys=True)
            stdout.write("\n")
            return 0

        if args.action == "sessions":
            json.dump(
                {"ok": True, "sessions": list_terminal_sessions(args.target, runner)},
                stdout,
                indent=2,
                sort_keys=True,
            )
            stdout.write("\n")
            return 0

        if args.action == "new":
            record = create_terminal_session(
                args.target,
                args.name,
                command,
                user=args.user,
                workdir=args.workdir,
                runner=runner,
            )
            json.dump({"ok": True, "session": record}, stdout, indent=2, sort_keys=True)
            stdout.write("\n")
            return 0

        if args.action == "attach":
            return session_runner(attach_terminal_session_argv(args.target, args.name, runner))

        if args.action == "kill":
            record = kill_terminal_session(args.target, args.name, runner)
            json.dump({"ok": True, "session": record}, stdout, indent=2, sort_keys=True)
            stdout.write("\n")
            return 0

        target = resolve_target(args.target, runner)
        exec_argv = docker_exec_argv(
            target["id"],
            command,
            tty=local_tty,
            user=args.user,
            workdir=args.workdir,
        )
        return session_runner(exec_argv)
    except KeyboardInterrupt:
        return 130
    except (TerminalError, OSError) as exc:
        print(f"prizma-terminal: {exc}", file=stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
