# Quickstart

## 1. Install

Use Python 3.12 and install the project plus its development tools.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
```

Docker is required for `spawn`, `status`, `doctor`, and `stop`. The read-only
`validate` and `render` commands and the in-process E2E smoke do not require a
live Clawbus or Ultimate Terminal deployment.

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

## 3. Live lifecycle

The demo image is intentionally small and the command only sleeps. No secret,
host port, provider account, Clawbus connection, or terminal connection is
required.

```bash
agentctl --base-dir "$PRIZMA_DEMO_BASE" spawn specs/demo/alpha.yaml
agentctl --base-dir "$PRIZMA_DEMO_BASE" status specs/demo/alpha.yaml --format yaml
agentctl --base-dir "$PRIZMA_DEMO_BASE" doctor specs/demo/alpha.yaml --format yaml
agentctl --base-dir "$PRIZMA_DEMO_BASE" stop specs/demo/alpha.yaml
```

The runtime name is deterministic from `tenant` and `agent`; do not manage the
same spec concurrently from two operators. If a managed container exists with
a different image, command, environment, route, mount or secret path,
`agentctl spawn` reports drift and requires an explicit `--replace`. With that
flag it verifies the desired image is locally available (pulling it if needed),
removes that exact container and recreates it while preserving the bind-mounted
runtime directories. A same-named container without the Prizma ownership label
is never touched.

```bash
agentctl --base-dir "$PRIZMA_DEMO_BASE" spawn specs/demo/alpha.yaml --replace
```

## 4. E2E smoke

The packaged transport smoke starts an ephemeral in-process Clawbus broker and
exercises the `alpha`, `beta`, and `gamma` participant path. It does not use
Docker, provider credentials, or external services:

```bash
prizma-agent-smoke
```

For the full Linux Docker path, build the demo runtime and run the container
smoke. It starts an in-process broker on the host, creates an ephemeral auth
file, deploys three containers through `agentctl --network host`, verifies the
file-to-environment credential bridge and
`controller → alpha → beta → alpha`, and removes the exact smoke containers:

```bash
docker build -f docker/demo-agent.Dockerfile -t prizma-agent-stack-demo:local .
prizma-agent-docker-smoke --image prizma-agent-stack-demo:local
```

Run the complete local checks:

```bash
python -m compileall -q src
pytest
for spec in specs/demo/*.yaml; do
  agentctl --base-dir "$PWD/.runtime-ci" validate "$spec"
done
prizma-agent-smoke
npm --prefix vercel test
npm --prefix vercel run check
```

Deploy the public control surface without connecting a Git provider:

```bash
npx vercel@latest --cwd vercel link --yes
npx vercel@latest --cwd vercel deploy --prod
```

## 5. Real integrations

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
