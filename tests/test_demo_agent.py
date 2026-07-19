import json
from pathlib import Path

from clawbus import Message

from prizma_agent_stack import demo_agent, docker_smoke


def message(body: str, *, sender: str = "controller", target: str = "alpha") -> Message:
    return Message(
        id="incoming",
        room="grp.demo",
        from_=sender,
        to=[target],
        body=body,
        mentions=[target],
        hop_budget=4,
    )


def test_demo_agent_forwards_then_acknowledges_without_looping():
    forwarded = demo_agent.response_for("alpha", message("forward:beta"))
    assert forwarded is not None
    assert forwarded.from_ == "alpha"
    assert forwarded.to == ["beta"]

    acknowledged = demo_agent.response_for(
        "beta", message("ping:alpha->beta", sender="alpha", target="beta")
    )
    assert acknowledged is not None
    assert acknowledged.from_ == "beta"
    assert acknowledged.to == ["alpha"]
    assert acknowledged.body == "ack:beta"
    assert demo_agent.response_for(
        "alpha", message("ack:beta", sender="beta", target="alpha")
    ) is None


def test_docker_smoke_cli_prints_structured_result(monkeypatch, capsys):
    async def fake_run(image, spec_dir):
        return {"ok": True, "image": image, "specDir": str(spec_dir)}

    monkeypatch.setattr(docker_smoke, "run_docker_smoke", fake_run)
    assert docker_smoke.main(["--image", "demo:test", "--spec-dir", "specs/demo"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_demo_agent_writes_heartbeat(tmp_path: Path):
    heartbeat = tmp_path / "heartbeat"
    demo_agent._touch_heartbeat(str(heartbeat))
    assert heartbeat.is_file()
