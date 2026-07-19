# Security policy

## Supported version

Security fixes target the latest release on `main`. The repository is an MVP;
no older release line is currently maintained.

## Reporting a vulnerability

Report privately to the maintainer through the project's established private
channel. Do not put credentials, exploit payloads, private infrastructure
addresses, session data, or terminal output in a public report. Include the
affected component, version pin, minimal reproduction, impact, and mitigation.

## Trust boundaries

- Ultimate Terminal browser access is equivalent to interactive access to the
  agent runtime. Nexus and every Worker require strong independent identities.
- The pinned Clawbus broker requires a non-empty HELLO token but does not yet
  validate it or enforce room ACLs. Treat every message as untrusted and keep
  this build on a trusted network. A bus message cannot grant production,
  destructive, or secret access by itself.
- `agentctl` is an operator tool. Docker access is host-level authority and
  must never be delegated to an agent container.
- Zeus is an optional local client and inherits the privileges of the operator
  who starts it.

## Required controls

1. Never mount `/var/run/docker.sock`, a Docker proxy, the host root, or a
   shared provider home into an agent.
2. Run each tenant with a distinct UID, storage root, network and provider
   identity. Deny cross-tenant traffic by default.
3. Pin runtime images by digest for production. Scan images and publish an SBOM.
4. Keep containers non-privileged, non-root where possible, read-only, without
   host ports, with all capabilities dropped and explicit CPU/RAM/PID limits.
5. Terminate public TLS before Nexus and Clawbus, restrict their listeners, and
   test negative authentication and ACL cases.
6. Rotate any credential that has appeared in a shared mount, log, session,
   document, shell history, image layer, or repository.

## Secret handling

Agent specs may contain only absolute **paths** to secret files. A spec, render,
status response, doctor response, test fixture, build log, or Vercel log must never contain
the corresponding value. Secret files must be outside the repository,
read-only to the runtime, least-privilege, and excluded from general backups.

`agentctl` maps a secret name to uppercase value and `*_FILE` variables inside
the container. It reads the mounted file only in the generated `/bin/sh`
entrypoint; the value is absent from Docker configuration and render output.

The public demo specs intentionally contain no `secrets` object. `.env.example`
contains endpoint defaults only and is not a credential template.

## Non-goals

This MVP does not provide a credential broker, tenant billing, guaranteed
cross-host failover, or certification for hostile multi-tenancy. The Docker
smoke proves container wiring and Clawbus transport, not real provider
credentials, provider health, or production isolation.
