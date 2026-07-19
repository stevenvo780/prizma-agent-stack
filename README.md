# Prizma Agent Stack

Prizma Agent Stack is the integration layer for a small, functional agent
fleet. The supported deployment model is VPS-first: the control-plane commands,
Docker daemon, agent files and long-running relays live on one durable VPS, and
operators reach that host over SSH. It keeps five responsibilities separate:

- **`prizma-terminal`** is the operator-side SSH client for listing runtimes and
  opening a shell on the VPS.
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
      SSH --> Control[agentctl / terminal remote command]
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

See [architecture](docs/architecture.md), [quickstart](docs/quickstart.md),
[remote terminal operations](docs/remote-terminal.md), and
[honest limits](docs/limitations.md) for the complete boundary.

## Quickstart

Requirements: Python 3.12+ and Git. Docker is required only for the live
`agentctl` lifecycle; the Clawbus smoke is in-process.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'

agentctl --base-dir "$PWD/.runtime" validate specs/demo/alpha.yaml
agentctl --base-dir "$PWD/.runtime" render specs/demo/alpha.yaml --format yaml
agentctl --base-dir "$PWD/.runtime" --dry-run spawn specs/demo/alpha.yaml
agentctl --base-dir "$PWD/.runtime" --dry-run spawn specs/demo/beta.yaml \
  --image ghcr.io/your-org/your-agent@sha256:YOUR_DIGEST

prizma-agent-smoke
```

The Docker verification builds `docker/demo-agent.Dockerfile` and runs a real
three-container route through `agentctl` and Clawbus, including the mounted
credential-file bridge:

```bash
docker build -f docker/demo-agent.Dockerfile -t prizma-agent-stack-demo:local .
prizma-agent-docker-smoke --image prizma-agent-stack-demo:local
```

For the live `spawn → status → doctor → stop` path, use the commands in
[docs/quickstart.md](docs/quickstart.md). The demo specs run
`alpine:3.20` with `sleep`; they contain no secrets and expose no ports.
Managed configuration drift is reported and can be reconciled explicitly with
`agentctl spawn SPEC --replace`.

Install this package on both the operator workstation and the VPS, then use the
SSH-facing terminal client from the workstation:

```bash
prizma-terminal --host user@vps list
prizma-terminal --host user@vps shell tenant/agent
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
  image: alpine:3.20
  command: ["sh", "-lc", "sleep 3600"]
  env:
    AGENT_ROLE: alpha
bus:
  alias: alpha
  room: grp.demo
  url: ws://127.0.0.1:18791
ultimateTerminal:
  enabled: false
  workerName: demo-alpha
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

This is an MVP integration layer, not a hosted multi-tenant service. A
single-VPS Docker lifecycle, SSH operator path, transport smoke, and a
three-container agent round trip are in scope. Vercel is only an optional
stateless mirror/demo. Billing, durable distributed workflow ownership,
cross-host failover, credential brokering, and production hardening are not
claimed.

## License

MIT. Component dependencies retain their own licenses.
