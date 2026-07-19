# Vercel control surface

This subproject is deployed directly from the local workspace. It has no Git
provider integration and no authority to execute Docker or read credential
files.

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
