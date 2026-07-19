# Functional architecture

## Responsibility map

| Component | Owns | Does not own |
|---|---|---|
| `ops/prizma-stack` | Source-fingerprinted broker image, Docker network, golden-path bootstrap and communication probe | Provider credentials, public hosting, multi-host scheduling |
| `prizma-fleet` | Directory apply/stop, durable desired state, aggregate doctor, inventory, logs and restart | Pruning by default, distributed locks, transactional rollback |
| `prizma-terminal` | Operator-side SSH invocation, runtime discovery, one-shot shells and persistent tmux sessions | Docker scheduling, secret custody, public web hosting |
| Ultimate Terminal | Browser terminal UI, Nexus relay, Worker-to-PTY transport | Delegation policy, workflow scheduling, container creation |
| Clawbus | Agent aliases, rooms, delivery, presence and delegation messages | Shell access, container lifecycle, provider credential custody |
| `agentctl` | Spec validation, deterministic runtime naming, render, spawn, status, doctor and stop | Provider selection, billing, terminal rendering |
| Zeus | Optional local multi-model DAG/TUI and harness routing | Required remote control-plane services or multi-host leases |

The production-shaped MVP has one authority boundary: the durable VPS. The
VPS owns the Docker daemon, specs, runtime directories, secret source files,
Clawbus broker and, when browser PTYs are enabled, Nexus and its Workers.
`prizma-terminal` crosses that boundary through SSH; it does not turn the
operator workstation or Vercel into a Docker control plane.

## Runtime flow

```mermaid
sequenceDiagram
    actor Operator
    participant T as prizma-terminal
    participant S as VPS SSH
    participant F as prizma-fleet
    participant A as agentctl
    participant D as Docker
    participant R as Agent runtime
    participant B as Clawbus
    participant W as Ultimate Terminal Worker
    participant N as Nexus / Client

    Operator->>T: list / shell / sessions / fleet
    T->>S: authenticated SSH request
    S->>D: remote prizma-terminal list / exec
    Operator->>S: administrative SSH session
    S->>F: apply specs/
    F->>F: validate all + acquire host lock
    F->>A: reconcile each desired spec
    A->>A: schema + safety checks
    A->>D: deterministic container request
    D-->>A: runtime started
    R->>B: HELLO identity handshake
    W->>N: authenticated outbound connection
    Operator->>N: open PTY session
    N->>W: input / resize
    W->>R: PTY input
    R->>B: message / delegation status
    S->>F: list / doctor / logs / restart
```

The SSH terminal path, Ultimate Terminal and Clawbus are parallel interfaces
over the same VPS-hosted runtime. SSH is the baseline operator path. Ultimate
Terminal/Nexus is an optional browser PTY path. Bus messages are structured
coordination. None substitutes for the lifecycle authority of `agentctl` next
to the Docker daemon.

## Why the control plane runs on the VPS

Docker resolves bind-mount source paths on the daemon host. Agent workspaces,
heartbeat paths and secret-file sources in a spec must therefore exist on the
VPS filesystem. Running `agentctl` on a workstation against a remote Docker
socket would resolve those paths on the wrong host and weakens the SSH
authority boundary. The supported flow runs `agentctl` and terminal remote
commands on the VPS, beside its Docker daemon. `prizma-fleet` serializes host
operations with `flock` and persists the operator's intended desired state
under `BASE/.fleet/desired.json`.

## Public contract

`contracts/agent-spec.schema.json` is the structural compatibility boundary.
The runtime object describes what `agentctl` starts. The bus and `ultimateTerminal`
objects contain connection metadata for their respective adapters. Optional
`secrets` entries are absolute file paths; values are resolved outside the
spec and must never be rendered into logs.

`agentctl` owns additional semantic validation that standard JSON Schema
cannot express, including equality between `agent` and `bus.alias` and the
ban on inline credential-like environment variables.

The deterministic runtime identity is derived from `tenant` and `agent`. A
spec is portable only when its image is immutable and its external endpoints
and secret files exist in the target environment.

Each rendered runtime receives the compatibility variables used by the pinned
Clawbus integrations (`CLAWBUS_AGENT`, `CLAWBUS_ROOM`, and
`CLAWBUS_BROKER_URL`), plus `HOME=/agent/home` and
`/agent/workspace` as its working directory. A desired-state fingerprint is
stored as a Docker label so `spawn` can reconcile drift instead of silently
reusing stale configuration. Reconciliation requires the operator's explicit
`--replace` flag. `doctor.heartbeat` is part of that fingerprint; `agentctl`
injects the managed heartbeat path and interval into compatible runtimes and
also reports Docker health, OOM state and restart count.

Secret names map to uppercase environment names (`clawbus-auth` becomes
`CLAWBUS_AUTH`). `agentctl` mounts the source read-only, exposes a parallel
`*_FILE` variable and, without rendering the value, uses `/bin/sh` inside the
container to export the value immediately before the declared command. This
matches current Clawbus and Ultimate Terminal environment-variable contracts.
Because that wrapper becomes the container entrypoint, a secret-bearing spec's
`runtime.command` must name the complete executable rather than relying on the
image's original `ENTRYPOINT`.

The deployed golden path is the executable integration boundary:
`ops/prizma-stack apply` builds the source-fingerprinted stack runtime, creates
the labeled bridge network, starts a persistent broker, applies the three real demo
participants through `prizma-fleet` and observes `alpha → beta → alpha` plus a
direct `gamma → probe` response from an independent probe. The isolated Docker
smoke remains as a credential-file bridge test.

## Optional Vercel boundary

`vercel/` is a separately deployable, stateless HTTP mirror/demo. It owns only
the public dashboard, secret-free demo discovery and pure JSON validation. It
is not a control-plane component and has no SSH access, Docker socket, provider
credentials, Clawbus registry or PTY authority.
Deployments are created from the local `vercel/` directory by Vercel Drop or
the Vercel CLI; no Git provider integration is required.

## Deployment boundary

The repository owns a Docker-native single-VPS topology under `ops/`; it does
not depend on the Compose plugin. Docker's `unless-stopped` policy supervises
the broker and agents across daemon restarts, while bind mounts keep the broker
registry and agent state on the VPS. The image, network, broker and demo room
names are fixed public golden-path contracts. Ultimate Terminal Nexus/Workers
remain optional external components pinned by `versions.lock.yaml`.

See [remote terminal operations](remote-terminal.md) for SSH identities,
installation order and the manual end-to-end smoke.

Zeus is disabled in the lock file and is not on the critical path. It can be
added as an operator-side client after its own release, licensing, and durable
ownership model are ready.

The pinned public Clawbus commit accepts any non-empty HELLO token and does not
enforce room ACLs. Its current deployment boundary is therefore a trusted
network; authentication and authorization are required before Internet or
hostile multi-tenant exposure.
