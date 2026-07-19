from __future__ import annotations

import json
import subprocess
from pathlib import Path

import jsonschema
import pytest
import yaml

from prizma_agent_stack.agentctl import (
    Context,
    SpecError,
    doctor,
    inspect_state,
    main,
    render_plan,
    spawn,
    stop,
    validate_spec,
)


def demo_spec() -> dict:
    return validate_spec(
        {
            "apiVersion": "prizma.agent/v1",
            "tenant": "demo",
            "agent": "alpha",
            "runtime": {
                "adapter": "exec",
                "image": "alpine:3.20",
                "command": ["sh", "-lc", "sleep 3600"],
                "env": {"AGENT_ROLE": "alpha"},
            },
            "bus": {"alias": "alpha", "room": "grp.demo", "url": "ws://127.0.0.1:18791"},
            "ultimateTerminal": {"enabled": False, "workerName": "demo-alpha"},
        }
    )


def completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def inspected(
    plan: dict,
    *,
    running: bool = True,
    fingerprint: str | None = None,
    image_id: str = "sha256:runtime",
) -> str:
    return json.dumps(
        {
            "Image": image_id,
            "State": {
                "Running": running,
                "Status": "running" if running else "exited",
                "Pid": 42 if running else 0,
                "ExitCode": 0,
            },
            "Config": {
                "Image": plan["runtime"]["image"],
                "Labels": {
                    "io.prizma.stack": "agent-stack",
                    "io.prizma.spec-sha256": fingerprint or plan["specFingerprint"],
                    "io.prizma.base-id": next(
                        value.split("=", 1)[1]
                        for index, value in enumerate(plan["dockerArgv"])
                        if index > 0
                        and plan["dockerArgv"][index - 1] == "--label"
                        and value.startswith("io.prizma.base-id=")
                    ),
                },
            },
        }
    )


def test_validate_rejects_identity_drift():
    raw = demo_spec()
    raw["bus"]["alias"] = "beta"
    with pytest.raises(SpecError, match="must equal agent"):
        validate_spec(raw)


def test_validate_rejects_inline_credentials_and_boolean_heartbeat():
    raw = demo_spec()
    raw["runtime"]["env"]["OPENAI_" + "API_KEY"] = "placeholder"
    with pytest.raises(SpecError, match="looks sensitive"):
        validate_spec(raw)

    raw = demo_spec()
    raw["runtime"]["env"]["CLAWBUS_AUTH"] = "inline-value"
    with pytest.raises(SpecError, match="looks sensitive"):
        validate_spec(raw)

    raw = demo_spec()
    raw["doctor"] = {"heartbeat": {"path": "/tmp/alive", "maxAgeSeconds": True}}
    with pytest.raises(SpecError, match="maxAgeSeconds"):
        validate_spec(raw)

    raw = demo_spec()
    raw["secrets"] = {"api-key": "/secrets/one", "api_key": "/secrets/two"}
    with pytest.raises(SpecError, match="same environment variable"):
        validate_spec(raw)

    raw = demo_spec()
    raw["secrets"] = {"clawbus-agent": "/secrets/identity-override"}
    with pytest.raises(SpecError, match="managed environment variable"):
        validate_spec(raw)


def test_public_demo_specs_match_the_canonical_schema():
    repository = Path(__file__).resolve().parents[1]
    schema = json.loads((repository / "contracts/agent-spec.schema.json").read_text(encoding="utf-8"))

    for spec_path in sorted((repository / "specs/demo").glob("*.yaml")):
        jsonschema.validate(yaml.safe_load(spec_path.read_text(encoding="utf-8")), schema)

    invalid_ultimate = yaml.safe_load((repository / "specs/demo/alpha.yaml").read_text(encoding="utf-8"))
    invalid_ultimate["ultimateTerminal"] = {"enabled": True}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(invalid_ultimate, schema)


def test_render_is_deterministic_and_secret_free(tmp_path: Path):
    plan = render_plan(Context(tmp_path), demo_spec())
    assert plan["containerName"] == "prizma-demo-alpha"
    assert plan["dockerArgv"][-4:] == ["alpine:3.20", "sh", "-lc", "sleep 3600"]
    rendered = yaml.safe_dump(plan)
    assert "CLAWBUS_ALIAS=alpha" in rendered
    assert "CLAWBUS_AGENT=alpha" in rendered
    assert "HOME=/agent/home" in rendered
    assert "--workdir" in plan["dockerArgv"]
    assert plan["specFingerprint"] in rendered
    assert "--privileged" not in rendered


