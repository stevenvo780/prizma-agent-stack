# Honest limits

The MVP demonstrates a deterministic local Docker lifecycle and a separate
in-process Clawbus transport path. It documents how three independent
components fit together. It does not claim the following:

- production-ready multi-tenant isolation;
- a hosted or Vercel-backed control plane or billing system;
- distributed workflow ownership, leases, or cross-host failover;
- automatic credential provisioning, rotation, escrow, or quota brokering;
- persistence of Ultimate Terminal PTY sessions across Nexus restarts;
- that a successful container health check proves an AI provider is usable;
- that Clawbus authorization permits destructive, production, or secret
  operations without fresh human approval;
- that Zeus is a remote daemon or required platform service;
- zero-downtime upgrades across component protocol changes.
- validated Clawbus credentials or enforced room ACLs in the currently pinned
  public commit;
- publication to PyPI; this integration distribution is installed directly
  from its public Git repository so the Clawbus commit pin remains exact;

The demo specs intentionally avoid provider runtimes, Ultimate Terminal
sessions, secrets, ports, and privileged access. The plain specs prove the
lifecycle boundary. The packaged Clawbus smoke is an in-process transport
check, while the Linux-only Docker smoke overrides the image/network and proves
three separately deployed containers can complete a bus round trip. Neither
proves a paid AI provider is usable.

The generated credential bridge requires `/bin/sh` in images that declare
`secrets`; distroless images need a compatible wrapper of their own.

Vercel is not the durable Docker host. Its deployment contains only the public
dashboard and stateless HTTP validation/discovery APIs. Long-lived agent
containers, PTYs, broker rooms, heartbeats and filesystem state remain external.
It is optional and is not on the SSH, `agentctl`, Clawbus or Nexus control
path.

The supported deployment shape is one VPS. `prizma-terminal` does not provide
cross-host discovery, failover, file synchronization or credential brokering.
SSH authorization grants operational access to the dedicated VPS account, and
Docker access may be equivalent to host-root authority depending on the daemon
configuration. The included `prizma-terminal-gateway` limits a terminal-only
SSH key to `list` and `shell`, but account creation, public-key installation,
sshd policy and revocation remain VPS provisioning responsibilities.

Before production use, add image signing/SBOM checks, network default-deny,
resource limits, read-only filesystems, per-tenant identities, backup/restore
tests, audit retention policy, negative ACL tests, and an explicit upgrade and
rollback procedure.
