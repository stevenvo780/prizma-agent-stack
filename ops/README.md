# VPS stack bootstrap

`ops/prizma-stack` owns the functional single-VPS golden path without requiring
the Docker Compose plugin. It builds one source-fingerprinted image with the
exact Clawbus commit, creates one labeled
bridge network, supervises a persistent Clawbus broker with Docker's
`unless-stopped` policy, reconciles the three public demo specs through
`agentctl`, and proves an actual `alpha -> beta -> alpha` message route plus a
live response from `gamma`.

```bash
ops/prizma-stack config
ops/prizma-stack apply
ops/prizma-stack status
ops/prizma-stack doctor
ops/prizma-stack down
```

`apply` is idempotent. Docker provenance attestations are disabled for this
local-only runtime image so an unchanged cached build keeps a stable image ID.
Stack mutations share a non-blocking host lock. It uses
`--replace` only for containers already carrying
the Prizma agent ownership label. The bootstrap refuses same-named networks,
images, or broker containers without its expected instance ownership labels.
The runtime image carries the stack source fingerprint; rebuilding the same
tag therefore replaces stale agent containers instead of mixing revisions. `down`
stops the exact demo agents and broker but deliberately preserves containers,
the bridge network, workspaces, and broker registry for a later `apply`.

Default resources:

- image: `prizma-agent-stack-runtime:local`
- network: `prizma-stack-bus`
- broker container: `prizma-stack-clawbus`
- room: `grp.demo`
- state: `.runtime/stack/clawbus`

The persistent roots can be changed with `PRIZMA_STACK_STATE_DIR` and
`AGENTCTL_BASE_DIR`; `AGENTCTL_BIN` and `FLEETCTL_BIN` can select particular
installed CLIs. Set `PRIZMA_STACK_INSTANCE` when the state root can move; by
default its identity is derived from the absolute stack state path. The image,
network, broker and room names intentionally remain
fixed because they are the public demo contract. These are topology settings,
not credentials. The bootstrap does not create tokens or provider accounts.
The pinned Clawbus broker still only requires a non-empty HELLO field, so this
stack must remain on its trusted Docker network until real broker
authentication is available.

The complete installation, update, verification and recovery procedure is in
the [VPS operations runbook](../docs/vps-operations.md).
