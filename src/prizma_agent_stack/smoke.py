"""In-process end-to-end smoke test for the pinned public Clawbus API."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack
import json
import socket
import tempfile
from typing import Any

import clawbus
from clawbus import DELIVER, HELLO, PUBLISH, SUBSCRIBE, Message, Room, from_json, to_json
from clawbus.broker import Broker
from clawbus.loopguard import LoopGuard
from clawbus.registry import Registry
import websockets


ROOM = "demo"
PARTICIPANTS = ("alpha", "beta", "gamma")
EVENT_TIMEOUT_S = 2.0


class SmokeFailure(RuntimeError):
    """Raised when an observable Clawbus invariant fails."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _recv(ws: Any) -> dict[str, Any]:
    line = await asyncio.wait_for(ws.recv(), timeout=EVENT_TIMEOUT_S)
    return from_json(line)


async def _wait_until_listening(url: str, broker_task: asyncio.Task[Any]) -> None:
    deadline = asyncio.get_running_loop().time() + EVENT_TIMEOUT_S
    while True:
        if broker_task.done():
            await broker_task
        try:
            async with websockets.connect(url):
                return
        except OSError:
            if asyncio.get_running_loop().time() >= deadline:
                raise SmokeFailure(f"Clawbus broker did not start at {url}")
            await asyncio.sleep(0.01)


async def _join(ws: Any, alias: str) -> None:
    await ws.send(to_json({
        "type": HELLO,
        "participant": alias,
        "auth": "ephemeral-in-process-smoke",
        "backend": "claude_code",
        "gateway": "in-process",
    }))
    hello = await _recv(ws)
    _require(
        hello.get("type") == "ack"
        and hello.get("status") == "ok"
        and hello.get("participant") == alias,
        f"HELLO failed for {alias}: {hello}",
    )

    await ws.send(to_json({"type": SUBSCRIBE, "room": ROOM}))
    subscribed = await _recv(ws)
    _require(
        subscribed.get("type") == "ack"
        and subscribed.get("status") == "subscribed",
        f"SUBSCRIBE failed for {alias}: {subscribed}",
    )


async def _publish_and_collect(
    clients: dict[str, Any], sender: str, message: Message
) -> dict[str, dict[str, Any]]:
    await clients[sender].send(to_json({
        "type": PUBLISH,
        "room": ROOM,
        "msg": message.to_dict(),
    }))

    deliveries: dict[str, dict[str, Any]] = {}
    for alias, ws in clients.items():
        event = await _recv(ws)
        _require(
            event.get("type") == DELIVER
            and event.get("room") == ROOM
            and event.get("msg", {}).get("id") == message.id,
            f"Unexpected delivery for {alias}: {event}",
        )
        deliveries[alias] = event

    ack = await _recv(clients[sender])
    _require(
        ack.get("type") == "ack" and ack.get("status") == "delivered",
        f"PUBLISH failed for {sender}: {ack}",
    )
    return deliveries


async def _status_capability(clients: dict[str, Any]) -> dict[str, Any]:
    status_type = getattr(clawbus, "STATUS", None)
    if status_type is None:
        return {
            "supported": False,
            "passed": None,
            "reason": "STATUS is not exported by this Clawbus version",
        }

    await clients["gamma"].send(to_json({"type": status_type}))
    event = await _recv(clients["gamma"])
    aliases = sorted(
        participant.get("alias")
        for participant in event.get("participants", [])
        if participant.get("alias")
    )
    passed = (
        event.get("type") == status_type
        and event.get("ok") is True
        and ROOM in event.get("rooms", [])
        and aliases == sorted(PARTICIPANTS)
    )
    _require(passed, f"STATUS returned unexpected state: {event}")
    return {"supported": True, "passed": True, "participants": aliases}


