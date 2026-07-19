"""Authenticated local/SSH terminal access to Prizma-managed containers."""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from typing import Any, Callable, Sequence, TextIO

from prizma_agent_stack.agentctl import NAME_RE, STACK_LABEL


TENANT_LABEL = "io.prizma.tenant"
AGENT_LABEL = "io.prizma.agent"
STACK_VALUE = "agent-stack"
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
    sub.add_parser("list", help="list Prizma-managed agent containers as JSON")
    shell = sub.add_parser("shell", help="open a command or shell inside TENANT/AGENT")
    shell.add_argument("target")
    shell.add_argument("--user", help="container user passed to docker exec")
    shell.add_argument("--workdir", help="absolute working directory inside the container")
    return parser


def _inner_argv(args: argparse.Namespace, command: Sequence[str]) -> list[str]:
    inner = ["prizma-terminal", args.action]
    if args.action == "shell":
        inner.append(args.target)
        if args.user is not None:
            inner.extend(("--user", args.user))
        if args.workdir is not None:
            inner.extend(("--workdir", args.workdir))
        if command:
            inner.extend(("--", *command))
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
        if command and args.action != "shell":
            raise TerminalError("only shell accepts a command after --")
        local_tty = bool(stdin.isatty() and stdout.isatty())

        if args.host is not None:
            inner = _inner_argv(args, command)
            ssh_argv = remote_argv(
                args.host,
                inner,
                tty=local_tty if args.action == "shell" else False,
                port=args.port,
                identity_file=args.identity_file,
            )
            return session_runner(ssh_argv)
        if args.port is not None or args.identity_file is not None:
            raise TerminalError("--port and --identity-file require --host")

        if args.action == "list":
            json.dump({"ok": True, "agents": list_managed(runner)}, stdout, indent=2, sort_keys=True)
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
