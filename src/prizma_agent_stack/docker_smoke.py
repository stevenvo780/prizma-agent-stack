"""Linux Docker E2E: agentctl -> three containers -> Clawbus round trip."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time
from typing import Any

from clawbus import HELLO, PUBLISH, STATUS, SUBSCRIBE, Message, Room, from_json, to_json
from clawbus.broker import Broker
from clawbus.loopguard import LoopGuard
from clawbus.registry import Registry
import websockets

from prizma_agent_stack.agentctl import Context, container_name, load_spec, spawn


PARTICIPANTS = ("alpha", "beta", "gamma")
ROOM = "grp.demo"
TIMEOUT_SECONDS = 15.0


class DockerSmokeFailure(RuntimeError):
    """Raised when the containerized path does not complete."""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_until_listening(url: str, broker_task: asyncio.Task[Any]) -> None:
    deadline = asyncio.get_running_loop().time() + 3.0
    while True:
        if broker_task.done():
            await broker_task
        try:
            async with websockets.connect(url):
                return
        except OSError:
            if asyncio.get_running_loop().time() >= deadline:
                raise DockerSmokeFailure(f"broker did not start at {url}")
            await asyncio.sleep(0.02)


async def _controller_join(ws: Any) -> None:
    await ws.send(to_json({
        "type": HELLO,
        "participant": "controller",
        "auth": "docker-smoke",
        "backend": "controller",
        "gateway": "host",
    }))
    await ws.recv()
    await ws.send(to_json({"type": SUBSCRIBE, "room": ROOM}))
    await ws.recv()


async def _wait_for_participants(ws: Any) -> list[str]:
    deadline = asyncio.get_running_loop().time() + TIMEOUT_SECONDS
    while asyncio.get_running_loop().time() < deadline:
        await ws.send(to_json({"type": STATUS}))
        while True:
            event = from_json(await asyncio.wait_for(ws.recv(), timeout=2.0))
            if event.get("type") == STATUS:
                aliases = sorted(
                    item.get("alias")
                    for item in event.get("participants", [])
                    if item.get("alias") in PARTICIPANTS
                )
                if aliases == sorted(PARTICIPANTS):
                    return aliases
                break
        await asyncio.sleep(0.1)
    raise DockerSmokeFailure("three Docker participants did not join Clawbus")


async def _exercise_round_trip(ws: Any) -> list[str]:
    initial = Message(
        id="docker-smoke-controller-alpha",
        room=ROOM,
        from_="controller",
        to=["alpha"],
        body="forward:beta",
        mentions=["alpha"],
        hop_budget=4,
        created_ts=time.time(),
    )
    await ws.send(to_json({"type": PUBLISH, "room": ROOM, "msg": initial.to_dict()}))

    observed: list[str] = []
    deadline = asyncio.get_running_loop().time() + TIMEOUT_SECONDS
    while asyncio.get_running_loop().time() < deadline:
        event = from_json(await asyncio.wait_for(ws.recv(), timeout=2.0))
        message = event.get("msg") if event.get("type") == "deliver" else None
        if not isinstance(message, dict):
            continue
        sender = message.get("from")
        recipients = message.get("to", [])
        if sender == "alpha" and recipients == ["beta"]:
            observed.append("alpha->beta")
        if sender == "beta" and recipients == ["alpha"]:
            observed.append("beta->alpha")
        if {"alpha->beta", "beta->alpha"}.issubset(observed):
            return observed
    raise DockerSmokeFailure(f"container round trip incomplete: {observed}")


def _remove_containers(names: list[str]) -> None:
    for name in names:
        owned = subprocess.run(
            ["docker", "inspect", "--format", '{{index .Config.Labels "io.prizma.stack"}}', name],
            check=False,
            text=True,
            capture_output=True,
        )
        if owned.returncode != 0 or owned.stdout.strip() != "agent-stack":
            continue
        subprocess.run(
            ["docker", "rm", "-f", name],
            check=False,
            text=True,
            capture_output=True,
        )


async def run_docker_smoke(image: str, spec_dir: Path) -> dict[str, Any]:
    port = _free_port()
    host_url = f"ws://127.0.0.1:{port}"
    names: list[str] = []

    with tempfile.TemporaryDirectory(prefix="prizma-docker-smoke-") as temp_root:
        root = Path(temp_root)
        registry = Registry(str(root / "broker"))
        registry.add_or_update_room(Room(name=ROOM, telegram_chat_id=0, bot_token_ref=""))
        broker = Broker(registry, LoopGuard(), host="0.0.0.0", port=port)
        broker_task = asyncio.create_task(broker.start())

        try:
            await _wait_until_listening(host_url, broker_task)
            auth_file = root / "clawbus-auth"
            auth_file.write_text("docker-smoke-auth\n", encoding="utf-8")
            for alias in PARTICIPANTS:
                spec = load_spec(spec_dir / f"{alias}.yaml")
                spec["tenant"] = "docker-smoke"
                spec["runtime"]["image"] = image
                spec["runtime"]["network"] = "host"
                spec["runtime"]["command"] = ["prizma-demo-agent"]
                spec["runtime"]["env"]["PRIZMA_REQUIRE_AUTH_FILE"] = "1"
                spec["bus"]["url"] = host_url
                spec["secrets"] = {"clawbus-auth": str(auth_file)}
                name = container_name(spec)
                names.append(name)
                await asyncio.to_thread(spawn, Context(root / "runtime"), spec)

            async with AsyncExitStack() as stack:
                controller = await stack.enter_async_context(websockets.connect(host_url))
                await _controller_join(controller)
                participants = await _wait_for_participants(controller)
                path = await _exercise_round_trip(controller)

            return {
                "ok": True,
                "transport": "clawbus-docker-host-network",
                "participants": participants,
                "path": path,
                "containers": names,
                "credentialBridge": "mounted-file-to-runtime-env",
            }
        finally:
            await asyncio.to_thread(_remove_containers, names)
            broker_task.cancel()
            try:
                await broker_task
            except asyncio.CancelledError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prizma-agent-docker-smoke")
    parser.add_argument("--image", required=True, help="locally built demo image")
    parser.add_argument("--spec-dir", type=Path, default=Path("specs/demo"))
    args = parser.parse_args(argv)
    try:
        summary = asyncio.run(run_docker_smoke(args.image, args.spec_dir))
    except Exception as exc:  # noqa: BLE001 - CLI returns structured failure
        summary = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        exit_code = 1
    else:
        exit_code = 0
    print(json.dumps(summary, indent=2, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
