from __future__ import annotations

from contextlib import contextmanager
import io
import json
from pathlib import Path
import subprocess

import pytest
import yaml

from prizma_agent_stack import fleetctl


def completed(code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def raw_spec(tenant="demo", agent="alpha"):
    return {
        "apiVersion": "prizma.agent/v1",
        "tenant": tenant,
        "agent": agent,
        "runtime": {
            "adapter": "exec",
            "image": "alpine:3.20",
            "command": ["sh", "-lc", "sleep 3600"],
            "env": {"AGENT_ROLE": agent},
        },
        "bus": {"alias": agent, "room": "grp.demo", "url": "ws://127.0.0.1:18791"},
    }


def write_spec(directory: Path, name: str, value: dict):
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(value), encoding="utf-8")
    return path


def docker_item(
    tenant="demo",
    agent="alpha",
    *,
    identifier=None,
    stack="agent-stack",
    running=True,
    base_id="test-base",
):
    identifier = identifier or agent[0] * 64
    return {
        "Id": identifier,
        "Name": f"/prizma-{tenant}-{agent}",
        "Config": {
            "Image": "example/agent@sha256:abc",
            "Labels": {
                "io.prizma.stack": stack,
                "io.prizma.base-id": base_id,
                "io.prizma.tenant": tenant,
                "io.prizma.agent": agent,
            },
        },
        "State": {"Running": running, "Status": "running" if running else "exited"},
    }


def test_apply_validates_every_spec_before_docker_or_spawn(tmp_path):
    specs = tmp_path / "specs"
    write_spec(specs, "alpha.yaml", raw_spec())
    invalid = raw_spec(agent="beta")
    invalid["bus"]["alias"] = "wrong"
    write_spec(specs, "beta.yaml", invalid)
    calls = []

    with pytest.raises(fleetctl.FleetError, match="beta.yaml") as error:
        fleetctl.apply_directory(
            tmp_path / "runtime",
            specs,
            runner=lambda *args, **kwargs: calls.append(args) or completed(),
            spawner=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("spawned")),
        )

    assert error.value.code == "invalid_spec"
    assert calls == []
    assert not (tmp_path / "runtime/.fleet/desired.json").exists()


def test_apply_is_ordered_durable_and_never_prunes(tmp_path):
    specs = tmp_path / "specs"
    write_spec(specs, "z-beta.yaml", raw_spec(tenant="zeta", agent="beta"))
    write_spec(specs, "a-gamma.yaml", raw_spec(agent="gamma"))
    write_spec(specs, "b-alpha.yaml", raw_spec(agent="alpha"))
    spawn_order = []
    docker_calls = []

    def runner(argv, check=False):
        docker_calls.append(list(argv))
        assert argv[:2] == ["docker", "info"]
        return completed(stdout='"29.6.1"')

    def spawner(ctx, spec, runner_arg):
        assert ctx.base_dir == (tmp_path / "runtime")
        assert runner_arg is runner
        spawn_order.append(f"{spec['tenant']}/{spec['agent']}")
        return {"changed": True, "action": "created"}

    result = fleetctl.apply_directory(tmp_path / "runtime", specs, runner=runner, spawner=spawner)

    assert spawn_order == ["demo/alpha", "demo/gamma", "zeta/beta"]
    assert [item["target"] for item in result["agents"]] == spawn_order
    assert result["pruned"] is False
    assert all(call[:2] != ["docker", "rm"] for call in docker_calls)
    state = json.loads((tmp_path / "runtime/.fleet/desired.json").read_text(encoding="utf-8"))
    assert [item["spec"]["agent"] for item in state["agents"]] == ["alpha", "gamma", "beta"]


