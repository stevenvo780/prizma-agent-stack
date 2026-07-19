from __future__ import annotations

import io
import json
import shlex
import signal
import subprocess

import pytest

from prizma_agent_stack import terminal_cli


class Stream(io.StringIO):
    def __init__(self, *, tty: bool = False):
        super().__init__()
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


def completed(code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def inspect_item(*, tenant="demo", agent="alpha", stack="agent-stack", running=True):
    return json.dumps({
        "Id": "a" * 64,
        "Name": f"/prizma-{tenant}-{agent}",
        "Config": {
            "Image": "example/agent:latest",
            "Labels": {
                "io.prizma.stack": stack,
                "io.prizma.tenant": tenant,
                "io.prizma.agent": agent,
            },
        },
        "State": {"Running": running, "Status": "running" if running else "exited"},
    })


def docker_runner(items, *, failure=None):
    def run(argv, check=False):
        if failure:
            return completed(1, stderr=failure)
        if argv[1:3] == ["ps", "-aq"]:
            return completed(stdout="\n".join(str(index + 1) for index in range(len(items))))
        if argv[1] == "inspect":
            return completed(stdout="\n".join(items))
        raise AssertionError(argv)
    return run


def test_list_only_returns_owned_agents_and_is_stable():
    items = [
        inspect_item(tenant="zeta", agent="beta"),
        inspect_item(tenant="demo", agent="alpha"),
        inspect_item(tenant="demo", agent="other", stack="other"),
    ]
    agents = terminal_cli.list_managed(docker_runner(items))
    assert [item["target"] for item in agents] == ["demo/alpha", "zeta/beta"]


def test_list_propagates_docker_failure_instead_of_reporting_empty():
    stderr = Stream()
    result = terminal_cli.main(
        ["list"], runner=docker_runner([], failure="daemon unavailable"), stderr=stderr
    )
    assert result == 2
    assert "daemon unavailable" in stderr.getvalue()


def test_shell_uses_validated_id_and_allocates_tty_only_when_both_streams_are_tty():
    sessions = []
    result = terminal_cli.main(
        ["shell", "demo/alpha", "--user", "agent", "--workdir", "/agent/workspace", "--", "sh", "-l"],
        runner=docker_runner([inspect_item()]),
        session_runner=lambda argv: sessions.append(list(argv)) or 17,
        stdin=Stream(tty=True),
        stdout=Stream(tty=True),
    )
    assert result == 17
    assert sessions == [[
        "docker", "exec", "-i", "-t", "--user", "agent", "--workdir", "/agent/workspace",
        "a" * 64, "sh", "-l",
    ]]


@pytest.mark.parametrize(
    ("stdin_tty", "stdout_tty", "expected_tty"),
    [(False, False, False), (True, False, False), (False, True, False), (True, True, True)],
)
def test_shell_tty_requires_both_terminal_streams(stdin_tty, stdout_tty, expected_tty):
    sessions = []
    result = terminal_cli.main(
        ["shell", "demo/alpha"],
        runner=docker_runner([inspect_item()]),
        session_runner=lambda argv: sessions.append(list(argv)) or 0,
        stdin=Stream(tty=stdin_tty),
        stdout=Stream(tty=stdout_tty),
    )
    assert result == 0
    assert ("-t" in sessions[0]) is expected_tty


def test_shell_rejects_unmanaged_stopped_and_ambiguous_targets():
    for items, expected in [
        ([inspect_item(stack="other")], "not found"),
        ([inspect_item(running=False)], "not running"),
        ([inspect_item(), inspect_item()], "ambiguous"),
    ]:
        stderr = Stream()
        assert terminal_cli.main(
            ["shell", "demo/alpha"], runner=docker_runner(items), stderr=stderr
        ) == 2
        assert expected in stderr.getvalue()


def test_remote_shell_quotes_once_and_never_recurses():
    sessions = []
    payload = ["printf", "%s", "a b", "$(touch /tmp/nope)", "", "--help"]
    result = terminal_cli.main(
        ["--host", "operator@vps", "--port", "2222", "--identity-file", "/keys/id key",
         "shell", "demo/alpha", "--", *payload],
        session_runner=lambda argv: sessions.append(list(argv)) or 0,
        stdin=Stream(tty=True),
        stdout=Stream(tty=True),
    )
    assert result == 0
    argv = sessions[0]
    assert argv[:7] == ["ssh", "-p", "2222", "-i", "/keys/id key", "-t", "--"]
    assert argv[7] == "operator@vps"
    inner = shlex.split(argv[8])
    assert inner[:3] == ["prizma-terminal", "shell", "demo/alpha"]
    assert inner[4:] == payload
    assert "--host" not in inner and "--port" not in inner and "--identity-file" not in inner


def test_remote_list_never_allocates_a_tty_and_host_cannot_be_an_option():
    sessions = []
    assert terminal_cli.main(
        ["--host", "operator@vps", "list"],
        session_runner=lambda argv: sessions.append(list(argv)) or 0,
        stdin=Stream(tty=True), stdout=Stream(tty=True),
    ) == 0
    assert sessions[0] == ["ssh", "-T", "--", "operator@vps", "prizma-terminal list"]

    stderr = Stream()
    assert terminal_cli.main(
        ["--host=-oProxyCommand=bad", "list"], stderr=stderr
    ) == 2
    assert "not an option" in stderr.getvalue()


def test_parser_disables_ssh_option_abbreviations():
    parser = terminal_cli.build_parser()
    for argv in [
        ["--hos", "attacker", "list"],
        ["--ho=attacker", "list"],
        ["--por", "2222", "list"],
        ["--identity-f", "/tmp/key", "list"],
    ]:
        try:
            parser.parse_args(argv)
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError(f"SSH option abbreviation was accepted: {argv}")


def test_session_normalizes_signal_return_codes(monkeypatch):
    for child_code, expected in [(-signal.SIGINT, 130), (-signal.SIGTERM, 143)]:
        monkeypatch.setattr(
            terminal_cli.subprocess,
            "run",
            lambda *args, returncode=child_code, **kwargs: completed(returncode),
        )
        assert terminal_cli._session(["example"]) == expected


def test_keyboard_interrupt_returns_shell_compatible_code():
    assert terminal_cli.main(
        ["--host", "operator@vps", "list"],
        session_runner=lambda argv: (_ for _ in ()).throw(KeyboardInterrupt),
    ) == 130