async def _presence_capability(clients: dict[str, Any]) -> dict[str, Any]:
    heartbeat_type = getattr(clawbus, "HEARTBEAT", None)
    status_type = getattr(clawbus, "STATUS", None)
    if heartbeat_type is None or status_type is None:
        return {
            "supported": False,
            "passed": None,
            "reason": "This version has no heartbeat/status presence API",
        }

    await clients["alpha"].send(to_json({
        "type": heartbeat_type,
        "state": "working",
        "quota": {"source": "smoke"},
    }))
    await clients["gamma"].send(to_json({"type": status_type}))
    status = await _recv(clients["gamma"])
    alpha = next(
        (item for item in status.get("participants", []) if item.get("alias") == "alpha"),
        None,
    )
    passed = alpha is not None and alpha.get("state") == "working"
    _require(passed, f"Heartbeat presence was not visible in STATUS: {status}")
    return {
        "supported": True,
        "passed": True,
        "mode": "heartbeat-status",
        "participant": "alpha",
        "state": "working",
    }


async def run_smoke() -> dict[str, Any]:
    """Run the smoke and return a stable, machine-readable summary."""
    port = _free_port()
    url = f"ws://127.0.0.1:{port}"

    with tempfile.TemporaryDirectory(prefix="prizma-agent-smoke-") as state_dir:
        registry = Registry(state_dir)
        registry.add_or_update_room(Room(
            name=ROOM,
            telegram_chat_id=0,
            bot_token_ref="",
        ))
        broker = Broker(registry, LoopGuard(), host="127.0.0.1", port=port)
        broker_task = asyncio.create_task(broker.start())

        try:
            await _wait_until_listening(url, broker_task)
            async with AsyncExitStack() as stack:
                clients: dict[str, Any] = {}
                for alias in PARTICIPANTS:
                    clients[alias] = await stack.enter_async_context(websockets.connect(url))
                    await _join(clients[alias], alias)

                outbound = Message(
                    id="smoke-alpha-to-beta",
                    room=ROOM,
                    from_="alpha",
                    to=["beta"],
                    body="@beta ping",
                    mentions=["beta"],
                    hop_budget=3,
                    hops_used=0,
                )
                outbound_deliveries = await _publish_and_collect(clients, "alpha", outbound)
                beta_message = outbound_deliveries["beta"]["msg"]
                _require(
                    beta_message.get("from") == "alpha"
                    and beta_message.get("to") == ["beta"],
                    f"alpha -> beta addressing was not preserved: {beta_message}",
                )

                reply = Message(
                    id="smoke-beta-to-alpha",
                    room=ROOM,
                    from_="beta",
                    to=["alpha"],
                    body="@alpha pong",
                    mentions=["alpha"],
                    in_reply_to=outbound.id,
                    hop_budget=2,
                    hops_used=1,
                )
                reply_deliveries = await _publish_and_collect(clients, "beta", reply)
                alpha_message = reply_deliveries["alpha"]["msg"]
                _require(
                    alpha_message.get("from") == "beta"
                    and alpha_message.get("to") == ["alpha"]
                    and alpha_message.get("in_reply_to") == outbound.id,
                    f"beta -> alpha reply metadata was not preserved: {alpha_message}",
                )

                broadcast = Message(
                    id="smoke-broadcast",
                    room=ROOM,
                    from_="gamma",
                    body="broadcast smoke",
                )
                broadcast_deliveries = await _publish_and_collect(clients, "gamma", broadcast)
                recipients = sorted(broadcast_deliveries)
                _require(
                    recipients == sorted(PARTICIPANTS),
                    f"Broadcast recipients differ: {recipients}",
                )

                capabilities = {
                    "status": await _status_capability(clients),
                    "presence": await _presence_capability(clients),
                }

                return {
                    "ok": True,
                    "transport": "clawbus-in-process",
                    "room": ROOM,
                    "participants": list(PARTICIPANTS),
                    "checks": {
                        "round_trip": {
                            "passed": True,
                            "path": ["alpha", "beta", "alpha"],
                            "reply_to": outbound.id,
                        },
                        "broadcast": {"passed": True, "received_by": recipients},
                    },
                    "capabilities": capabilities,
                }
        finally:
            broker_task.cancel()
            try:
                await broker_task
            except asyncio.CancelledError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="prizma-agent-smoke",
        description="Run the credential-free in-process Clawbus E2E smoke.",
    )
    parser.parse_args(argv)

    try:
        summary = asyncio.run(run_smoke())
    except Exception as exc:
        summary = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        exit_code = 1
    else:
        exit_code = 0

    print(json.dumps(summary, indent=2, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