def test_render_bridges_secret_files_to_runtime_environment_without_values(tmp_path: Path):
    raw = demo_spec()
    raw["secrets"] = {
        "api-key": "/outside/openai-api-key",
        "clawbus-auth": "/outside/clawbus-auth",
    }
    plan = render_plan(Context(tmp_path), validate_spec(raw))
    rendered = yaml.safe_dump(plan)

    assert "--entrypoint" in plan["dockerArgv"]
    assert "PRIZMA_SECRET_CLAWBUS_AUTH_FILE=/run/secrets/clawbus-auth" in rendered
    assert "CLAWBUS_AUTH_FILE=/run/secrets/clawbus-auth" in rendered
    wrapper = next(item for item in plan["dockerArgv"] if item.startswith("export "))
    assert 'export CLAWBUS_AUTH="$(cat "$PRIZMA_SECRET_CLAWBUS_AUTH_FILE")"' in wrapper
    assert "OPENAI_" + "API_KEY" + "=" not in rendered


def test_spawn_dry_run_never_calls_docker(tmp_path: Path):
    result = spawn(Context(tmp_path, dry_run=True), demo_spec(), lambda *a, **k: (_ for _ in ()).throw(AssertionError()))
    assert result["dryRun"] is True
    assert "docker run" in result["command"]


def test_render_accepts_an_image_override(tmp_path: Path, capsys):
    spec_path = tmp_path / "alpha.yaml"
    spec_path.write_text(yaml.safe_dump(demo_spec()), encoding="utf-8")

    assert main(["render", str(spec_path), "--image", "example/agent@sha256:abc"]) == 0
    output = json.loads(capsys.readouterr().out)

    assert output["runtime"]["image"] == "example/agent@sha256:abc"
    assert output["dockerArgv"][-4] == "example/agent@sha256:abc"


def test_spawn_creates_then_is_idempotent(tmp_path: Path):
    calls: list[list[str]] = []
    inspect_count = 0
    plan = render_plan(Context(tmp_path), demo_spec())

    def runner(argv, check=False):
        nonlocal inspect_count
        calls.append(list(argv))
        if argv[1] == "inspect":
            inspect_count += 1
            if inspect_count == 1:
                return completed(1, stderr="missing")
            return completed(stdout=inspected(plan))
        if argv[1] == "run":
            return completed(stdout="container-id\n")
        raise AssertionError(argv)

    created = spawn(Context(tmp_path), demo_spec(), runner)
    assert created["action"] == "created"
    assert any(call[1] == "run" for call in calls)

    def already(argv, check=False):
        if argv[1:3] == ["image", "inspect"]:
            return completed(stdout="sha256:runtime\n")
        return completed(stdout=inspected(plan))

    unchanged = spawn(Context(tmp_path), demo_spec(), already)
    assert unchanged["action"] == "already-running"
    assert unchanged["changed"] is False


def test_spawn_replaces_only_managed_container_on_spec_drift(tmp_path: Path):
    plan = render_plan(Context(tmp_path), demo_spec())
    calls: list[list[str]] = []
    inspect_count = 0

    def runner(argv, check=False):
        nonlocal inspect_count
        calls.append(list(argv))
        if argv[1] == "inspect":
            if argv[1:3] == ["image", "inspect"]:
                return completed()
            inspect_count += 1
            if inspect_count == 1:
                return completed(stdout=inspected(plan, fingerprint="old-fingerprint"))
            return completed(stdout=inspected(plan))
        if argv[1:3] == ["image", "inspect"]:
            return completed()
        if argv[1:3] == ["rm", "-f"] or argv[1] == "run":
            return completed(stdout="container-id\n")
        raise AssertionError(argv)

    result = spawn(Context(tmp_path, replace=True), demo_spec(), runner)

    assert result["action"] == "replaced"
    assert ["docker", "rm", "-f", "prizma-demo-alpha"] in calls
    assert any(call[1] == "run" for call in calls)


def test_spawn_replaces_a_container_when_mutable_tag_points_to_new_image(tmp_path: Path):
    plan = render_plan(Context(tmp_path), demo_spec())
    inspect_count = 0

    def runner(argv, check=False):
        nonlocal inspect_count
        if argv[1:3] == ["image", "inspect"]:
            return completed(stdout="sha256:new-runtime\n")
        if argv[1] == "inspect":
            inspect_count += 1
            image_id = "sha256:old-runtime" if inspect_count == 1 else "sha256:new-runtime"
            return completed(stdout=inspected(plan, image_id=image_id))
        if argv[1:3] == ["rm", "-f"] or argv[1] == "run":
            return completed(stdout="container-id\n")
        raise AssertionError(argv)

    result = spawn(Context(tmp_path, replace=True), demo_spec(), runner)
    assert result["action"] == "replaced"
    assert result["drift"] == {"spec": False, "image": True}


def test_spawn_refuses_an_unmanaged_name_collision(tmp_path: Path):
    plan = render_plan(Context(tmp_path), demo_spec())
    unmanaged = json.loads(inspected(plan))
    unmanaged["Config"]["Labels"] = {}

    def runner(argv, check=False):
        return completed(stdout=json.dumps(unmanaged))

    with pytest.raises(RuntimeError, match="refusing to manage existing container"):
        spawn(Context(tmp_path), demo_spec(), runner)


