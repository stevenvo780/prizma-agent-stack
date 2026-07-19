from __future__ import annotations

import json
import os
import pwd
import shlex
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from prizma_agent_stack.agentctl import base_id
from prizma_agent_stack.terminal_gateway import GatewayError, parse_original_command


def test_gateway_accepts_list_and_shell_with_quoted_container_arguments():
    assert parse_original_command("prizma-terminal list") == ["list"]
    original = shlex.join([
        "prizma-terminal", "shell", "demo/alpha", "--", "printf", "%s", "a b", "$HOME",
    ])
    assert parse_original_command(original) == [
        "shell", "demo/alpha", "--", "printf", "%s", "a b", "$HOME",
    ]


def test_gateway_accepts_exact_persistent_session_protocol():
    assert parse_original_command("prizma-terminal sessions") == ["sessions"]
    assert parse_original_command("prizma-terminal sessions demo/alpha") == [
        "sessions", "demo/alpha"
    ]
    assert parse_original_command("prizma-terminal attach demo/alpha debug") == [
        "attach", "demo/alpha", "debug"
    ]
    assert parse_original_command("prizma-terminal kill demo/alpha debug") == [
        "kill", "demo/alpha", "debug"
    ]
    original = shlex.join([
        "prizma-terminal", "new", "demo/alpha", "debug", "--",
        "printf", "%s", "a b", "$(touch /tmp/nope)",
    ])
    assert parse_original_command(original) == [
        "new", "demo/alpha", "debug", "--",
        "printf", "%s", "a b", "$(touch /tmp/nope)",
    ]
    assert parse_original_command(
        "prizma-terminal fleet --base-dir /srv/prizma apply /srv/specs --replace"
    ) == ["fleet", "--base-dir", "/srv/prizma", "apply", "/srv/specs", "--replace"]


def test_gateway_allows_ssh_like_tokens_only_inside_the_container_command():
    assert parse_original_command(
        "prizma-terminal new demo/alpha debug -- printf --host --port"
    ) == ["new", "demo/alpha", "debug", "--", "printf", "--host", "--port"]


@pytest.mark.parametrize("value", [
    None,
    "",
    "bash",
    "prizma-terminal --host attacker list",
    "prizma-terminal --port 22 list",
    "prizma-terminal --identity-file /tmp/key list",
    "prizma-terminal --hos attacker list",
    "prizma-terminal --ho=attacker list",
    "prizma-terminal --por 2222 list",
    "prizma-terminal --identity-f /tmp/key list",
    "prizma-terminal sessions --host attacker",
    "prizma-terminal new demo/alpha debug --por 2222",
    "prizma-terminal attach demo/alpha debug --identity-f /tmp/key",
    "prizma-terminal kill demo/alpha debug --ho=attacker",
    "prizma-terminal validate demo/alpha",
    "prizma-terminal nonsense list",
    "prizma-terminal tmux new-session -s escape",
])
def test_gateway_rejects_host_shell_and_nested_ssh(value):
    with pytest.raises(GatewayError):
        parse_original_command(value)


