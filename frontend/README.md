# MemoryMesh frontend

Editorial archive UI built with Next.js, TypeScript, and Tailwind CSS. It uses
the existing FastAPI backend without changing backend contracts.

## Local development

Use Node.js 20.9 or later. Start the existing backend at `http://localhost:8001`
and create `frontend/.env.local` from the example. This file contains only the
API base URL, never credentials or API keys.

```sh
cp .env.example .env.local
npm install
npm run dev
```

Open `http://localhost:3000`. The app expects an active user account with tenant
membership and signs in through the API. The login token is kept in
`sessionStorage` for the current tab because the current backend contract returns
a short-lived Bearer token and has no HTTP-only cookie or refresh-token flow.
This limits persistence but does not protect against same-origin script access;
deploy behind a reviewed Content Security Policy and protect against XSS.

## Checks

```sh
npm run lint
npm run typecheck
npm test
npm run build
npm audit
```

## Deployment

Build and run with `npm run build` and `npm run start`. Set
`MEMORYMESH_API_BASE_URL` to an API origin reachable by the Next.js server. The
same-origin `/backend-api/*` server proxy forwards API traffic, so the backend
does not need CORS changes. This API origin is server-only; never put secrets in
`NEXT_PUBLIC_*` variables. Apply TLS and request protections at the deployment
ingress.

See [INTEGRATION.md](./INTEGRATION.md) for the route map, access requirements,
response shapes, and known backend capability boundaries.
