"""OpenSSH ForceCommand dispatcher for the restricted terminal account."""

from __future__ import annotations

import os
import shlex
import sys
from collections.abc import Sequence

from prizma_agent_stack import terminal_cli


class GatewayError(ValueError):
    """Raised when SSH_ORIGINAL_COMMAND is outside the terminal protocol."""


FORBIDDEN_REMOTE_OPTIONS = ("--host", "--port", "--identity-file")


def _is_forbidden_remote_option(token: str) -> bool:
    option_token = token.split("=", 1)[0]
    for option in FORBIDDEN_REMOTE_OPTIONS:
        if token == option or token.startswith(option + "="):
            return True
        if option_token.startswith("--") and option.startswith(option_token):
            return True
    return False


def parse_original_command(value: str | None) -> list[str]:
    if not value:
        raise GatewayError("an explicit terminal command is required")
    if "\0" in value:
        raise GatewayError("invalid command")
    try:
        argv = shlex.split(value, posix=True)
    except ValueError as exc:
        raise GatewayError("invalid command quoting") from exc
    if not argv or argv[0] != "prizma-terminal":
        raise GatewayError("only prizma-terminal is allowed")

    control = argv[1:]
    if not control or control[0] not in terminal_cli.REMOTE_ACTIONS:
        allowed = ", ".join(sorted(terminal_cli.REMOTE_ACTIONS))
        raise GatewayError(f"the first operation must be one of: {allowed}")
    boundary = control.index("--") if "--" in control else len(control)
    for token in control[:boundary]:
        if _is_forbidden_remote_option(token):
            raise GatewayError("nested SSH options are not allowed")
    return control


def main(argv: Sequence[str] | None = None) -> int:
    del argv  # ForceCommand never trusts arguments from authorized_keys.
    try:
        command = parse_original_command(os.environ.get("SSH_ORIGINAL_COMMAND"))
    except GatewayError as exc:
        print(f"prizma-terminal-gateway: {exc}", file=sys.stderr)
        return 2
    return terminal_cli.main(command)


if __name__ == "__main__":
    raise SystemExit(main())
