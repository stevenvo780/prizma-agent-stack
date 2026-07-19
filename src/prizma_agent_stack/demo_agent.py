"""Credential-compatible demo participant used by the Docker E2E smoke."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

from clawbus import DELIVER, HELLO, PUBLISH, SUBSCRIBE, Message, from_json, new_msg_id, to_json
import websockets


LOG = logging.getLogger("prizma.demo-agent")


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


async def _run_once(alias: str, room: str, broker_url: str, auth: str) -> None:
    async with websockets.connect(broker_url) as ws:
        await ws.send(to_json({
            "type": HELLO,
            "participant": alias,
            "auth": auth,
            "backend": "prizma-demo",
            "gateway": "docker",
        }))
        await ws.recv()
        await ws.send(to_json({"type": SUBSCRIBE, "room": room}))
        await ws.recv()
        LOG.info("ready alias=%s room=%s broker=%s", alias, room, broker_url)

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


async def run() -> None:
    alias = os.environ["CLAWBUS_AGENT"]
    room = os.environ["CLAWBUS_ROOM"]
    broker_url = os.environ["CLAWBUS_BROKER_URL"]
    if os.environ.get("PRIZMA_REQUIRE_AUTH_FILE") == "1" and "CLAWBUS_AUTH" not in os.environ:
        raise RuntimeError("CLAWBUS_AUTH was not loaded from the mounted credential file")
    auth = os.environ.get("CLAWBUS_AUTH", alias)
    backoff = 0.25
    while True:
        try:
            await _run_once(alias, room, broker_url, auth)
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
