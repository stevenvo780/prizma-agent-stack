# Quickstart

## 1. Install on the VPS

Use Python 3.12, Git, Docker and tmux on the durable VPS. Log in with the dedicated
Unix account that will own the agent specs, runtime directories and Docker
operations, then install the project:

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

Docker is required for `spawn`, `status`, `doctor`, and `stop`. The read-only
`validate` and `render` commands and the in-process E2E smoke do not require a
live Clawbus or Ultimate Terminal deployment.

Run `agentctl` on this VPS rather than pointing a workstation CLI at a remote
Docker socket. Docker bind paths are resolved by the daemon, so spec, workspace
and secret-file paths must be VPS-local. Install the same Python package on the
operator workstation to obtain `prizma-terminal`; its remote operations cross
the boundary through SSH. Ensure the VPS console script is on the dedicated
account's non-interactive SSH `PATH`, not only in an activated interactive
virtual environment.

## 2. Validate and render

Global flags must appear before the subcommand.

```bash
export PRIZMA_DEMO_BASE="$PWD/.runtime"

agentctl --base-dir "$PRIZMA_DEMO_BASE" validate specs/demo/alpha.yaml
agentctl --base-dir "$PRIZMA_DEMO_BASE" render specs/demo/alpha.yaml --format yaml
agentctl --base-dir "$PRIZMA_DEMO_BASE" render specs/demo/alpha.yaml --format json
```

To inspect the exact Docker operation without changing state:

```bash
agentctl --base-dir "$PRIZMA_DEMO_BASE" --dry-run spawn specs/demo/alpha.yaml
```

To reuse a spec with an immutable provider image without editing the file:

```bash
agentctl --base-dir "$PRIZMA_DEMO_BASE" --dry-run spawn \
  specs/demo/beta.yaml --image ghcr.io/your-org/your-agent@sha256:YOUR_DIGEST
```

## 3. Communicating fleet lifecycle

The supported golden path builds the pinned runtime image, creates the labeled
bridge network, starts the persistent Clawbus broker, applies all three demo
specs and proves a real message round trip. No provider credential or host port
is required.

```bash
ops/prizma-stack apply
prizma-fleet --base-dir "$PRIZMA_DEMO_BASE" list
prizma-fleet --base-dir "$PRIZMA_DEMO_BASE" doctor
ops/prizma-stack probe
```

`prizma-fleet apply` validates every YAML before touching Docker, orders agents
deterministically, uses a non-blocking host lock and writes the intended desired
state atomically under `.runtime/.fleet/desired.json` before the first runtime
mutation. If agent N fails, the JSON error reports N and every earlier applied
agent, while `doctor` can audit the full intended set. It never prunes omitted
agents. `ops/prizma-stack` uses `--replace` for explicit drift reconciliation,
detects a rebuilt image even under the same tag, and refuses same-named
infrastructure without the expected instance ownership labels.

```bash
prizma-fleet --base-dir "$PRIZMA_DEMO_BASE" logs demo/alpha --tail 100
prizma-fleet --base-dir "$PRIZMA_DEMO_BASE" restart demo/alpha
prizma-fleet --base-dir "$PRIZMA_DEMO_BASE" stop specs/demo
ops/prizma-stack down
```

## 4. Local and Docker smoke on the VPS

The packaged transport smoke starts an ephemeral in-process Clawbus broker and
exercises the `alpha`, `beta`, and `gamma` participant path. It does not use
Docker, provider credentials, or external services:

```bash
prizma-agent-smoke
```

`prizma-demo-agent` itself fails closed: it requires `CLAWBUS_AUTH` or a
readable, non-empty `CLAWBUS_AUTH_FILE`. For an isolated local-only broker, the
legacy alias-as-token behavior can be enabled explicitly with
`PRIZMA_ALLOW_INSECURE_ALIAS_AUTH=1`; never set that flag for a shared or
network-accessible broker.

For the full Linux Docker path, build the demo runtime and run the container
smoke. It starts an in-process broker on the host, creates an ephemeral auth
file, deploys three containers through `agentctl --network host`, verifies the
file-to-environment credential bridge and
`controller → alpha → beta → alpha`, and removes the exact smoke containers:

```bash
docker build -f docker/demo-agent.Dockerfile -t prizma-agent-stack-demo:local .
prizma-agent-docker-smoke --image prizma-agent-stack-demo:local
```

Run the provider-neutral gate; add `--docker` on an isolated Docker runner to
exercise both the credential-bridge container route and the complete
`apply → doctor → down` golden path:

```bash
scripts/verify.sh
scripts/verify.sh --docker
```

From the operator workstation, verify the SSH terminal path after at least one
runtime has been spawned:

```bash
prizma-terminal --host user@vps list
prizma-terminal --host user@vps shell tenant/agent
prizma-terminal --host user@vps new tenant/agent work
prizma-terminal --host user@vps sessions tenant/agent
prizma-terminal --host user@vps attach tenant/agent work
prizma-terminal --host user@vps kill tenant/agent work
prizma-terminal --host user@vps fleet list
prizma-terminal --host user@vps fleet doctor
prizma-terminal --host user@vps fleet stop
```

Replace both placeholders with the dedicated SSH destination and the runtime
identity returned by `list`. Exit the shell normally, then confirm on the VPS
that `agentctl status` and `agentctl doctor` still report the expected runtime.
The full checklist and SSH setup are in
[remote terminal operations](remote-terminal.md).

Optionally deploy the Vercel mirror/demo without connecting a Git provider:

```bash
npx vercel@latest --cwd vercel link --yes
npx vercel@latest --cwd vercel deploy --prod
```

This deployment is not a control-plane prerequisite and receives no SSH,
Docker, Clawbus or Nexus authority.

## 5. Real integrations on the VPS

To connect a real agent, start from a demo spec and change metadata
deliberately:

1. Pin an immutable runtime image.
2. Set the authenticated Clawbus URL, alias and room.
3. Enable `ultimateTerminal` only after the Worker identity and Nexus access
   are provisioned.
4. Add only absolute secret file paths under `secrets`; never put values in the
   YAML or `.env.example`. A key such as `clawbus-auth` is exposed inside the
   container as `CLAWBUS_AUTH_FILE` and loaded into `CLAWBUS_AUTH` by the
   generated shell entrypoint. Images using secrets therefore need `/bin/sh`
   and must declare the complete executable in `runtime.command`; image
   `ENTRYPOINT` metadata is intentionally replaced by the credential wrapper.
5. If the runtime writes a heartbeat file, configure `doctor.heartbeat` and a
   maximum acceptable age.

See [SECURITY.md](../SECURITY.md) before using real credentials.