def _reserve_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _wait_for_listener(process: subprocess.Popen[str], port: int) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            _, stderr = process.communicate()
            raise AssertionError(f"ephemeral sshd exited early: {stderr}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                return
        except OSError:
            time.sleep(0.05)
    raise AssertionError("ephemeral sshd did not start listening")


@pytest.mark.skipif(
    os.getenv("PRIZMA_SSH_E2E") != "1",
    reason="set PRIZMA_SSH_E2E=1 and PRIZMA_SSH_E2E_IMAGE to run isolated sshd/Docker E2E",
)
def test_opt_in_ephemeral_sshd_forcecommand_and_terminal_protocol(tmp_path):
    """Exercise a private sshd config and one exact disposable container.

    This never changes the machine sshd configuration or the user's
    authorized_keys. The image must already exist locally; the test never pulls.
    """
    image = os.getenv("PRIZMA_SSH_E2E_IMAGE")
    if not image:
        pytest.skip("PRIZMA_SSH_E2E_IMAGE must name a preloaded image with /bin/sh")
    required = {name: shutil.which(name) for name in ("docker", "ssh", "ssh-keygen", "sshd", "tmux")}
    missing = sorted(name for name, path in required.items() if path is None)
    if missing:
        pytest.skip(f"missing E2E prerequisites: {', '.join(missing)}")
    inspected = subprocess.run(
        [required["docker"], "image", "inspect", image], text=True, capture_output=True, check=False
    )
    if inspected.returncode != 0:
        pytest.skip(f"PRIZMA_SSH_E2E_IMAGE is not preloaded: {image}")

    bin_dir = Path(sys.executable).absolute().parent
    gateway = bin_dir / "prizma-terminal-gateway"
    terminal = bin_dir / "prizma-terminal"
    if not gateway.is_file() or not terminal.is_file():
        pytest.skip("install the package console scripts in the active Python environment")

    client_key = tmp_path / "client-key"
    host_key = tmp_path / "host-key"
    for key_path in (client_key, host_key):
        subprocess.run(
            [required["ssh-keygen"], "-q", "-t", "ed25519", "-N", "", "-f", str(key_path)],
            check=True,
        )

    path_parts = []
    for executable in (required["docker"], required["tmux"], str(bin_dir / "python")):
        parent = str(Path(executable).resolve().parent)
        if parent not in path_parts:
            path_parts.append(parent)
    for parent in os.defpath.split(os.pathsep):
        if parent not in path_parts:
            path_parts.append(parent)
    wrapper = tmp_path / "gateway-wrapper"
    fleet_base = tmp_path / "fleet"
    docker_environment = ""
    for variable in ("DOCKER_HOST", "DOCKER_CONTEXT"):
        value = os.getenv(variable)
        if value:
            docker_environment += f"{variable}={shlex.quote(value)}\nexport {variable}\n"
    wrapper.write_text(
        "#!/bin/sh\n"
        f"PATH={shlex.quote(os.pathsep.join(path_parts))}\n"
        "export PATH\n"
        f"AGENTCTL_BASE_DIR={shlex.quote(str(fleet_base))}\n"
        "export AGENTCTL_BASE_DIR\n"
        f"{docker_environment}"
        f"exec {shlex.quote(str(gateway))}\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o700)
    public_key = client_key.with_suffix(".pub").read_text(encoding="utf-8").strip()
    authorized_keys = tmp_path / "authorized_keys"
    authorized_keys.write_text(
        f'command="{wrapper}",no-agent-forwarding,no-port-forwarding,no-X11-forwarding,no-user-rc '
        f"{public_key}\n",
        encoding="utf-8",
    )
    authorized_keys.chmod(0o600)

    port = _reserve_loopback_port()
    username = pwd.getpwuid(os.getuid()).pw_name
    sshd_config = tmp_path / "sshd_config"
    sshd_config.write_text(
        "\n".join((
            f"Port {port}",
            "ListenAddress 127.0.0.1",
            f"HostKey {host_key}",
            f"PidFile {tmp_path / 'sshd.pid'}",
            f"AuthorizedKeysFile {authorized_keys}",
            "StrictModes no",
            "PubkeyAuthentication yes",
            "AuthenticationMethods publickey",
            "PasswordAuthentication no",
            "KbdInteractiveAuthentication no",
            "UsePAM no",
            "PermitEmptyPasswords no",
            "PermitUserEnvironment no",
            "UseDNS no",
            "PrintMotd no",
            f"AllowUsers {username}",
            "LogLevel ERROR",
            "",
        )),
        encoding="utf-8",
    )

    token = uuid.uuid4().hex[:10]
    tenant = "e2e"
    agent = f"agent{token}"
    target = f"{tenant}/{agent}"
    container_name = f"prizma-{tenant}-{agent}"
    container_id = ""
    sshd_process: subprocess.Popen[str] | None = None
    ssh_base = [
        required["ssh"], "-p", str(port), "-i", str(client_key),
        "-o", "IdentitiesOnly=yes",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "LogLevel=ERROR",
    ]

    def remote(command: list[str], *, tty: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*ssh_base, "-tt" if tty else "-T", f"{username}@127.0.0.1", shlex.join(command)],
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
            env={**os.environ, "TERM": "xterm-256color"} if tty else None,
        )

    try:
        started = subprocess.run(
            [
                required["docker"], "run", "-d", "--name", container_name,
                "--label", "io.prizma.stack=agent-stack",
                "--label", f"io.prizma.base-id={base_id(fleet_base)}",
                "--label", f"io.prizma.tenant={tenant}",
                "--label", f"io.prizma.agent={agent}",
                image, "sh", "-lc", "sleep 300",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        assert started.returncode == 0, started.stderr
        container_id = started.stdout.strip()

        sshd_process = subprocess.Popen(
            [required["sshd"], "-D", "-e", "-f", str(sshd_config)],
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        _wait_for_listener(sshd_process, port)

        listed = remote(["prizma-terminal", "list"])
        assert listed.returncode == 0, listed.stderr
        agents = json.loads(listed.stdout)["agents"]
        assert any(item["target"] == target and item["id"] == container_id for item in agents)
        fleet = remote(["prizma-terminal", "fleet", "list"])
        assert fleet.returncode == 0, fleet.stderr
        assert any(item["target"] == target for item in json.loads(fleet.stdout)["agents"])

        rejected = remote(["uname", "-a"])
        assert rejected.returncode == 2
        assert "only prizma-terminal is allowed" in rejected.stderr

        shell = remote(
            ["prizma-terminal", "shell", target, "--", "sh", "-lc", "printf PRIZMA_SSH_E2E"],
            tty=True,
        )
        assert shell.returncode == 0, shell.stderr
        assert "PRIZMA_SSH_E2E" in shell.stdout
        signaled = remote(
            ["prizma-terminal", "shell", target, "--", "sh", "-lc", "kill -TERM $$"]
        )
        assert signaled.returncode == 143, signaled.stderr

        created = remote([
            "prizma-terminal", "new", target, "debug", "--", "sh", "-lc", "sleep 300"
        ])
        assert created.returncode == 0, created.stderr
        assert json.loads(created.stdout)["session"]["target"] == target
        sessions = remote(["prizma-terminal", "sessions", target])
        assert sessions.returncode == 0, sessions.stderr
        assert [(item["target"], item["name"]) for item in json.loads(sessions.stdout)["sessions"]] == [
            (target, "debug")
        ]
        attached = subprocess.Popen(
            [
                *ssh_base, "-tt", f"{username}@127.0.0.1",
                shlex.join(["prizma-terminal", "attach", target, "debug"]),
            ],
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "TERM": "xterm-256color"},
        )
        time.sleep(0.2)
        assert attached.stdin is not None
        attached.stdin.write("\x02d")  # tmux default prefix followed by detach.
        attached.stdin.flush()
        attach_stdout, attach_stderr = attached.communicate(timeout=10)
        assert attached.returncode == 0, (attach_stdout, attach_stderr)
        sessions_after_attach = remote(["prizma-terminal", "sessions", target])
        assert sessions_after_attach.returncode == 0, sessions_after_attach.stderr
        assert json.loads(sessions_after_attach.stdout)["sessions"][0]["attached"] == 0
        killed = remote(["prizma-terminal", "kill", target, "debug"])
        assert killed.returncode == 0, killed.stderr
    finally:
        subprocess.run(
            [str(terminal), "kill", target, "debug"],
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if sshd_process is not None:
            sshd_process.terminate()
            try:
                sshd_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                sshd_process.kill()
                sshd_process.wait(timeout=5)
        if container_id:
            subprocess.run(
                [required["docker"], "rm", "-f", container_name],
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
