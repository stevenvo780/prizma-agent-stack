# Optional Vercel mirror/demo

This subproject is deployed directly from the local workspace. It has no Git
provider integration and no authority to execute Docker or read credential
files. It is not part of the operational control plane; remote terminal and
fleet operations go through SSH to the durable VPS.

## Browser deployment (no Git and no CLI)

Open [Vercel Drop](https://vercel.com/drop), upload the `vercel/` folder or the
generated `dist/prizma-agent-stack-vercel-drop.zip`, choose the Vercel team and
project name, and select **Deploy**.

Use this route when the CLI receives an HTML challenge from `api.vercel.com`.
The challenge is an upstream network/IP block, not a project build failure.

To rebuild the upload archive from the repository root:

```bash
mkdir -p dist
(cd vercel && zip -FSr ../dist/prizma-agent-stack-vercel-drop.zip \
  api lib public package.json vercel.json README.md)
```

## CLI deployment

```bash
npm test
npm run check
npx vercel@latest link --yes
npx vercel@latest deploy --prod
```

The deployment exposes:

- `/` — public architecture/status dashboard;
- `/api/health` — deployment and runtime boundary;
- `/api/specs` — three secret-free demo specs;
- `/api/validate` — pure JSON contract validation.

Docker, Clawbus, Ultimate Terminal Nexus and provider runtimes remain on a
durable external host. Vercel is intentionally a stateless HTTP control surface.