def test_spawn_replace_refuses_a_managed_container_from_another_base(tmp_path: Path):
    plan = render_plan(Context(tmp_path), demo_spec())
    foreign = json.loads(inspected(plan))
    foreign["Config"]["Labels"]["io.prizma.base-id"] = "another-base"

    with pytest.raises(RuntimeError, match="another base directory"):
        spawn(
            Context(tmp_path, replace=True),
            demo_spec(),
            lambda argv, check=False: completed(stdout=json.dumps(foreign)),
        )


def test_spawn_fails_when_the_new_container_exits(tmp_path: Path):
    plan = render_plan(Context(tmp_path), demo_spec())
    inspect_count = 0

    def runner(argv, check=False):
        nonlocal inspect_count
        if argv[1] == "inspect":
            inspect_count += 1
            if inspect_count == 1:
                return completed(1, stderr="missing")
            return completed(stdout=inspected(plan, running=False))
        if argv[1] == "run":
            return completed(stdout="container-id\n")
        raise AssertionError(argv)

    with pytest.raises(RuntimeError, match="did not stay running"):
        spawn(Context(tmp_path), demo_spec(), runner)


def test_doctor_and_stop(tmp_path: Path):
    ctx = Context(tmp_path)
    plan = render_plan(ctx, demo_spec())

    def running(argv, check=False):
        if argv[1] == "inspect":
            return completed(stdout=inspected(plan))
        if argv[1] == "stop":
            return completed(stdout="prizma-demo-alpha\n")
        raise AssertionError(argv)

    assert doctor(ctx, demo_spec(), running)["ok"] is True

    transitions = 0

    def stopping(argv, check=False):
        nonlocal transitions
        if argv[1] == "inspect":
            transitions += 1
            running_now = transitions == 1
            return completed(stdout=inspected(plan, running=running_now))
        if argv[1] == "stop":
            return completed(stdout="prizma-demo-alpha\n")
        raise AssertionError(argv)

    result = stop(demo_spec(), runner=stopping)
    assert result["action"] == "stopped"
    assert result["running"] is False


def test_doctor_and_stop_reject_unmanaged_or_stale_containers(tmp_path: Path):
    ctx = Context(tmp_path)
    plan = render_plan(ctx, demo_spec())
    unmanaged = json.loads(inspected(plan))
    unmanaged["Config"]["Labels"] = {}

    def unmanaged_runner(argv, check=False):
        return completed(stdout=json.dumps(unmanaged))

    assert doctor(ctx, demo_spec(), unmanaged_runner)["ok"] is False
    with pytest.raises(RuntimeError, match="refusing to stop unmanaged"):
        stop(demo_spec(), runner=unmanaged_runner)

    with pytest.raises(RuntimeError, match="another base directory"):
        stop(demo_spec(), runner=lambda *args, **kwargs: completed(stdout=inspected(plan)), base_dir=tmp_path / "other")

    def stale_runner(argv, check=False):
        return completed(stdout=inspected(plan, fingerprint="old-fingerprint"))

    result = doctor(ctx, demo_spec(), stale_runner)
    assert result["ok"] is False
    assert result["checks"]["specFingerprint"]["ok"] is False

    def missing_runner(argv, check=False):
        return completed(returncode=1, stderr="missing")

    missing = doctor(ctx, demo_spec(), missing_runner)
    assert missing["ok"] is False
    assert missing["checks"]["container"]["status"] == "missing"


def test_inspect_state_does_not_report_daemon_failure_as_missing():
    def unavailable(argv, check=False):
        return completed(returncode=1, stderr="Cannot connect to the Docker daemon")

    with pytest.raises(RuntimeError, match="Cannot connect"):
        inspect_state("prizma-demo-alpha", unavailable)


def test_doctor_heartbeat_is_managed_and_part_of_drift(tmp_path: Path):
    raw = demo_spec()
    raw["doctor"] = {
        "heartbeat": {"path": "/agent/state/heartbeat", "maxAgeSeconds": 30}
    }
    spec = validate_spec(raw)
    plan = render_plan(Context(tmp_path), spec)

    assert "PRIZMA_HEARTBEAT_PATH=/agent/state/heartbeat" in plan["dockerArgv"]
    assert "PRIZMA_HEARTBEAT_SECONDS=10" in plan["dockerArgv"]

    changed = demo_spec()
    changed["doctor"] = {
        "heartbeat": {"path": "/agent/state/heartbeat", "maxAgeSeconds": 60}
    }
    assert render_plan(Context(tmp_path), validate_spec(changed))["specFingerprint"] != plan["specFingerprint"]
