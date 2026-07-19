"""Exercise presence and a real alpha -> beta -> alpha Clawbus route."""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Any

from clawbus import HELLO, PUBLISH, STATUS, SUBSCRIBE, Message, from_json, new_msg_id, to_json
import websockets


class ProbeFailure(RuntimeError):
    """Raised when the deployed stack does not satisfy the golden path."""


async def recv(ws: Any, timeout: float) -> dict[str, Any]:
    return from_json(await asyncio.wait_for(ws.recv(), timeout=timeout))


async def join(ws: Any, room: str, timeout: float) -> None:
    # The pinned broker requires a non-empty field but does not validate a
    # credential. Reusing the probe identity avoids inventing a secret.
    await ws.send(to_json({
        "type": HELLO,
        "participant": "stack-probe",
        "auth": "stack-probe",
        "backend": "functional-probe",
        "gateway": "vps",
    }))
    hello = await recv(ws, timeout)
    if hello.get("status") != "ok":
        raise ProbeFailure(f"HELLO failed: {hello}")
    await ws.send(to_json({"type": SUBSCRIBE, "room": room}))
    subscribed = await recv(ws, timeout)
    if subscribed.get("status") != "subscribed":
        raise ProbeFailure(f"SUBSCRIBE failed: {subscribed}")


async def wait_for_participants(
    ws: Any, room: str, expected: set[str], timeout: float
) -> dict[str, str]:
    deadline = asyncio.get_running_loop().time() + timeout
    latest: dict[str, str] = {}
    while asyncio.get_running_loop().time() < deadline:
        await ws.send(to_json({"type": STATUS}))
        event = await recv(ws, min(2.0, timeout))
        if event.get("type") == STATUS:
            latest_items = {
                item["alias"]: item
                for item in event.get("participants", [])
                if isinstance(item, dict) and isinstance(item.get("alias"), str)
            }
            latest = {
                alias: str(item.get("state", "unknown"))
                for alias, item in latest_items.items()
            }
            if expected.issubset(latest_items) and all(
                latest[alias] != "dead"
                and room in latest_items[alias].get("rooms", [])
                and isinstance(latest_items[alias].get("last_hb_s"), int)
                and 0 <= latest_items[alias]["last_hb_s"] <= 30
                for alias in expected
            ):
                return latest
        await asyncio.sleep(0.2)
    raise ProbeFailure(
        f"participants are not ready: expected={sorted(expected)} observed={latest}"
    )


async def round_trip(ws: Any, room: str, timeout: float) -> list[str]:
    initial = Message(
        id=new_msg_id(),
        room=room,
        from_="stack-probe",
        to=["alpha"],
        mentions=["alpha"],
        body="forward:beta",
        hop_budget=4,
        created_ts=time.time(),
    )
    await ws.send(to_json({"type": PUBLISH, "room": room, "msg": initial.to_dict()}))
    gamma_probe = Message(
        id=new_msg_id(),
        room=room,
        from_="stack-probe",
        to=["gamma"],
        mentions=["gamma"],
        body="healthcheck:gamma",
        hop_budget=2,
        created_ts=time.time(),
    )
    await ws.send(to_json({"type": PUBLISH, "room": room, "msg": gamma_probe.to_dict()}))

    observed: set[str] = set()
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        remaining = max(0.1, deadline - asyncio.get_running_loop().time())
        try:
            event = await recv(ws, min(2.0, remaining))
        except TimeoutError:
            break
        message = event.get("msg") if event.get("type") == "deliver" else None
        if not isinstance(message, dict):
            continue
        sender = message.get("from")
        recipients = message.get("to")
        if sender == "alpha" and recipients == ["beta"]:
            observed.add("alpha->beta")
        elif sender == "beta" and recipients == ["alpha"]:
            observed.add("beta->alpha")
        elif sender == "gamma" and recipients == ["stack-probe"]:
            observed.add("gamma->stack-probe")
        if {"alpha->beta", "beta->alpha", "gamma->stack-probe"}.issubset(observed):
            return ["alpha->beta", "beta->alpha", "gamma->stack-probe"]
    raise ProbeFailure(f"round trip incomplete: {sorted(observed)}")


async def run(url: str, room: str, participants: set[str], timeout: float) -> dict[str, Any]:
    async with websockets.connect(url) as ws:
        await join(ws, room, timeout)
        states = await wait_for_participants(ws, room, participants, timeout)
        path = await round_trip(ws, room, timeout)
    return {
        "ok": True,
        "url": url,
        "room": room,
        "participants": {name: states[name] for name in sorted(participants)},
        "path": path,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prizma-stack-probe")
    parser.add_argument("--url", default="ws://127.0.0.1:18791")
    parser.add_argument("--room", default="grp.demo")
    parser.add_argument("--participants", default="alpha,beta,gamma")
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args(argv)
    participants = {item.strip() for item in args.participants.split(",") if item.strip()}
    if not participants:
        parser.error("--participants must not be empty")
    try:
        result = asyncio.run(run(args.url, args.room, participants, args.timeout))
    except Exception as exc:  # noqa: BLE001 - CLI reports a structured failure
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, sort_keys=True))
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
