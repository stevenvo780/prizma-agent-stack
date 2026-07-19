# Functional architecture

## Responsibility map

| Component | Owns | Does not own |
|---|---|---|
| Ultimate Terminal | Browser terminal UI, Nexus relay, Worker-to-PTY transport | Delegation policy, workflow scheduling, container creation |
| Clawbus | Agent aliases, rooms, delivery, presence and delegation messages | Shell access, container lifecycle, provider credential custody |
| `agentctl` | Spec validation, deterministic runtime naming, render, spawn, status, doctor and stop | Provider selection, billing, terminal rendering |
| Zeus | Optional local multi-model DAG/TUI and harness routing | Required remote control-plane services or multi-host leases |

## Runtime flow

```mermaid
sequenceDiagram
    actor Operator
    participant A as agentctl
    participant D as Docker
    participant R as Agent runtime
    participant B as Clawbus
    participant W as Ultimate Terminal Worker
    participant N as Nexus / Client

    Operator->>A: validate spec
    A->>A: schema + safety checks
    Operator->>A: spawn spec
    A->>D: deterministic container request
    D-->>A: runtime started
    R->>B: HELLO identity handshake
    W->>N: authenticated outbound connection
    Operator->>N: open PTY session
    N->>W: input / resize
    W->>R: PTY input
    R->>B: message / delegation status
    Operator->>A: status / doctor / stop
```

Ultimate Terminal and Clawbus are parallel control surfaces over the same
runtime. Terminal input is imperative and high privilege; bus messages are
structured coordination. Neither is a substitute for the other.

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
`--replace` flag.

Secret names map to uppercase environment names (`clawbus-auth` becomes
`CLAWBUS_AUTH`). `agentctl` mounts the source read-only, exposes a parallel
`*_FILE` variable and, without rendering the value, uses `/bin/sh` inside the
container to export the value immediately before the declared command. This
matches current Clawbus and Ultimate Terminal environment-variable contracts.
Because that wrapper becomes the container entrypoint, a secret-bearing spec's
`runtime.command` must name the complete executable rather than relying on the
image's original `ENTRYPOINT`.

The Docker smoke is the executable integration boundary: it builds the demo
runtime, starts a host broker, mounts an ephemeral Clawbus auth file, deploys
three containers with `agentctl`, and observes the `alpha → beta → alpha` route
from an independent controller.

## Vercel boundary

`vercel/` is a separately deployable, stateless HTTP control surface. It owns
the public dashboard, secret-free demo discovery and pure JSON validation. It
has no Docker socket, provider credentials, Clawbus registry or PTY authority.
Deployments are created from the local `vercel/` directory by Vercel Drop or
the Vercel CLI; no Git provider integration is required.

## Deployment boundary

This repository deliberately contains no invented Docker Compose topology.
`agentctl` is the lifecycle entrypoint. Ultimate Terminal and Clawbus are
independently deployed dependencies pinned by `versions.lock.yaml`; their
operational manifests and release processes remain in their own repositories.

Zeus is disabled in the lock file and is not on the critical path. It can be
added as an operator-side client after its own release, licensing, and durable
ownership model are ready.

The pinned public Clawbus commit accepts any non-empty HELLO token and does not
enforce room ACLs. Its current deployment boundary is therefore a trusted
network; authentication and authorization are required before Internet or
hostile multi-tenant exposure.
