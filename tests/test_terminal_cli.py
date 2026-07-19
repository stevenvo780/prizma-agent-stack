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


def tmux_record(
    *,
    target="demo/alpha",
    name="debug",
    container_id="a" * 64,
    stack="agent-stack",
    attached=0,
    windows=1,
    created=123456,
):
    fields = [
        terminal_cli.tmux_session_id(target, name),
        stack,
        target,
        name,
        container_id,
        str(attached),
        str(windows),
        str(created),
    ]
    return terminal_cli.TMUX_RECORD_SEPARATOR.join(fields)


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


def test_sessions_only_lists_valid_owned_tmux_sessions_and_filters_target():
    owned = tmux_record(name="debug", attached=2)
    other_target = tmux_record(target="other/beta", name="work")
    foreign = tmux_record(name="foreign", stack="someone-else")
    malformed = "not-a-record"

    def runner(argv, check=False):
        assert argv[:4] == ["tmux", "-L", terminal_cli.TMUX_SOCKET, "list-sessions"]
        return completed(stdout="\n".join((foreign, owned, malformed, other_target)))

    stdout = Stream()
    assert terminal_cli.main(["sessions", "demo/alpha"], runner=runner, stdout=stdout) == 0
    payload = json.loads(stdout.getvalue())
    assert payload["ok"] is True
    assert [(item["target"], item["name"]) for item in payload["sessions"]] == [
        ("demo/alpha", "debug")
    ]
    assert payload["sessions"][0]["attached"] == 2


def test_sessions_returns_empty_when_dedicated_tmux_server_does_not_exist():
    stdout = Stream()
    assert terminal_cli.main(
        ["sessions"],
        runner=lambda argv, check=False: completed(1, stderr="no server running on socket"),
        stdout=stdout,
    ) == 0
    assert json.loads(stdout.getvalue()) == {"ok": True, "sessions": []}


def test_new_session_uses_dedicated_tmux_socket_and_separate_docker_arguments():
    calls = []
    payload = ["printf", "%s", "a b", "$(touch /tmp/nope)", "; tmux new-session -s bad"]

    def runner(argv, check=False):
        calls.append(list(argv))
        if argv[0:3] == ["docker", "ps", "-aq"]:
            return completed(stdout="1\n")
        if argv[0:2] == ["docker", "inspect"]:
            return completed(stdout=inspect_item())
        if argv[0:4] == ["tmux", "-L", terminal_cli.TMUX_SOCKET, "display-message"]:
            return completed(1, stderr="can't find session")
        return completed()

    stdout = Stream()
    assert terminal_cli.main(
        ["new", "demo/alpha", "debug", "--workdir", "/agent/workspace", "--", *payload],
        runner=runner,
        stdout=stdout,
    ) == 0
    session_id = terminal_cli.tmux_session_id("demo/alpha", "debug")
    assert ["tmux", "-L", terminal_cli.TMUX_SOCKET, "new-session", "-d", "-s", session_id,
            "--", "sleep", "60"] in calls
    respawn = next(call for call in calls if len(call) > 3 and call[3] == "respawn-pane")
    assert respawn[:10] == [
        "tmux", "-L", terminal_cli.TMUX_SOCKET, "respawn-pane", "-k", "-t",
        f"{session_id}:0.0", "--", "docker", "exec",
    ]
    assert respawn[10:] == [
        "-i", "-t", "--workdir", "/agent/workspace", "a" * 64, *payload,
    ]
    assert json.loads(stdout.getvalue())["session"]["id"] == session_id


def test_new_session_cleans_up_only_its_exact_session_after_setup_failure():
    calls = []

    def runner(argv, check=False):
        calls.append(list(argv))
        if argv[0:3] == ["docker", "ps", "-aq"]:
            return completed(stdout="1\n")
        if argv[0:2] == ["docker", "inspect"]:
            return completed(stdout=inspect_item())
        if argv[3] == "display-message":
            return completed(1, stderr="can't find session")
        if argv[3] == "set-option":
            return completed(1, stderr="metadata failed")
        return completed()

    stderr = Stream()
    assert terminal_cli.main(
        ["new", "demo/alpha", "debug"], runner=runner, stderr=stderr
    ) == 2
    session_id = terminal_cli.tmux_session_id("demo/alpha", "debug")
    assert calls[-1] == [
        "tmux", "-L", terminal_cli.TMUX_SOCKET, "kill-session", "-t", session_id
    ]
    assert "metadata failed" in stderr.getvalue()


