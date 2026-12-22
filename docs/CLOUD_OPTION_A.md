# Public dashboard

The [Vercel dashboard](https://ops-guard-ai-fx4l.vercel.app) uses
`NEXT_PUBLIC_HOSTED_API=true` with `NEXT_PUBLIC_API_URL=https://opsguard-ai-api.onrender.com`.
[Render health](https://opsguard-ai-api.onrender.com/api/health) reports
`hosted-readonly` and stateless storage. Render starts `app.hosted:app`
through [render-start.sh](../backend/render-start.sh).

For offline examples run this in frontend after npm ci.

```sh
NEXT_PUBLIC_DEMO_MODE=true NEXT_PUBLIC_HOSTED_API=false npm run dev
```

Set only one mode at build time. The bundled demo makes no API calls.
Both public modes omit login, administration, outages and OpsGuard health
from navigation. Direct visits to /login, /admin, /outages and /ops-health
offer a link back to overview. Check both modes with
`npm test -- src/components/public-demo-pages.test.tsx`.
Use [the full stack](DEPLOYMENT.md) for accounts and live data.
