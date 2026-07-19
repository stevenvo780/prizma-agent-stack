# Honest limits

The stack now demonstrates a deterministic single-VPS fleet, persistent
Clawbus broker, shared Docker network, aggregate desired state and authenticated
remote terminals. It does not claim the following:

- production-ready multi-tenant isolation;
- a hosted or Vercel-backed control plane or billing system;
- distributed workflow ownership, leases, or cross-host failover;
- automatic credential provisioning, rotation, escrow, or quota brokering;
- persistence of tmux or Ultimate Terminal sessions across VPS loss;
- that a successful container health check proves an AI provider is usable;
- that Clawbus authorization permits destructive, production, or secret
  operations without fresh human approval;
- that Zeus is a remote daemon or required platform service;
- zero-downtime upgrades across component protocol changes.
- validated Clawbus credentials or enforced room ACLs in the currently pinned
  public commit;
- publication to PyPI; this integration distribution is installed directly
  from its public Git repository so the Clawbus commit pin remains exact;

The demo specs intentionally avoid provider runtimes, Ultimate Terminal,
secrets, ports and privileged access. They now execute real participants on the
shared broker network and maintain heartbeat files. This proves the stack
contract, not that a paid AI provider is usable.

The generated credential bridge requires `/bin/sh` in images that declare
`secrets`; distroless images need a compatible wrapper of their own.

Vercel is not the durable Docker host. Its deployment contains only the public
dashboard and stateless HTTP validation/discovery APIs. Long-lived agent
containers, PTYs, broker rooms, heartbeats and filesystem state remain external.
It is optional and is not on the SSH, `agentctl`, Clawbus or Nexus control
path.

The supported deployment shape is one VPS. `prizma-fleet` uses a host-local
lock and does not provide cross-host discovery, failover, file synchronization
or credential brokering. `apply` does not prune by default and is not a
transactional rollout: if agent N fails, earlier agents may already have
changed. The intended snapshot is persisted before mutations and the failure
payload reports partial progress, but automatic rollback is not implemented.

Persistent terminal sessions survive SSH disconnects because tmux runs on the
VPS, but they do not survive loss of the VPS/tmux server. Keys sharing the same
Unix account share its Prizma session namespace. A one-shot `shell` remains a
new `docker exec`, not an attachment to an existing session.

The demo containers currently have no native Docker `HEALTHCHECK`. Docker can
report process state and restart/OOM metadata, but detection of a live process
that has stopped making progress depends on `prizma-stack doctor`, its managed
heartbeat and the Clawbus communication probe. Run that doctor from external
monitoring before treating the fleet as available.

SSH authorization grants operational access to the dedicated VPS account, and
Docker access may be equivalent to host-root authority depending on the daemon
configuration. Because the included `prizma-terminal-gateway` also exposes the
structured `fleet apply/restart` protocol requested for remote deployment, its
key is a fleet-administrator identity with Docker-equivalent authority, not a
terminal-only identity. Account creation,
public-key installation, sshd policy and revocation remain VPS provisioning
responsibilities.

The Docker runtime image records the stack source fingerprint, instance ID and
exact Clawbus Git pin, and `PRIZMA_STACK_SKIP_BUILD=1` verifies all three.
The Python base, APT repository and transitive package indexes are not a
bit-reproducible supply-chain lock. A VPS whose
Docker proxy blocks builds or whose network cannot reach that pin must use a
prebuilt, equivalently identified image; the launcher never silently substitutes
another dependency.

Before production use, add image signing/SBOM checks, network default-deny,
resource limits, read-only filesystems, per-tenant identities, backup/restore
tests, audit retention policy, negative ACL tests, and an explicit upgrade and
rollback procedure.
