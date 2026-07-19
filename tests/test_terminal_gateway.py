from __future__ import annotations

import shlex

import pytest

from prizma_agent_stack.terminal_gateway import GatewayError, parse_original_command


def test_gateway_accepts_list_and_shell_with_quoted_container_arguments():
    assert parse_original_command("prizma-terminal list") == ["list"]
    original = shlex.join([
        "prizma-terminal", "shell", "demo/alpha", "--", "printf", "%s", "a b", "$HOME",
    ])
    assert parse_original_command(original) == [
        "shell", "demo/alpha", "--", "printf", "%s", "a b", "$HOME",
    ]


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
    "prizma-terminal validate demo/alpha",
    "prizma-terminal nonsense list",
])
def test_gateway_rejects_host_shell_and_nested_ssh(value):
    with pytest.raises(GatewayError):
        parse_original_command(value)
