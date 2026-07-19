from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
import socket
import subprocess
import time

from clawbus import Participant, Room
from clawbus.broker import Broker
from clawbus.loopguard import LoopGuard
from clawbus.registry import Registry
import jsonschema
import pytest
import yaml
import websockets

from prizma_agent_stack import demo_agent


REPOSITORY = Path(__file__).resolve().parents[1]
OPS_CLI = REPOSITORY / "ops/prizma-stack"


def load_stack_probe():
    path = REPOSITORY / "ops/stack_probe.py"
    spec = importlib.util.spec_from_file_location("prizma_stack_probe", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_demo_specs_are_a_real_shared_network_golden_path() -> None:
    schema = yaml.safe_load(
        (REPOSITORY / "contracts/agent-spec.schema.json").read_text(encoding="utf-8")
    )
    specs = []
    for path in sorted((REPOSITORY / "specs/demo").glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        jsonschema.validate(raw, schema)
        specs.append(raw)

    assert [item["agent"] for item in specs] == ["alpha", "beta", "gamma"]
    for item in specs:
        assert item["runtime"]["image"] == "prizma-agent-stack-runtime:local"
        assert item["runtime"]["command"] == ["prizma-demo-agent"]
        assert item["runtime"]["network"] == "prizma-stack-bus"
        assert item["bus"]["room"] == "grp.demo"
        assert item["bus"]["url"] == "ws://prizma-stack-clawbus:18791"
        assert "127.0.0.1" not in yaml.safe_dump(item)
        assert "sleep 3600" not in yaml.safe_dump(item)
        assert item["doctor"]["heartbeat"] == {
            "path": "/agent/state/heartbeat",
            "maxAgeSeconds": 30,
        }


def test_bootstrap_is_valid_bash_and_resolves_secret_free_defaults(tmp_path: Path) -> None:
    subprocess.run(["bash", "-n", str(OPS_CLI)], check=True)
    env = {
        **os.environ,
        "PRIZMA_STACK_STATE_DIR": str(tmp_path / "stack-state"),
        "AGENTCTL_BASE_DIR": str(tmp_path / "agents"),
    }
    result = subprocess.run(
        ["bash", str(OPS_CLI), "config"],
        check=True,
        text=True,
        capture_output=True,
        env=env,
    )
    config = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert config["image"] == "prizma-agent-stack-runtime:local"
    assert config["network"] == "prizma-stack-bus"
    assert config["broker"] == "prizma-stack-clawbus"
    assert config["room"] == "grp.demo"
    assert len(config["instance"]) == 16
    assert len(config["revision"]) == 64
    assert config["state_dir"] == str(tmp_path / "stack-state")
    assert "token" not in result.stdout.lower()
    assert "password" not in result.stdout.lower()


def test_bootstrap_resolves_repository_root_when_invoked_through_symlink(
    tmp_path: Path,
) -> None:
    installed_cli = tmp_path / "prizma-stack"
    installed_cli.symlink_to(OPS_CLI)
    env = {
        **os.environ,
        "PRIZMA_STACK_STATE_DIR": str(tmp_path / "stack-state"),
        "AGENTCTL_BASE_DIR": str(tmp_path / "agents"),
    }

    result = subprocess.run(
        [str(installed_cli), "config"],
        check=True,
        text=True,
        capture_output=True,
        env=env,
    )

    assert "image=prizma-agent-stack-runtime:local" in result.stdout
    assert f"state_dir={tmp_path / 'stack-state'}" in result.stdout


def test_runtime_image_uses_the_project_clawbus_pin_and_copies_ops() -> None:
    dockerfile = (REPOSITORY / "docker/stack-runtime.Dockerfile").read_text(encoding="utf-8")
    project = (REPOSITORY / "pyproject.toml").read_text(encoding="utf-8")
    bootstrap = OPS_CLI.read_text(encoding="utf-8")
    lock = yaml.safe_load((REPOSITORY / "versions.lock.yaml").read_text(encoding="utf-8"))
    clawbus_commit = lock["components"]["clawbus"]["commit"]

    assert clawbus_commit in project
    assert clawbus_commit in dockerfile
    assert "COPY ops ./ops" in dockerfile
    assert "python -m pip install --no-cache-dir ." in dockerfile
    assert 'prizma-broker = "prizma_agent_stack.broker_cli:main"' in project
    assert '"$DOCKER_BIN" build \\' in bootstrap
    assert "--provenance=false" in bootstrap


def test_stack_probe_proves_presence_and_real_message_route(tmp_path: Path) -> None:
    stack_probe = load_stack_probe()

    async def scenario() -> dict:
        port = free_port()
        url = f"ws://127.0.0.1:{port}"
        registry = Registry(str(tmp_path / "registry"))
        registry.add_or_update_room(Room("grp.demo", 0, ""))
        broker_task = asyncio.create_task(
            Broker(registry, LoopGuard(), host="127.0.0.1", port=port).start()
        )
        agents: list[asyncio.Task] = []
        try:
            for _ in range(100):
                try:
                    async with websockets.connect(url):
                        break
                except OSError:
                    await asyncio.sleep(0.01)
            else:
                raise AssertionError("test broker did not start")

            for alias in ("alpha", "beta", "gamma"):
                agents.append(asyncio.create_task(demo_agent._run_once(
                    alias,
                    "grp.demo",
                    url,
                    alias,
                    heartbeat_path=None,
                    heartbeat_seconds=0.1,
                )))
            return await stack_probe.run(
                url,
                "grp.demo",
                {"alpha", "beta", "gamma"},
                5.0,
            )
        finally:
            for task in agents:
                task.cancel()
            await asyncio.gather(*agents, return_exceptions=True)
            broker_task.cancel()
            await asyncio.gather(broker_task, return_exceptions=True)

    result = asyncio.run(scenario())
    assert result["ok"] is True
    assert result["path"] == ["alpha->beta", "beta->alpha", "gamma->stack-probe"]
    assert sorted(result["participants"]) == ["alpha", "beta", "gamma"]


def test_stack_probe_rejects_a_fresh_but_disconnected_gamma(tmp_path: Path) -> None:
    stack_probe = load_stack_probe()

    async def scenario() -> None:
        port = free_port()
        url = f"ws://127.0.0.1:{port}"
        registry = Registry(str(tmp_path / "stale-registry"))
        registry.add_or_update_room(Room("grp.demo", 0, ""))
        registry.add_or_update_participant(Participant(
            alias="gamma",
            backend="stale",
            gateway="docker",
            rooms=["grp.demo"],
            state="ready",
            last_heartbeat_ts=time.time(),
            created_ts=time.time(),
        ))
        broker_task = asyncio.create_task(
            Broker(registry, LoopGuard(), host="127.0.0.1", port=port).start()
        )
        agents: list[asyncio.Task] = []
        try:
            for _ in range(100):
                try:
                    async with websockets.connect(url):
                        break
                except OSError:
                    await asyncio.sleep(0.01)
            for alias in ("alpha", "beta"):
                agents.append(asyncio.create_task(demo_agent._run_once(
                    alias,
                    "grp.demo",
                    url,
                    alias,
                    heartbeat_path=None,
                    heartbeat_seconds=0.1,
                )))
            with pytest.raises(stack_probe.ProbeFailure, match="round trip incomplete"):
                await stack_probe.run(url, "grp.demo", {"alpha", "beta", "gamma"}, 0.5)
        finally:
            for task in agents:
                task.cancel()
            await asyncio.gather(*agents, return_exceptions=True)
            broker_task.cancel()
            await asyncio.gather(broker_task, return_exceptions=True)

    asyncio.run(scenario())


def test_bootstrap_has_explicit_ownership_guards_and_non_destructive_down() -> None:
    script = OPS_CLI.read_text(encoding="utf-8")
    assert 'STACK_LABEL="io.prizma.stack"' in script
    assert 'CONTROL_VALUE="control-plane"' in script
    assert "refusing to use foreign Docker network" in script
    assert "refusing to replace foreign Docker container" in script
    assert "refusing to overwrite foreign Docker image tag" in script
    assert "prizma-broker" in script
    assert 'apply "$STACK_ROOT/specs/demo" --replace' in script
    assert "prizma-fleet" in script
    assert "io.prizma.stack-revision" in script
    assert "io.prizma.instance" in script
    assert "acquire_stack_lock" in script
    assert "acquire_fleet_lock" in script
    assert 'doctor >/dev/null && run_probe' in script
    assert "docker.sock" not in script
    assert "network rm" not in script
    assert "volume rm" not in script
    assert "system prune" not in script


def test_provider_neutral_docker_gate_exercises_full_stack_lifecycle() -> None:
    script = (REPOSITORY / "scripts/verify.sh").read_text(encoding="utf-8")
    assert 'ops/prizma-stack apply' in script
    assert 'ops/prizma-stack doctor' in script
    assert 'ops/prizma-stack down' in script
