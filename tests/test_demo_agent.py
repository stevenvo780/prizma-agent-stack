import json
from pathlib import Path

import pytest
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


def test_demo_agent_fails_without_a_credential(monkeypatch):
    monkeypatch.delenv("CLAWBUS_AUTH", raising=False)
    monkeypatch.delenv("CLAWBUS_AUTH_FILE", raising=False)
    monkeypatch.delenv("PRIZMA_ALLOW_INSECURE_ALIAS_AUTH", raising=False)

    with pytest.raises(RuntimeError, match="credential required"):
        demo_agent._resolve_auth("public-alpha")


def test_public_alias_is_not_accepted_as_auth_by_default(monkeypatch):
    monkeypatch.setenv("CLAWBUS_AUTH", "public-alpha")
    monkeypatch.delenv("CLAWBUS_AUTH_FILE", raising=False)
    monkeypatch.delenv("PRIZMA_ALLOW_INSECURE_ALIAS_AUTH", raising=False)

    with pytest.raises(RuntimeError, match="must not equal the public alias"):
        demo_agent._resolve_auth("public-alpha")


@pytest.mark.parametrize("opt_in", [None, "0", "true", "yes"])
def test_insecure_alias_auth_requires_exact_opt_in(monkeypatch, opt_in):
    monkeypatch.delenv("CLAWBUS_AUTH", raising=False)
    monkeypatch.delenv("CLAWBUS_AUTH_FILE", raising=False)
    if opt_in is None:
        monkeypatch.delenv("PRIZMA_ALLOW_INSECURE_ALIAS_AUTH", raising=False)
    else:
        monkeypatch.setenv("PRIZMA_ALLOW_INSECURE_ALIAS_AUTH", opt_in)

    with pytest.raises(RuntimeError, match="credential required"):
        demo_agent._resolve_auth("public-alpha")


def test_insecure_alias_auth_works_with_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("CLAWBUS_AUTH", raising=False)
    monkeypatch.delenv("CLAWBUS_AUTH_FILE", raising=False)
    monkeypatch.setenv("PRIZMA_ALLOW_INSECURE_ALIAS_AUTH", "1")

    assert demo_agent._resolve_auth("public-alpha") == "public-alpha"


def test_real_credential_still_works(monkeypatch):
    monkeypatch.setenv("CLAWBUS_AUTH", "credential-not-derived-from-alias")
    monkeypatch.delenv("CLAWBUS_AUTH_FILE", raising=False)
    monkeypatch.delenv("PRIZMA_ALLOW_INSECURE_ALIAS_AUTH", raising=False)

    assert demo_agent._resolve_auth("public-alpha") == "credential-not-derived-from-alias"


def test_real_credential_file_works(monkeypatch, tmp_path: Path):
    credential_file = tmp_path / "clawbus-auth"
    credential_file.write_text("credential-from-mounted-file\n", encoding="utf-8")
    monkeypatch.delenv("CLAWBUS_AUTH", raising=False)
    monkeypatch.setenv("CLAWBUS_AUTH_FILE", str(credential_file))
    monkeypatch.delenv("PRIZMA_ALLOW_INSECURE_ALIAS_AUTH", raising=False)

    assert demo_agent._resolve_auth("public-alpha") == "credential-from-mounted-file"
