# Prizma Agent Stack

Prizma Agent Stack is the integration layer for a small, functional agent
fleet. The supported deployment model is VPS-first: the control-plane commands,
Docker daemon, agent files and long-running relays live on one durable VPS, and
operators reach that host over SSH. It keeps the responsibilities separate:

- **`ops/prizma-stack`** builds and reconciles the single-VPS golden path.
- **`prizma-fleet`** applies spec directories and provides aggregate lifecycle,
  health, logs and restart operations.
- **`prizma-terminal`** lists runtimes, opens one-shot shells and manages
  persistent tmux-backed sessions over SSH.
- **Clawbus** provides messaging, presence and delegation metadata between agents.
- **`agentctl`** validates agent specs and manages their Docker runtime.
- **Ultimate Terminal** optionally provides a browser UI and Nexus/Worker PTY
  transport from the same VPS.
- **Zeus** is an optional local DAG/TUI orchestrator; it is not required by the
  remote MVP.

The repository owns the public agent contract and lifecycle glue. It does not
vendor the source of Ultimate Terminal, Clawbus, or Zeus, and it never owns
provider credentials.

## Architecture

```mermaid
flowchart LR
    Human[Operator workstation] --> CLI[prizma-terminal]
    CLI -->|SSH| SSH[VPS SSH service]

    subgraph VPS[Durable VPS: control plane and runtime]
      SSH --> Control[prizma-fleet / agentctl / terminal gateway]
      Control --> Spec[Agent specs and host paths]
      Control --> Docker[Docker daemon]
      Docker --> Runtime[Agent runtimes]
      Runtime <--> Bus[Clawbus broker]
      Nexus[Ultimate Terminal Nexus, optional] <--> Worker[Worker / PTY, optional]
      Worker --> Runtime
    end

    Browser[Browser, optional] <--> Nexus
    Vercel[Vercel mirror/demo, optional] -. no control authority .-> Human
    Zeus[Zeus, optional local DAG/TUI] -. coordinates .-> Bus
```

Start from the [documentation index](docs/README.md). The primary references
are [architecture](docs/architecture.md), [quickstart](docs/quickstart.md), the
[VPS operations runbook](docs/vps-operations.md),
[remote terminal operations](docs/remote-terminal.md), the sanitized
[verified deployment record](docs/deployment-status.md), and
[honest limits](docs/limitations.md).

## Quickstart

Requirements: Python 3.12+, Git, Docker and tmux on the VPS. Docker is required
for the live lifecycle; the Clawbus unit smoke remains in-process.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'

