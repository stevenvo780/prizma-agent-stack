"""Small, deterministic Docker lifecycle CLI for public agent specs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

import yaml


API_VERSION = "prizma.agent/v1"
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
ENV_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
SECRET_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,63}$")
ADAPTERS = frozenset({"exec", "claude", "codex", "openclaw"})
Runner = Callable[..., subprocess.CompletedProcess[str]]
STACK_LABEL = "io.prizma.stack"
FINGERPRINT_LABEL = "io.prizma.spec-sha256"
BASE_ID_LABEL = "io.prizma.base-id"
RESERVED_ENV = frozenset({
    "HOME",
    "PRIZMA_AGENT",
    "PRIZMA_TENANT",
    "PRIZMA_RUNTIME_ADAPTER",
    "PRIZMA_HEARTBEAT_PATH",
    "PRIZMA_HEARTBEAT_SECONDS",
    "CLAWBUS_AGENT",
    "CLAWBUS_ALIAS",
    "CLAWBUS_ROOM",
    "CLAWBUS_BROKER_URL",
    "NEXUS_URL",
    "WORKER_NAME",
})
SENSITIVE_ENV_RE = re.compile(
    r"(?:^|_)(?:API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|COOKIE|CREDENTIALS?|PAT|PRIVATE_KEY|ACCESS_KEY|AUTH(?:ORIZATION)?|DATABASE_URL|DSN)(?:$|_)"
)


class SpecError(ValueError):
    """Raised when an agent spec is invalid."""


@dataclass(frozen=True)
class Context:
    base_dir: Path
    dry_run: bool = False
    replace: bool = False


def _require_mapping(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SpecError(f"{field} must be an object")
    return value


def _reject_unknown(mapping: dict[str, Any], allowed: set[str], field: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise SpecError(f"{field} has unknown fields: {', '.join(unknown)}")


def _name(value: Any, field: str) -> str:
    if not isinstance(value, str) or not NAME_RE.fullmatch(value):
        raise SpecError(f"{field} must match {NAME_RE.pattern}")
    return value


def load_spec(path: str | os.PathLike[str]) -> dict[str, Any]:
    spec_path = Path(path)
    try:
        raw = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SpecError(f"spec not found: {spec_path}") from exc
    except yaml.YAMLError as exc:
        raise SpecError(f"invalid YAML: {exc}") from exc
    return validate_spec(raw)


def validate_spec(raw: Any) -> dict[str, Any]:
    spec = _require_mapping(raw, "spec")
    _reject_unknown(
        spec,
        {"apiVersion", "tenant", "agent", "runtime", "bus", "ultimateTerminal", "secrets", "doctor"},
        "spec",
    )
    if spec.get("apiVersion") != API_VERSION:
        raise SpecError(f"apiVersion must be {API_VERSION}")

    tenant = _name(spec.get("tenant"), "tenant")
    agent = _name(spec.get("agent"), "agent")

    runtime = _require_mapping(spec.get("runtime"), "runtime")
    _reject_unknown(runtime, {"adapter", "image", "command", "env", "network"}, "runtime")
    adapter = runtime.get("adapter")
    if adapter not in ADAPTERS:
        raise SpecError(f"runtime.adapter must be one of: {', '.join(sorted(ADAPTERS))}")
    image = runtime.get("image")
    if (
        not isinstance(image, str)
        or not image.strip()
        or len(image) > 512
        or any(c in image for c in "\r\n\0")
    ):
        raise SpecError("runtime.image must be a non-empty OCI image reference")
    command = runtime.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(x, str) and x for x in command):
        raise SpecError("runtime.command must be a non-empty string array")
    network = runtime.get("network")
    if network is not None and (
        not isinstance(network, str)
        or not re.fullmatch(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$", network)
    ):
        raise SpecError("runtime.network must be a Docker network name or mode")
    env = runtime.get("env", {})
    if not isinstance(env, dict):
        raise SpecError("runtime.env must be an object")
    for key, value in env.items():
        if not isinstance(key, str) or not ENV_RE.fullmatch(key):
            raise SpecError(f"invalid runtime.env key: {key!r}")
        if not isinstance(value, str):
            raise SpecError(f"runtime.env.{key} must be a string")
        if key in RESERVED_ENV:
            raise SpecError(f"runtime.env.{key} is managed by agentctl")
        if SENSITIVE_ENV_RE.search(key):
            if not key.endswith("_FILE") or not value.startswith("/run/secrets/"):
                raise SpecError(
                    f"runtime.env.{key} looks sensitive; mount it through secrets and use a *_FILE path"
                )

    bus = _require_mapping(spec.get("bus"), "bus")
    _reject_unknown(bus, {"alias", "room", "url"}, "bus")
    alias = _name(bus.get("alias"), "bus.alias")
    if alias != agent:
        raise SpecError("bus.alias must equal agent so identity is stable across the stack")
    room = bus.get("room")
    if not isinstance(room, str) or not re.fullmatch(r"^[a-z][a-z0-9._-]{0,127}$", room):
        raise SpecError("bus.room has an invalid value")
    url = bus.get("url")
    if not isinstance(url, str) or not re.fullmatch(r"^wss?://\S+$", url):
        raise SpecError("bus.url must be a ws:// or wss:// URL")

    ultimate = spec.get("ultimateTerminal", {})
    ultimate = _require_mapping(ultimate, "ultimateTerminal")
    _reject_unknown(ultimate, {"enabled", "workerName", "nexusUrl", "labels"}, "ultimateTerminal")
    if "enabled" in ultimate and not isinstance(ultimate["enabled"], bool):
        raise SpecError("ultimateTerminal.enabled must be a boolean")
    if "workerName" in ultimate and (
        not isinstance(ultimate["workerName"], str)
        or not ultimate["workerName"].strip()
        or len(ultimate["workerName"]) > 128
    ):
        raise SpecError("ultimateTerminal.workerName must be a non-empty string up to 128 characters")
    if "nexusUrl" in ultimate and (
        not isinstance(ultimate["nexusUrl"], str)
        or not re.fullmatch(r"^https?://\S+$", ultimate["nexusUrl"])
    ):
        raise SpecError("ultimateTerminal.nexusUrl must be an http(s) URL")
    if ultimate.get("enabled"):
        if "workerName" not in ultimate:
            raise SpecError("ultimateTerminal.workerName is required when enabled")
        if "nexusUrl" not in ultimate:
            raise SpecError("ultimateTerminal.nexusUrl is required when enabled")
    labels = ultimate.get("labels", {})
    if not isinstance(labels, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in labels.items()):
        raise SpecError("ultimateTerminal.labels must be a string map")
    invalid_labels = sorted(key for key in labels if not re.fullmatch(r"^[A-Za-z0-9._-]+$", key))
    if invalid_labels:
        raise SpecError(f"ultimateTerminal.labels has invalid keys: {', '.join(invalid_labels)}")

    secrets = spec.get("secrets", {})
    if not isinstance(secrets, dict):
        raise SpecError("secrets must be an object")
    normalized_secrets: dict[str, str] = {}
    generated_secret_envs: dict[str, str] = {}
    for key, value in secrets.items():
        if not isinstance(key, str) or not SECRET_RE.fullmatch(key):
            raise SpecError(f"invalid secret name: {key!r}")
        if not isinstance(value, str) or "\0" in value or not Path(value).is_absolute():
            raise SpecError(f"secrets.{key} must be an absolute file path")
        generated_names = (
            _secret_env_name(key),
            _secret_value_env_name(key),
            f"{_secret_value_env_name(key)}_FILE",
        )
        for generated_env in generated_names:
            if generated_env in RESERVED_ENV:
                raise SpecError(
                    f"secret {key!r} would overwrite agentctl-managed environment variable {generated_env}"
                )
            if generated_env in env:
                raise SpecError(
                    f"secret {key!r} collides with runtime.env.{generated_env}"
                )
            if generated_env in generated_secret_envs:
                raise SpecError(
                    f"secret names {generated_secret_envs[generated_env]!r} and {key!r} map to the same environment variable"
                )
            generated_secret_envs[generated_env] = key
        normalized_secrets[key] = value

    doctor = spec.get("doctor", {})
    doctor = _require_mapping(doctor, "doctor")
    _reject_unknown(doctor, {"heartbeat"}, "doctor")
    heartbeat = doctor.get("heartbeat")
    if heartbeat is not None:
        heartbeat = _require_mapping(heartbeat, "doctor.heartbeat")
        _reject_unknown(heartbeat, {"path", "maxAgeSeconds"}, "doctor.heartbeat")
        hb_path = heartbeat.get("path")
        max_age = heartbeat.get("maxAgeSeconds")
        if not isinstance(hb_path, str) or "\0" in hb_path or not Path(hb_path).is_absolute():
            raise SpecError("doctor.heartbeat.path must be absolute inside the container")
        if isinstance(max_age, bool) or not isinstance(max_age, int) or not 1 <= max_age <= 86400:
            raise SpecError("doctor.heartbeat.maxAgeSeconds must be between 1 and 86400")

    return {
        "apiVersion": API_VERSION,
        "tenant": tenant,
        "agent": agent,
        "runtime": {
            "adapter": adapter,
            "image": image.strip(),
            "command": list(command),
            "env": dict(env),
            **({"network": network} if network is not None else {}),
        },
        "bus": {"alias": alias, "room": room, "url": url},
        "ultimateTerminal": dict(ultimate),
        "secrets": normalized_secrets,
        "doctor": dict(doctor),
    }


def container_name(spec: dict[str, Any]) -> str:
    return f"prizma-{spec['tenant']}-{spec['agent']}"


def runtime_paths(ctx: Context, spec: dict[str, Any]) -> dict[str, Path]:
    root = (ctx.base_dir / "tenants" / spec["tenant"] / "agents" / spec["agent"]).resolve()
    return {name: root / name for name in ("home", "workspace", "state", "logs")}


def base_id(base_dir: Path) -> str:
    return hashlib.sha256(str(base_dir.expanduser().resolve()).encode("utf-8")).hexdigest()[:16]


def _secret_env_name(name: str) -> str:
    return "PRIZMA_SECRET_" + re.sub(r"[^A-Za-z0-9]", "_", name).upper() + "_FILE"


def _secret_value_env_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", name).upper()


def render_plan(ctx: Context, spec: dict[str, Any], *, check_secrets: bool = False) -> dict[str, Any]:
    name = container_name(spec)
    paths = runtime_paths(ctx, spec)
    env: dict[str, str] = {
        **spec["runtime"]["env"],
        "HOME": "/agent/home",
        "PRIZMA_AGENT": spec["agent"],
        "PRIZMA_TENANT": spec["tenant"],
        "PRIZMA_RUNTIME_ADAPTER": spec["runtime"]["adapter"],
        "CLAWBUS_AGENT": spec["bus"]["alias"],
        "CLAWBUS_ALIAS": spec["bus"]["alias"],
        "CLAWBUS_ROOM": spec["bus"]["room"],
        "CLAWBUS_BROKER_URL": spec["bus"]["url"],
    }
    ultimate = spec["ultimateTerminal"]
    if ultimate.get("enabled"):
        env["NEXUS_URL"] = ultimate["nexusUrl"]
        env["WORKER_NAME"] = ultimate["workerName"]
    heartbeat = spec["doctor"].get("heartbeat")
    if heartbeat:
        env["PRIZMA_HEARTBEAT_PATH"] = heartbeat["path"]
        env["PRIZMA_HEARTBEAT_SECONDS"] = str(
            max(1, min(30, heartbeat["maxAgeSeconds"] // 3))
        )

    desired = {
        "schemaVersion": 1,
        "baseId": base_id(ctx.base_dir),
        "identity": {"tenant": spec["tenant"], "agent": spec["agent"]},
        "runtime": spec["runtime"],
        "bus": spec["bus"],
        "ultimateTerminal": spec["ultimateTerminal"],
        "doctor": spec["doctor"],
        "paths": {key: str(value) for key, value in paths.items()},
        "secrets": dict(spec["secrets"]),
        "environment": env,
    }
    fingerprint = hashlib.sha256(
        json.dumps(desired, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    argv = [
        "docker", "run", "-d", "--name", name,
        "--restart", "unless-stopped",
        "--workdir", "/agent/workspace",
        "--label", f"{STACK_LABEL}=agent-stack",
        "--label", f"{FINGERPRINT_LABEL}={fingerprint}",
        "--label", f"{BASE_ID_LABEL}={base_id(ctx.base_dir)}",
        "--label", f"io.prizma.tenant={spec['tenant']}",
        "--label", f"io.prizma.agent={spec['agent']}",
    ]
    if spec["runtime"].get("network"):
        argv.extend(("--network", spec["runtime"]["network"]))
    for key in sorted(env):
        argv.extend(("--env", f"{key}={env[key]}"))
    for key, path in sorted(paths.items()):
        argv.extend(("--mount", f"type=bind,src={path},dst=/agent/{key}"))
    for secret_name, source in sorted(spec["secrets"].items()):
        source_path = Path(source)
        if check_secrets and (not source_path.is_file() or source_path.is_symlink()):
            raise SpecError(f"secret file is missing or unsafe: {source_path}")
        target = f"/run/secrets/{secret_name}"
        file_env = _secret_env_name(secret_name)
        value_env = _secret_value_env_name(secret_name)
        argv.extend(("--mount", f"type=bind,src={source_path},dst={target},readonly"))
        argv.extend(("--env", f"{file_env}={target}"))
        argv.extend(("--env", f"{value_env}_FILE={target}"))
    if spec["secrets"]:
        argv.extend(("--entrypoint", "/bin/sh"))
    argv.append(spec["runtime"]["image"])
    if spec["secrets"]:
        exports = []
        for secret_name in sorted(spec["secrets"]):
            file_env = _secret_env_name(secret_name)
            value_env = _secret_value_env_name(secret_name)
            exports.append(f'export {value_env}="$(cat "${file_env}")"')
        wrapper = "; ".join(exports) + '; exec "$@"'
        argv.extend(("-lc", wrapper, "prizma-secret-entrypoint", *spec["runtime"]["command"]))
    else:
        argv.extend(spec["runtime"]["command"])

    return {
        "schemaVersion": 1,
        "containerName": name,
        "identity": {"tenant": spec["tenant"], "agent": spec["agent"]},
        "runtime": {"adapter": spec["runtime"]["adapter"], "image": spec["runtime"]["image"]},
        "bus": spec["bus"],
        "ultimateTerminal": spec["ultimateTerminal"],
        "paths": {key: str(value) for key, value in paths.items()},
        "specFingerprint": fingerprint,
        "dockerArgv": argv,
    }


def _run(argv: Sequence[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(argv), check=check, text=True, capture_output=True)


def inspect_state(name: str, runner: Runner = _run) -> dict[str, Any]:
    result = runner(["docker", "inspect", "--format", "{{json .}}", name], check=False)
    if result.returncode != 0:
        error = result.stderr.strip()
        missing_markers = ("missing", "no such object", "no such container")
        if error and not any(marker in error.lower() for marker in missing_markers):
            raise RuntimeError(error)
        return {
            "name": name,
            "exists": False,
            "running": False,
            "status": "missing",
            "pid": 0,
            "exitCode": 0,
            "startedAt": None,
            "image": None,
            "imageId": None,
            "labels": {},
            "health": None,
            "oomKilled": False,
            "restartCount": 0,
        }
    try:
        inspected = json.loads(result.stdout.strip())
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"docker inspect returned invalid JSON for {name}") from exc
    if not isinstance(inspected, dict):
        raise RuntimeError(f"docker inspect returned an invalid object for {name}")
    state = inspected.get("State", inspected)
    config = inspected.get("Config", {})
    labels = config.get("Labels", {}) if isinstance(config, dict) else {}
    if not isinstance(state, dict) or not isinstance(labels, dict):
        raise RuntimeError(f"docker inspect returned invalid state for {name}")
    return {
        "name": name,
        "exists": True,
        "running": bool(state.get("Running")),
        "status": str(state.get("Status", "unknown")),
        "pid": int(state.get("Pid", 0) or 0),
        "exitCode": int(state.get("ExitCode", 0) or 0),
        "startedAt": state.get("StartedAt"),
        "image": config.get("Image") if isinstance(config, dict) else None,
        "imageId": inspected.get("Image") if isinstance(inspected.get("Image"), str) else None,
        "labels": labels,
        "health": (
            state.get("Health", {}).get("Status")
            if isinstance(state.get("Health"), dict)
            else None
        ),
        "oomKilled": bool(state.get("OOMKilled")),
        "restartCount": int(inspected.get("RestartCount", 0) or 0),
    }


def spawn(ctx: Context, spec: dict[str, Any], runner: Runner = _run) -> dict[str, Any]:
    plan = render_plan(ctx, spec, check_secrets=not ctx.dry_run)
    if ctx.dry_run:
        return {"changed": False, "dryRun": True, **plan, "command": shlex.join(plan["dockerArgv"])}
    for path in runtime_paths(ctx, spec).values():
        path.mkdir(parents=True, exist_ok=True)
    current = inspect_state(plan["containerName"], runner)
    if current["exists"]:
        labels = current["labels"]
        if labels.get(STACK_LABEL) != "agent-stack":
            raise RuntimeError(
                f"refusing to manage existing container {plan['containerName']} without {STACK_LABEL}=agent-stack"
            )
        if labels.get(BASE_ID_LABEL) != base_id(ctx.base_dir):
            raise RuntimeError(
                f"refusing to manage existing container {plan['containerName']} "
                "owned by another base directory"
            )
        desired_image = runner(
            ["docker", "image", "inspect", "--format", "{{.Id}}", spec["runtime"]["image"]],
            check=False,
        )
        desired_image_id = desired_image.stdout.strip() if desired_image.returncode == 0 else None
        image_drift = bool(
            desired_image_id
            and current.get("imageId")
            and desired_image_id != current["imageId"]
        )
        fingerprint_drift = labels.get(FINGERPRINT_LABEL) != plan["specFingerprint"]
        if fingerprint_drift or image_drift:
            if not ctx.replace:
                raise RuntimeError(
                    f"spec or image drift detected for {plan['containerName']}; "
                    "rerun spawn with --replace to recreate it"
                )
            if desired_image.returncode != 0:
                pulled = runner(["docker", "pull", spec["runtime"]["image"]], check=False)
                if pulled.returncode != 0:
                    raise RuntimeError(pulled.stderr.strip() or "docker pull failed before replacing the container")
            removed = runner(["docker", "rm", "-f", plan["containerName"]], check=False)
            if removed.returncode != 0:
                raise RuntimeError(removed.stderr.strip() or "docker rm failed while reconciling spec drift")
            result = runner(plan["dockerArgv"], check=False)
            if result.returncode != 0:
                raise RuntimeError(result.stderr.strip() or "docker run failed after reconciling spec drift")
            reconciled = inspect_state(plan["containerName"], runner)
            if not reconciled["running"]:
                raise RuntimeError(
                    f"replacement container {plan['containerName']} did not stay running (status={reconciled['status']})"
                )
            return {
                "changed": True,
                "action": "replaced",
                "drift": {
                    "spec": fingerprint_drift,
                    "image": image_drift,
                },
                "containerId": result.stdout.strip(),
                **reconciled,
            }
        if current["running"]:
            return {"changed": False, "action": "already-running", **current}
        result = runner(["docker", "start", plan["containerName"]], check=False)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "docker start failed")
        started = inspect_state(plan["containerName"], runner)
        if not started["running"]:
            raise RuntimeError(
                f"container {plan['containerName']} did not stay running after start (status={started['status']})"
            )
        return {"changed": True, "action": "started", **started}
    result = runner(plan["dockerArgv"], check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "docker run failed")
    created = inspect_state(plan["containerName"], runner)
    if not created["running"]:
        raise RuntimeError(
            f"container {plan['containerName']} did not stay running (status={created['status']})"
        )
    return {"changed": True, "action": "created", "containerId": result.stdout.strip(), **created}


def doctor(ctx: Context, spec: dict[str, Any], runner: Runner = _run) -> dict[str, Any]:
    plan = render_plan(ctx, spec)
    state = inspect_state(container_name(spec), runner)
    checks: dict[str, Any] = {"container": {"ok": state["running"], "status": state["status"]}}
    if state.get("health") is not None:
        checks["dockerHealth"] = {
            "ok": state["health"] == "healthy",
            "status": state["health"],
        }
    checks["runtimeStability"] = {
        "ok": not state.get("oomKilled", False),
        "oomKilled": state.get("oomKilled", False),
        "restartCount": state.get("restartCount", 0),
    }
    checks["managed"] = {
        "ok": state["exists"] and state["labels"].get(STACK_LABEL) == "agent-stack"
    }
    checks["specFingerprint"] = {
        "ok": state["exists"]
        and state["labels"].get(FINGERPRINT_LABEL) == plan["specFingerprint"],
        "expected": plan["specFingerprint"],
        "actual": state["labels"].get(FINGERPRINT_LABEL) if state["exists"] else None,
    }
    heartbeat = spec["doctor"].get("heartbeat")
    if heartbeat and state["running"]:
        result = runner(
            ["docker", "exec", state["name"], "stat", "-c", "%Y", heartbeat["path"]],
            check=False,
        )
        age: float | None = None
        if result.returncode == 0:
            try:
                age = max(0.0, time.time() - float(result.stdout.strip()))
            except ValueError:
                age = None
        checks["heartbeat"] = {
            "ok": age is not None and age <= heartbeat["maxAgeSeconds"],
            "ageSeconds": age,
            "maxAgeSeconds": heartbeat["maxAgeSeconds"],
        }
    ok = all(check["ok"] for check in checks.values())
    return {"ok": ok, "name": state["name"], "checks": checks}


def stop(
    spec: dict[str, Any],
    *,
    dry_run: bool = False,
    runner: Runner = _run,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    name = container_name(spec)
    if dry_run:
        return {"changed": False, "dryRun": True, "name": name, "command": f"docker stop {shlex.quote(name)}"}
    state = inspect_state(name, runner)
    if not state["exists"]:
        return {"changed": False, "action": "already-stopped", **state}
    if state["labels"].get(STACK_LABEL) != "agent-stack":
        raise RuntimeError(f"refusing to stop unmanaged container {name}")
    if base_dir is not None and state["labels"].get(BASE_ID_LABEL) != base_id(base_dir):
        raise RuntimeError(f"refusing to stop container {name} owned by another base directory")
    if not state["running"]:
        return {"changed": False, "action": "already-stopped", **state}
    result = runner(["docker", "stop", name], check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "docker stop failed")
    return {"changed": True, "action": "stopped", **inspect_state(name, runner)}


def _print(value: Any, fmt: str) -> None:
    if fmt == "json":
        print(json.dumps(value, indent=2, sort_keys=True))
    else:
        print(yaml.safe_dump(value, sort_keys=True).rstrip())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentctl", description="Manage one agent container from a public spec")
    parser.add_argument("--base-dir", default=os.getenv("AGENTCTL_BASE_DIR", ".runtime"))
    parser.add_argument("--dry-run", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("validate", "render", "spawn", "status", "doctor", "stop"):
        item = sub.add_parser(command)
        item.add_argument("spec")
        if command in {"render", "spawn", "status", "doctor", "stop"}:
            item.add_argument("--format", choices=("json", "yaml"), default="json")
        if command in {"render", "spawn"}:
            item.add_argument("--image", help="override runtime.image without editing the spec")
            item.add_argument("--network", help="override runtime.network without editing the spec")
        if command == "spawn":
            item.add_argument("--replace", action="store_true", help="recreate a managed container when spec drift is detected")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        spec = load_spec(args.spec)
        if getattr(args, "image", None) is not None:
            override = args.image
            if not override.strip() or len(override) > 512 or any(c in override for c in "\r\n\0"):
                raise SpecError("--image must be a non-empty OCI image reference")
            spec["runtime"]["image"] = override.strip()
        if getattr(args, "network", None) is not None:
            network_override = args.network
            if not re.fullmatch(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$", network_override):
                raise SpecError("--network must be a Docker network name or mode")
            spec["runtime"]["network"] = network_override
        ctx = Context(
            Path(args.base_dir).expanduser().resolve(),
            dry_run=args.dry_run,
            replace=getattr(args, "replace", False),
        )
        if args.command == "validate":
            _print({"ok": True, "spec": str(Path(args.spec)), "containerName": container_name(spec)}, "json")
            return 0
        fmt = args.format
        if args.command == "render":
            result = render_plan(ctx, spec)
        elif args.command == "spawn":
            result = spawn(ctx, spec)
        elif args.command == "status":
            result = inspect_state(container_name(spec))
        elif args.command == "doctor":
            result = doctor(ctx, spec)
            _print(result, fmt)
            return 0 if result["ok"] else 1
        else:
            result = stop(spec, dry_run=ctx.dry_run, base_dir=ctx.base_dir)
        _print(result, fmt)
        return 0
    except (SpecError, RuntimeError, OSError) as exc:
        print(f"agentctl: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
