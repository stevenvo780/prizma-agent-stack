"""Supervised Clawbus broker entrypoint for the VPS deployment."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Awaitable, Callable, Sequence

from clawbus import Room
from clawbus.broker import Broker
from clawbus.loopguard import LoopGuard
from clawbus.registry import Registry


ROOM_RE = re.compile(r"^[a-z][a-z0-9._-]{0,127}$")


@dataclass(frozen=True)
class BrokerConfig:
    host: str
    port: int
    state_dir: Path
    rooms: tuple[str, ...]


def _port(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port must be an integer") from exc
    if not 1 <= result <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return result


def _room(value: str) -> str:
    if not ROOM_RE.fullmatch(value):
        raise argparse.ArgumentTypeError("room has an invalid value")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="prizma-broker",
        description="Run the pinned Clawbus broker with durable room state.",
        allow_abbrev=False,
    )
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=_port, default=18791)
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/prizma/clawbus"))
    parser.add_argument("--room", action="append", type=_room, required=True)
    return parser


async def serve(config: BrokerConfig) -> None:
    config.state_dir.mkdir(parents=True, exist_ok=True)
    registry = Registry(str(config.state_dir))
    for room in config.rooms:
        registry.add_or_update_room(Room(name=room, telegram_chat_id=0, bot_token_ref=""))
    broker = Broker(
        registry,
        LoopGuard(),
        host=config.host,
        port=config.port,
    )
    await broker.start()


def main(
    argv: Sequence[str] | None = None,
    *,
    serve_fn: Callable[[BrokerConfig], Awaitable[None]] = serve,
) -> int:
    args = build_parser().parse_args(argv)
    config = BrokerConfig(
        host=args.host,
        port=args.port,
        state_dir=args.state_dir.expanduser().resolve(),
        rooms=tuple(dict.fromkeys(args.room)),
    )
    try:
        asyncio.run(serve_fn(config))
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
