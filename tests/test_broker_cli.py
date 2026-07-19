from __future__ import annotations

import pytest

from prizma_agent_stack import broker_cli


def test_broker_cli_builds_deduplicated_durable_config(tmp_path):
    observed = []

    async def fake_serve(config):
        observed.append(config)

    assert broker_cli.main([
        "--host", "127.0.0.1",
        "--port", "19001",
        "--state-dir", str(tmp_path / "state"),
        "--room", "grp.demo",
        "--room", "grp.demo",
    ], serve_fn=fake_serve) == 0
    assert observed == [broker_cli.BrokerConfig(
        host="127.0.0.1",
        port=19001,
        state_dir=(tmp_path / "state").resolve(),
        rooms=("grp.demo",),
    )]


@pytest.mark.parametrize("value", ["0", "65536", "not-a-port"])
def test_broker_cli_rejects_invalid_ports(value):
    with pytest.raises(SystemExit) as error:
        broker_cli.build_parser().parse_args(["--port", value, "--room", "grp.demo"])
    assert error.value.code == 2


def test_broker_cli_maps_interrupt_to_130(tmp_path):
    async def interrupted(config):
        del config
        raise KeyboardInterrupt

    assert broker_cli.main([
        "--state-dir", str(tmp_path),
        "--room", "grp.demo",
    ], serve_fn=interrupted) == 130