def test_failed_apply_persists_intent_and_reports_partial_progress(tmp_path):
    specs = tmp_path / "specs"
    write_spec(specs, "alpha.yaml", raw_spec())
    base = tmp_path / "runtime"
    fleetctl.apply_directory(
        base,
        specs,
        runner=lambda argv, check=False: completed(),
        spawner=lambda *args: {"changed": True, "action": "created"},
    )
    write_spec(specs, "beta.yaml", raw_spec(agent="beta"))

    def failing(ctx, spec, runner):
        if spec["agent"] == "beta":
            raise RuntimeError("synthetic failure")
        return {"changed": False, "action": "already-running"}

    with pytest.raises(fleetctl.FleetError) as error:
        fleetctl.apply_directory(base, specs, runner=lambda argv, check=False: completed(), spawner=failing)
    assert error.value.code == "apply_failed"
    details = error.value.payload()["error"]["details"]
    assert details["failedTarget"] == "demo/beta"
    assert [item["target"] for item in details["applied"]] == ["demo/alpha"]
    desired = json.loads((base / ".fleet/desired.json").read_text(encoding="utf-8"))
    assert [item["spec"]["agent"] for item in desired["agents"]] == ["alpha", "beta"]


def test_list_is_filtered_and_deterministic(tmp_path):
    expected_base = fleetctl.agentctl.base_id(tmp_path / "runtime")
    items = [
        docker_item("zeta", "beta", identifier="b" * 64, base_id=expected_base),
        docker_item("demo", "alpha", identifier="a" * 64, base_id=expected_base),
        docker_item("demo", "ignored", identifier="c" * 64, stack="other", base_id=expected_base),
        docker_item("other", "base", identifier="d" * 64, base_id="another-base"),
    ]

    def runner(argv, check=False):
        if argv[1] == "info":
            return completed()
        if argv[1:3] == ["ps", "-aq"]:
            return completed(stdout="one\ntwo\nthree\nfour\n")
        if argv[1] == "inspect":
            return completed(stdout="\n".join(json.dumps(item) for item in items))
        raise AssertionError(argv)

    result = fleetctl.list_managed(tmp_path / "runtime", runner=runner)
    assert [item["target"] for item in result["agents"]] == ["demo/alpha", "zeta/beta"]
    assert result["count"] == 2


@pytest.mark.parametrize("failure", [OSError("missing docker"), completed(1, stderr="permission denied")])
def test_docker_failure_is_clear_and_never_an_empty_fleet(tmp_path, failure):
    def runner(argv, check=False):
        if isinstance(failure, BaseException):
            raise failure
        return failure

    with pytest.raises(fleetctl.FleetError) as error:
        fleetctl.list_managed(tmp_path / "runtime", runner=runner)
    assert error.value.code == "docker_unavailable"
    assert "unavailable" in error.value.message


def test_doctor_aggregates_all_durable_specs(tmp_path):
    specs = tmp_path / "specs"
    write_spec(specs, "beta.yaml", raw_spec(agent="beta"))
    write_spec(specs, "alpha.yaml", raw_spec(agent="alpha"))
    base = tmp_path / "runtime"
    fleetctl.apply_directory(
        base,
        specs,
        runner=lambda argv, check=False: completed(),
        spawner=lambda *args: {"changed": True, "action": "created"},
    )

    def doctor(ctx, spec, runner):
        healthy = spec["agent"] == "alpha"
        return {"ok": healthy, "checks": {"container": {"ok": healthy}}}

    result = fleetctl.doctor_fleet(
        base,
        runner=lambda argv, check=False: completed(),
        doctor_fn=doctor,
    )
    assert result["ok"] is False
    assert [item["target"] for item in result["agents"]] == ["demo/alpha", "demo/beta"]
    assert [item["ok"] for item in result["agents"]] == [True, False]


def test_stop_uses_desired_order_and_same_fleet_lock(tmp_path):
    specs = tmp_path / "specs"
    write_spec(specs, "beta.yaml", raw_spec(agent="beta"))
    write_spec(specs, "alpha.yaml", raw_spec(agent="alpha"))
    stopped = []

    def stopper(spec, *, runner, base_dir):
        assert base_dir == tmp_path / "runtime"
        stopped.append(spec["agent"])
        return {"changed": True, "action": "stopped"}

    result = fleetctl.stop_fleet(
        tmp_path / "runtime",
        specs,
        runner=lambda argv, check=False: completed(),
        stopper=stopper,
    )
    assert stopped == ["alpha", "beta"]
    assert result["command"] == "stop"
    assert result["count"] == 2


