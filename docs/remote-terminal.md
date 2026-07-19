# VPS-first remote terminal

## Supported topology

The durable VPS is the control-plane and runtime boundary. The operator
workstation has an SSH client and `prizma-terminal`; it does not need Docker
access. The VPS runs the remote terminal command, `agentctl`, Docker and
Clawbus. Nexus and Ultimate Terminal Workers also run there when the optional
browser terminal is enabled.

```mermaid
flowchart LR
    Operator[Operator workstation] --> CLI[prizma-terminal]
    CLI -->|SSH| Account[Dedicated VPS account]
    Account --> Control[agentctl / terminal remote command]
    Control --> Docker[Docker daemon]
    Docker --> Agents[tenant/agent containers]
    Agents <--> Clawbus[Clawbus broker]
    Browser[Browser, optional] <--> Nexus[Nexus, optional]
    Nexus <--> Worker[Worker / PTY, optional]
    Worker --> Agents
    Vercel[Vercel mirror/demo, optional] -. no authority .-> Operator
```

The expected operator interface is:

```bash
prizma-terminal --host user@vps list
prizma-terminal --host user@vps shell tenant/agent
```

`user@vps` and `tenant/agent` are placeholders. `list` discovers runtimes
managed on that VPS. `shell` attaches to the selected runtime; terminal input
therefore has the same practical impact as interactive access to that agent.
Without `--host`, the same CLI operates against the local Docker daemon. With
`--host`, it asks OpenSSH to run `prizma-terminal` on the VPS; it does not
connect directly to a remote Docker socket.

OpenSSH-specific selection remains explicit when needed:

```bash
prizma-terminal --host user@vps --port PORT --identity-file /path/to/private-key list
prizma-terminal --host user@vps shell tenant/agent --user USER --workdir /path -- COMMAND
```

These are placeholders. If no `COMMAND` is supplied, `shell` opens `/bin/sh`.
The client allocates a remote TTY only when its input and output are terminals,
so the same commands can be used in non-interactive checks without fabricating
a TTY.

## Install the VPS side

1. Provision a dedicated Unix account for the fleet. Give only that account
   ownership of the repository checkout, runtime base directory, agent
   workspaces and secret source files.
2. Install Python 3.12, Git, Docker and tmux using the VPS operating system's trusted
   package path. Prefer rootless Docker for the dedicated account. Membership
   in a rootful Docker group is normally equivalent to host-root authority.
3. Log in as the dedicated account and install this package:

   ```bash
   cd /path/to/prizma-agent-stack
   python3.12 -m venv .venv
   . .venv/bin/activate
   python -m pip install --upgrade pip
   python -m pip install -e '.[dev]'
   docker version
   agentctl --help
   prizma-fleet --help
   prizma-terminal --help
   tmux -V
   ```

   The remote client invokes `prizma-terminal` by name. Install its console
   script in a stable location included in the dedicated account's
   non-interactive SSH `PATH`; merely activating a virtual environment in an
   interactive login is insufficient. Verify this from the workstation:

   ```bash
   ssh user@vps 'command -v prizma-terminal && prizma-terminal --help'
   ```

4. Run `ops/prizma-stack apply` to build and supervise the pinned Clawbus
   broker, shared network and demo fleet. If browser PTYs are required, install
   the pinned Nexus/Worker components according to their upstream instructions.
5. Store agent specs and every bind-mount source path on the VPS. In
   particular, `secrets` paths name files on the VPS, not files on the operator
   workstation.

`agentctl` must execute beside the Docker daemon. Docker interprets bind-mount
source paths on the daemon host; sending a locally rendered Docker operation to
a remote daemon does not copy workspaces or secret files and can bind the wrong
path.

## Persistent sessions

One-shot `shell` exits with its SSH connection. For work that must survive a
network interruption, use the tmux-backed VPS session protocol:

```bash
prizma-terminal --host user@vps new tenant/agent work
prizma-terminal --host user@vps sessions tenant/agent
prizma-terminal --host user@vps attach tenant/agent work
prizma-terminal --host user@vps kill tenant/agent work
```

`new` is detached and does not require a local TTY. `attach` requires terminal
input and output. A command can be selected without exposing tmux itself:

```bash
prizma-terminal --host user@vps new tenant/agent work \
  --workdir /agent/workspace -- bash -l
```

Sessions share the dedicated Unix account's isolated
`tmux -L prizma-agent-stack` socket. They survive SSH disconnects, not loss of
the VPS or tmux server.

The same authenticated gateway exposes the structured fleet lifecycle without
granting a generic host shell. Specs and bind sources must already exist on the
VPS:

```bash
prizma-terminal --host user@vps fleet list
prizma-terminal --host user@vps fleet doctor
prizma-terminal --host user@vps fleet apply /srv/prizma/specs --replace
prizma-terminal --host user@vps fleet logs tenant/agent --tail 100
prizma-terminal --host user@vps fleet restart tenant/agent
prizma-terminal --host user@vps fleet stop
```

## Configure SSH from the operator workstation

Use public-key authentication. Keep the private key on the workstation, load
it into `ssh-agent` when appropriate, and install only its public key in the
dedicated VPS account's `authorized_keys`. Do not copy private keys, provider
tokens or SSH-agent sockets into the repository or agent containers. Agent
forwarding is not required. `--identity-file` is passed to the local OpenSSH
client; `prizma-terminal` does not read or forward that key to the VPS.

Record the VPS host key in the workstation's `known_hosts` and verify its
fingerprint through an independent channel before the first operational
connection. Keep strict host-key checking enabled; do not paper over a changed
host key with `StrictHostKeyChecking=no`.

Verify the plain SSH boundary before using the wrapper:

```bash
ssh user@vps true
prizma-terminal --host user@vps list
```

The destination is intentionally supplied by the operator. This repository
does not define a domain, IP address or Unix username.

## Restricted SSH account

`prizma-terminal-gateway` is the implemented OpenSSH `ForceCommand`
dispatcher. It reads `SSH_ORIGINAL_COMMAND`, accepts only local
`list`, `shell`, `sessions`, `new`, `attach`, `kill` and structured `fleet`
operations, rejects
nested SSH destinations and tmux commands, and then applies the same Docker
ownership checks as the host CLI.

After confirming the absolute console-script path on the VPS, prefix the
operator's public-key entry in the dedicated account's `authorized_keys`:

```text
command="/absolute/path/to/prizma-terminal-gateway",no-agent-forwarding,no-port-forwarding,no-X11-forwarding,no-user-rc <operator-public-key-entry>
```

Replace both placeholders during VPS provisioning; never put a private key in
this file or repository. Do **not** add `restrict` or `no-pty`: interactive
`docker exec -t` requires the SSH server to allocate a PTY. The explicit
forwarding restrictions still prevent this fleet-administrator key from being
used as a generic network tunnel. Because `fleet apply` can start arbitrary
spec-authorized Docker workloads, possession of this key must be treated as
Docker-administrator authority. Use a separate operator identity if an SSH port
forward to Nexus is intentionally required.

Test the forced command before relying on it:

```bash
prizma-terminal --host user@vps list
prizma-terminal --host user@vps shell tenant/agent
prizma-terminal --host user@vps new tenant/agent work
prizma-terminal --host user@vps attach tenant/agent work
ssh user@vps 'uname -a'   # must be rejected by the gateway
```

## Manual smoke

Run the first four steps on the VPS from the repository checkout:

1. Verify the in-process route:

   ```bash
   prizma-agent-smoke
   ```

2. Deploy the source-fingerprinted broker/network/fleet golden path:

   ```bash
   ops/prizma-stack apply
   ops/prizma-stack doctor
   ```

3. Inspect aggregate desired and actual state:

   ```bash
   prizma-fleet --base-dir "$PWD/.runtime" list
   prizma-fleet --base-dir "$PWD/.runtime" doctor
   ```

4. Confirm Clawbus is reachable from the intended runtime network. If the
   optional browser route is in scope, also confirm the Worker appears in Nexus
   before treating the deployment as ready.

Then run from the operator workstation:

```bash
prizma-terminal --host user@vps list
prizma-terminal --host user@vps shell demo/alpha
prizma-terminal --host user@vps new demo/alpha smoke
prizma-terminal --host user@vps attach demo/alpha smoke
prizma-terminal --host user@vps kill demo/alpha smoke
```

Confirm that `list` reports `demo/alpha`, that the shell opens in that runtime,
and that exiting returns to the workstation. Finally clean up on the VPS:

```bash
ops/prizma-stack down
```

Do not use Vercel availability as a readiness signal. The optional Vercel
mirror/demo has no path to SSH, Docker, Clawbus, Nexus or the agent filesystem.

The repository also contains an opt-in isolated E2E which creates temporary
host/client keys, a loopback sshd configuration and one exact disposable
container without changing global sshd state:

```bash
PRIZMA_SSH_E2E=1 PRIZMA_SSH_E2E_IMAGE=alpine:3.20 \
  pytest -q tests/test_terminal_gateway.py::test_opt_in_ephemeral_sshd_forcecommand_and_terminal_protocol
```

The image must already be present; the test never pulls it.