def test_attach_requires_tty_and_checks_session_ownership_before_tmux_client():
    owned = tmux_record()
    sessions = []

    def runner(argv, check=False):
        assert argv[3] == "display-message"
        return completed(stdout=owned)

    stderr = Stream()
    assert terminal_cli.main(
        ["attach", "demo/alpha", "debug"], runner=runner, stderr=stderr
    ) == 2
    assert "requires terminal" in stderr.getvalue()

    assert terminal_cli.main(
        ["attach", "demo/alpha", "debug"],
        runner=runner,
        session_runner=lambda argv: sessions.append(list(argv)) or 19,
        stdin=Stream(tty=True),
        stdout=Stream(tty=True),
    ) == 19
    assert sessions == [[
        "tmux", "-L", terminal_cli.TMUX_SOCKET, "attach-session", "-t",
        terminal_cli.tmux_session_id("demo/alpha", "debug"),
    ]]

    foreign_stderr = Stream()
    assert terminal_cli.main(
        ["attach", "demo/alpha", "debug"],
        runner=lambda argv, check=False: completed(stdout=tmux_record(stack="foreign")),
        session_runner=lambda argv: (_ for _ in ()).throw(AssertionError("must not attach")),
        stdin=Stream(tty=True),
        stdout=Stream(tty=True),
        stderr=foreign_stderr,
    ) == 2
    assert "not owned" in foreign_stderr.getvalue()


def test_kill_checks_ownership_and_kills_only_the_derived_session_id():
    calls = []

    def runner(argv, check=False):
        calls.append(list(argv))
        if argv[3] == "display-message":
            return completed(stdout=tmux_record())
        return completed()

    stdout = Stream()
    assert terminal_cli.main(
        ["kill", "demo/alpha", "debug"], runner=runner, stdout=stdout
    ) == 0
    expected_id = terminal_cli.tmux_session_id("demo/alpha", "debug")
    assert calls[-1] == [
        "tmux", "-L", terminal_cli.TMUX_SOCKET, "kill-session", "-t", expected_id
    ]
    assert json.loads(stdout.getvalue())["session"] == {
        "id": expected_id,
        "target": "demo/alpha",
        "name": "debug",
        "killed": True,
    }


def test_remote_persistent_session_protocol_uses_tty_only_for_attach():
    cases = [
        (["sessions", "demo/alpha"], "-T", "prizma-terminal sessions demo/alpha"),
        (["new", "demo/alpha", "debug", "--", "sh", "-l"], "-T",
         "prizma-terminal new demo/alpha debug -- sh -l"),
        (["kill", "demo/alpha", "debug"], "-T", "prizma-terminal kill demo/alpha debug"),
        (["attach", "demo/alpha", "debug"], "-t", "prizma-terminal attach demo/alpha debug"),
    ]
    for control, tty_flag, inner in cases:
        sessions = []
        assert terminal_cli.main(
            ["--host", "operator@vps", *control],
            session_runner=lambda argv: sessions.append(list(argv)) or 0,
            stdin=Stream(tty=True),
            stdout=Stream(tty=True),
        ) == 0
        assert sessions == [["ssh", tty_flag, "--", "operator@vps", inner]]


def test_fleet_protocol_runs_locally_and_remotely_without_a_tty(monkeypatch):
    observed = []

    def fake_fleet(argv, *, runner, stdout, stderr):
        observed.append((list(argv), runner, stdout, stderr))
        return 7

    monkeypatch.setattr(terminal_cli.fleetctl, "main", fake_fleet)
    output = Stream()
    error = Stream()
    runner = lambda argv, check=False: completed()
    assert terminal_cli.main(
        ["fleet", "--base-dir", "/srv/prizma", "doctor"],
        runner=runner,
        stdout=output,
        stderr=error,
    ) == 7
    assert observed == [(["--base-dir", "/srv/prizma", "doctor"], runner, output, error)]

    sessions = []
    assert terminal_cli.main(
        ["--host", "operator@vps", "fleet", "list"],
        session_runner=lambda argv: sessions.append(list(argv)) or 0,
        stdin=Stream(tty=True),
        stdout=Stream(tty=True),
    ) == 0
    assert sessions == [[
        "ssh", "-T", "--", "operator@vps", "prizma-terminal fleet list"
    ]]

    sessions.clear()
    assert terminal_cli.main(
        ["--host", "operator@vps", "fleet", "stop", "/srv/specs"],
        session_runner=lambda argv: sessions.append(list(argv)) or 0,
    ) == 0
    assert sessions == [[
        "ssh", "-T", "--", "operator@vps", "prizma-terminal fleet stop /srv/specs"
    ]]


def test_fleet_protocol_requires_an_operation():
    with pytest.raises(SystemExit) as error:
        terminal_cli.main(["fleet"])
    assert error.value.code == 2


@pytest.mark.parametrize("name", ["", "Bad", "has space", "../escape", "-option"])
def test_persistent_session_names_are_strictly_validated(name):
    with pytest.raises(terminal_cli.TerminalError):
        terminal_cli.tmux_session_id("demo/alpha", name)