def test_logs_resolves_owned_id_and_returns_bounded_output(tmp_path):
    item = docker_item(
        identifier="d" * 64,
        base_id=fleetctl.agentctl.base_id(tmp_path / "runtime"),
    )
    calls = []

    def runner(argv, check=False):
        calls.append(list(argv))
        if argv[1] == "info":
            return completed()
        if argv[1:3] == ["ps", "-aq"]:
            return completed(stdout="id\n")
        if argv[1] == "inspect":
            return completed(stdout=json.dumps(item))
        if argv[1] == "logs":
            return completed(stdout="hello\n", stderr="warning\n")
        raise AssertionError(argv)

    result = fleetctl.logs(tmp_path / "runtime", "demo/alpha", tail=25, runner=runner)
    assert result["stdout"] == "hello\n"
    assert result["stderr"] == "warning\n"
    assert ["docker", "logs", "--tail", "25", "d" * 64] in calls


def test_restart_uses_validated_id_and_checks_post_state(tmp_path):
    item = docker_item(
        identifier="e" * 64,
        base_id=fleetctl.agentctl.base_id(tmp_path / "runtime"),
    )
    calls = []
    inspect_count = 0

    def runner(argv, check=False):
        nonlocal inspect_count
        calls.append(list(argv))
        if argv[1] == "info":
            return completed()
        if argv[1:3] == ["ps", "-aq"]:
            return completed(stdout="id\n")
        if argv[1] == "inspect":
            inspect_count += 1
            return completed(stdout=json.dumps(item))
        if argv[1] == "restart":
            return completed(stdout="id\n")
        raise AssertionError(argv)

    result = fleetctl.restart(tmp_path / "runtime", "demo/alpha", timeout=4, runner=runner)
    assert result["running"] is True
    assert ["docker", "restart", "--time", "4", "e" * 64] in calls
    assert inspect_count == 2


def test_lock_contention_fails_without_waiting(tmp_path):
    base = tmp_path / "runtime"
    with fleetctl.fleet_lock(base):
        with pytest.raises(fleetctl.FleetError) as error:
            with fleetctl.fleet_lock(base):
                pass
    assert error.value.code == "fleet_locked"


def test_cli_emits_stable_json_and_nonzero_aggregate_health(tmp_path, monkeypatch):
    output = io.StringIO()
    error = io.StringIO()
    monkeypatch.setattr(
        fleetctl,
        "doctor_fleet",
        lambda base_dir, runner: {
            "ok": False,
            "command": "doctor",
            "count": 1,
            "agents": [{"target": "demo/alpha", "ok": False}],
        },
    )
    code = fleetctl.main(
        ["--base-dir", str(tmp_path), "doctor"],
        stdout=output,
        stderr=error,
    )
    assert code == 1
    assert json.loads(output.getvalue())["command"] == "doctor"
    assert error.getvalue() == ""


def test_cli_error_is_structured_and_does_not_echo_docker_stderr(tmp_path):
    output = io.StringIO()
    error = io.StringIO()
    code = fleetctl.main(
        ["--base-dir", str(tmp_path), "list"],
        runner=lambda argv, check=False: completed(1, stderr="synthetic-secret"),
        stdout=output,
        stderr=error,
    )
    payload = json.loads(error.getvalue())
    assert code == 2
    assert payload["error"]["code"] == "docker_unavailable"
    assert "synthetic-secret" not in error.getvalue()
    assert output.getvalue() == ""


@pytest.mark.parametrize(
    "argv",
    [
        ["apply", ".", "--rep"],
        ["logs", "demo/alpha", "--ta", "1"],
        ["restart", "demo/alpha", "--time", "1"],
    ],
)
def test_cli_rejects_abbreviated_nested_options(argv):
    error = io.StringIO()
    code = fleetctl.main(argv, stderr=error)
    assert code == 2
    assert json.loads(error.getvalue())["error"]["code"] == "usage"