ops/prizma-stack apply
prizma-fleet --base-dir "$PWD/.runtime" list
prizma-fleet --base-dir "$PWD/.runtime" doctor
ops/prizma-stack probe
```

The golden path builds one source-fingerprinted runtime image with an exact
Clawbus commit, creates the labeled
`prizma-stack-bus` network, starts the persistent `prizma-stack-clawbus`
broker, applies all three specs and proves `alpha → beta → alpha` plus a live
`gamma → probe` response:

```bash
ops/prizma-stack apply
ops/prizma-stack doctor
```

The demos now run real Clawbus participants over Docker DNS and publish a
managed heartbeat. They contain no provider secrets and expose no host ports.
The single-spec `agentctl` path remains available for low-level operations;
`prizma-fleet apply` is the normal multi-agent entrypoint.

Install this package on both the operator workstation and the VPS, then use the
SSH-facing terminal client from the workstation:

```bash
prizma-terminal --host user@vps list
prizma-terminal --host user@vps shell tenant/agent
prizma-terminal --host user@vps new tenant/agent work
prizma-terminal --host user@vps attach tenant/agent work
prizma-terminal --host user@vps fleet list
prizma-terminal --host user@vps fleet doctor
prizma-terminal --host user@vps fleet stop
```

`user@vps` and `tenant/agent` are placeholders, not provisioned identities.
The SSH account must be a dedicated VPS account authorized to operate this
fleet. See [remote terminal operations](docs/remote-terminal.md) for host-key,
SSH-agent, installation and manual-smoke guidance.

## Optional Vercel mirror/demo

The public web surface under `vercel/` is optional. It mirrors secret-free demo
specs and performs stateless contract validation, but it is not part of the
control plane and is not required to list, start, inspect or enter agents. It
deploys by direct upload with no Git provider integration. The browser path is:

1. Open [Vercel Drop](https://vercel.com/drop).
2. Upload `vercel/` or `dist/prizma-agent-stack-vercel-drop.zip`.
3. Choose the team and project name, then select **Deploy**.

The CLI remains available when `api.vercel.com` accepts the host network:

```bash
npm --prefix vercel test
npm --prefix vercel run check
npx vercel@latest --cwd vercel link --yes
npx vercel@latest --cwd vercel deploy --prod
```

Vercel never receives SSH access, Docker authority, provider credentials,
Clawbus membership or Nexus/PTY authority. `prizma-terminal`, `agentctl`,
Clawbus, Nexus and Workers remain anchored to the durable VPS.

## Agent spec

The canonical structural schema is
[`contracts/agent-spec.schema.json`](contracts/agent-spec.schema.json). A spec
declares identity, runtime, Clawbus routing metadata, optional Ultimate
Terminal metadata, optional secret **paths**, and an optional heartbeat check.
Secret values do not belong in YAML.

`agentctl` additionally enforces semantic constraints JSON Schema cannot
express portably, notably that `bus.alias` equals `agent` and that
credential-like environment variables use mounted `*_FILE` paths.

Secret names map deterministically to runtime variables without putting values
in the Docker configuration or rendered command. For example,
`clawbus-auth: /host/path` provides both `CLAWBUS_AUTH_FILE` and
`CLAWBUS_AUTH` inside the container; the value is read from the mounted file by
the generated `/bin/sh` entrypoint immediately before the declared command.

The pinned public Clawbus build proves transport and presence, but its current
HELLO token is only checked for presence and room ACLs are not enforced. Keep
that broker on a trusted network until the Clawbus repository publishes and
this project pins a release with real token validation and ACL enforcement.

```yaml
apiVersion: prizma.agent/v1
tenant: demo
agent: alpha
runtime:
  adapter: exec
  image: prizma-agent-stack-runtime:local
  command: ["prizma-demo-agent"]
  network: prizma-stack-bus
  env:
    AGENT_ROLE: alpha
bus:
  alias: alpha
  room: grp.demo
  url: ws://prizma-stack-clawbus:18791
ultimateTerminal:
  enabled: false
  workerName: demo-alpha
doctor:
  heartbeat:
    path: /agent/state/heartbeat
    maxAgeSeconds: 30
```

## Security

Read [SECURITY.md](SECURITY.md) before connecting a real provider account or
remote terminal. In particular:

- never mount `docker.sock` into an agent;
- never commit OAuth state, API keys, tokens, cookies, or `.env` files;
- use one secret root and one identity per tenant/agent;
- expose Nexus and Clawbus only behind explicit authentication and network
  policy;
- treat browser terminal access as full control of the target runtime.

## Status

This is a functional single-VPS control plane, not a hosted multi-tenant
service. Source-fingerprinted Docker bootstrap, durable desired state, aggregate fleet
health, a three-container Clawbus route, authenticated SSH terminals and
reconnectable terminal sessions are in scope. Vercel is only an optional
stateless mirror/demo. Cross-host failover, provider credential brokering and
hostile multi-tenant isolation are not claimed.

A sanitized reference deployment was accepted on 2026-07-19 with an
independent read-only review, zero P0/P1 findings, a complete communication
probe and an idempotent second `apply`. See the
[deployment record](docs/deployment-status.md); it is a point-in-time record,
not a replacement for `prizma-stack doctor`.

## License

MIT. Component dependencies retain their own licenses.
