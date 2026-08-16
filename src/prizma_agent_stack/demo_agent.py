"""Credential-compatible demo participant used by the Docker E2E smoke."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import time
from typing import Any

import clawbus
from clawbus import DELIVER, HELLO, PUBLISH, SUBSCRIBE, Message, from_json, new_msg_id, to_json
import websockets


LOG = logging.getLogger("prizma.demo-agent")


def _resolve_auth(alias: str) -> str:
    """Return an explicit Clawbus credential, failing closed by default."""
    auth = os.environ.get("CLAWBUS_AUTH", "").strip()
    auth_file = os.environ.get("CLAWBUS_AUTH_FILE", "").strip()
    allow_alias_auth = os.environ.get("PRIZMA_ALLOW_INSECURE_ALIAS_AUTH") == "1"

    if not auth and auth_file:
        try:
            auth = Path(auth_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(
                f"CLAWBUS_AUTH_FILE could not be read: {auth_file}"
            ) from exc
        if not auth:
            raise RuntimeError(f"CLAWBUS_AUTH_FILE is empty: {auth_file}")

    if auth:
        if auth == alias and not allow_alias_auth:
            raise RuntimeError(
                "Clawbus credential must not equal the public alias; "
                "set PRIZMA_ALLOW_INSECURE_ALIAS_AUTH=1 only for an isolated local demo"
            )
        return auth

    if allow_alias_auth:
        LOG.warning(
            "INSECURE local demo auth enabled: using public alias %r as credential",
            alias,
        )
        return alias

    raise RuntimeError(
        "Clawbus credential required: set CLAWBUS_AUTH or CLAWBUS_AUTH_FILE; "
        "public alias authentication is disabled by default"
    )


def response_for(alias: str, message: Message) -> Message | None:
    """Return the next hop for a targeted demo message, or None."""
    if message.from_ == alias:
        return None
    targeted = alias in message.to or alias in message.mentions
    if not targeted or message.body.startswith("ack:"):
        return None

    if message.body.startswith("forward:"):
        target = message.body.removeprefix("forward:").strip()
        if not target:
            return None
        body = f"ping:{alias}->{target}"
    else:
        target = message.from_
        body = f"ack:{alias}"

    return Message(
        id=new_msg_id(),
        room=message.room,
        from_=alias,
        to=[target],
        body=body,
        mentions=[target],
        in_reply_to=message.id,
        hop_budget=max(1, message.hop_budget - 1),
        hops_used=message.hops_used + 1,
        created_ts=time.time(),
    )


def _touch_heartbeat(path: str | None) -> None:
    if path:
        Path(path).touch()


async def _heartbeat(
    ws: Any,
    *,
    path: str | None,
    interval_seconds: float,
) -> None:
    while True:
        _touch_heartbeat(path)
        heartbeat_type = getattr(clawbus, "HEARTBEAT", None)
        if heartbeat_type is not None:
            await ws.send(to_json({
                "type": heartbeat_type,
                "state": "ready",
                "quota": {"source": "prizma-demo"},
            }))
        await asyncio.sleep(interval_seconds)


async def _consume(ws: Any, alias: str, room: str) -> None:
    async for raw in ws:
        event: dict[str, Any] = from_json(raw)
        if event.get("type") != DELIVER or not isinstance(event.get("msg"), dict):
            continue
        message = Message.from_dict(event["msg"])
        response = response_for(alias, message)
        if response is not None:
            await ws.send(to_json({
                "type": PUBLISH,
                "room": room,
                "msg": response.to_dict(),
            }))


async def _run_once(
    alias: str,
    room: str,
    broker_url: str,
    auth: str,
    *,
    heartbeat_path: str | None,
    heartbeat_seconds: float,
) -> None:
    async with websockets.connect(broker_url) as ws:
        await ws.send(to_json({
            "type": HELLO,
            "participant": alias,
            "auth": auth,
            "backend": "prizma-demo",
            "gateway": "docker",
        }))
        hello = from_json(await ws.recv())
        if hello.get("status") != "ok":
            raise RuntimeError(f"Clawbus HELLO failed: {hello.get('error', 'unknown error')}")
        await ws.send(to_json({"type": SUBSCRIBE, "room": room}))
        subscribed = from_json(await ws.recv())
        if subscribed.get("status") != "subscribed":
            raise RuntimeError(
                f"Clawbus SUBSCRIBE failed: {subscribed.get('error', 'unknown error')}"
            )
        LOG.info("ready alias=%s room=%s broker=%s", alias, room, broker_url)
        tasks = {
            asyncio.create_task(_consume(ws, alias, room)),
            asyncio.create_task(_heartbeat(
                ws,
                path=heartbeat_path,
                interval_seconds=heartbeat_seconds,
            )),
        }
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def run() -> None:
    alias = os.environ["CLAWBUS_AGENT"]
    room = os.environ["CLAWBUS_ROOM"]
    broker_url = os.environ["CLAWBUS_BROKER_URL"]
    auth = _resolve_auth(alias)
    heartbeat_path = os.environ.get("PRIZMA_HEARTBEAT_PATH")
    heartbeat_seconds = float(os.environ.get("PRIZMA_HEARTBEAT_SECONDS", "10"))
    if not 0.1 <= heartbeat_seconds <= 300:
        raise RuntimeError("PRIZMA_HEARTBEAT_SECONDS must be between 0.1 and 300")
    backoff = 0.25
    while True:
        try:
            await _run_once(
                alias,
                room,
                broker_url,
                auth,
                heartbeat_path=heartbeat_path,
                heartbeat_seconds=heartbeat_seconds,
            )
            backoff = 0.25
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - container must reconnect
            LOG.warning("connection failed: %s; retrying in %.2fs", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(5.0, backoff * 2)


def main() -> int:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    asyncio.run(run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
