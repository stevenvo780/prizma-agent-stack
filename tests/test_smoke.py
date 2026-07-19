import asyncio
import json

from prizma_agent_stack import smoke


def test_in_process_smoke_exercises_round_trip_broadcast_and_capabilities() -> None:
    summary = asyncio.run(smoke.run_smoke())

    assert summary["ok"] is True
    assert summary["room"] == "demo"
    assert summary["participants"] == ["alpha", "beta", "gamma"]
    assert summary["checks"]["round_trip"]["path"] == ["alpha", "beta", "alpha"]
    assert summary["checks"]["broadcast"]["received_by"] == ["alpha", "beta", "gamma"]
    assert summary["capabilities"]["status"]["passed"] is True
    assert summary["capabilities"]["presence"]["passed"] is True


def test_cli_prints_json_and_returns_zero(monkeypatch, capsys) -> None:
    expected = {"ok": True, "checks": {"round_trip": {"passed": True}}}

    async def fake_run_smoke():
        return expected

    monkeypatch.setattr(smoke, "run_smoke", fake_run_smoke)

    assert smoke.main([]) == 0
    assert json.loads(capsys.readouterr().out) == expected
