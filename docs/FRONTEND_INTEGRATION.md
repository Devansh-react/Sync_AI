# Frontend Integration (Lovable) — Staging

This guide is for connecting the Lovable frontend to the **staging** Synq API.
Production is separate and untouched.

- **Base URL:** `https://synq-api-staging.up.railway.app`
- **Protocol:** HTTPS only (TLS terminated by Railway)
- **API prefix:** none — routes are `/admin/companies`, `/events`, `/answers`,
  `/health/live`, `/health/ready`; machine-readable schema is at `/openapi.json`
- **Environment:** `APP_ENV=staging`
- **OpenAPI version:** `0.4.0`

## Routes and authentication

| Route | Auth | Caller | Purpose |
| --- | --- | --- | --- |
| `GET /health/live` | none | probes | Process liveness (`{"status":"alive"}`) |
| `GET /health/ready` | none | probes | Database readiness (`200`/`503`) |
| `GET /openapi.json` | none | developers | OpenAPI schema |
| `POST /admin/companies` | `X-Platform-Admin-Key: <PLATFORM_ADMIN_API_KEY>` (or `Authorization: Bearer <admin key>`) | operator/server only | Provision a company and return its three API keys once |
| `POST /events` | `Authorization: Bearer <feed api_key>` | ingestion backend/server only | Upsert or withdraw a supplier document revision |
| `POST /answers` | `Authorization: Bearer <operations or finance reader api_key>` | UI via backend-for-frontend (or staging demo) | Answer the supported payment-terms question |

Notes:

- There is **no login, session, cookie, signup, or user-account flow**. Every
  protected call authenticates with a long-lived company API key in the
  `Authorization` header. CORS is configured with `allow_credentials=false`;
  cookies are never used.
- Keys look like `synq_<uuid>.<43-char-secret>` and are shown **once** when a
  company is provisioned. They cannot be retrieved again; store them in a
  password/secret manager. Default lifetime is 365 days.
- Roles are fixed to the key: `feed` keys can only call `/events`; `operations`
  and `finance` reader keys can only call `/answers`; the platform admin key
  can only call `/admin/companies`.
- Company identity comes only from the presented key. Sending `company_id`,
  `role`, or other extra fields is rejected (`422`), and query-string tampering
  is ignored.

## Security rules for the Lovable frontend

> **Never put these in Lovable, a browser bundle, or Git:** `DATABASE_URL`,
> database passwords, `CREDENTIAL_HMAC_SECRET`, `PLATFORM_ADMIN_API_KEY`, or a
> company `feed` key.

In Vite/Lovable, any `VITE_*` environment variable is compiled into the public
JavaScript bundle. Anyone can read it in browser developer tools. Because the
API has no end-user authentication layer yet:

- **Preferred:** call the Synq API from a server-side backend-for-frontend or
  serverless proxy that keeps the API key server-side and exposes only the
  specific operations the UI needs. The browser talks to your proxy, not
  directly to Synq with a long-lived key.
- **Staging demo only:** a dedicated staging company with synthetic supplier
  data may be provisioned and only its `operations`/`finance` reader key used
  in the Lovable demo. Treat that key as public: scope it to one synthetic
  company, rotate/revoke it before sharing the demo, and never reuse it outside
  staging. Admin and feed keys must still remain server-side.
- Never send real or confidential supplier data to staging.
- Keys can be revoked/rotated out-of-band by an operator using the server-side
  CLI (`python -m app.cli.credentials ...`); there is no self-service endpoint.

## CORS

The API supports an environment-driven CORS allowlist:

- `CORS_ALLOWED_ORIGINS` is a comma-separated list of exact browser origins
  (for example `https://your-app.lovable.app,https://preview.lovable.app`).
  Leave empty to disable all CORS headers.
- Staging currently sets `CORS_ALLOWED_ORIGINS=*` for frictionless Lovable
  preview/published origins. This is acceptable only because auth is an
  explicit bearer header with no cookies (`allow_credentials=false`). For
  production, replace `*` with the exact published origin(s).
- Allowed methods: `GET`, `POST`, `OPTIONS`. Allowed request headers:
  `Authorization`, `Content-Type`, `X-Platform-Admin-Key`. Exposed response
  header: `X-Request-ID`. Preflight cache: 600 seconds.
- Preflight `OPTIONS` requests are answered by middleware without
  authentication (`200`). The actual `POST` still requires a valid key.
- To restrict CORS without a code change, update the Railway service variable
  `CORS_ALLOWED_ORIGINS` (comma-separated, no trailing slash) and
  restart/redeploy the service.

Check preflight from a terminal (PowerShell):

```powershell
curl.exe -i -X OPTIONS "https://synq-api-staging.up.railway.app/answers" `
  -H "Origin: https://your-app.lovable.app" `
  -H "Access-Control-Request-Method: POST" `
  -H "Access-Control-Request-Headers: authorization,content-type"
```

A working staging configuration returns `200` with
`access-control-allow-origin` matching the `Origin` (or `*` while staging uses
`CORS_ALLOWED_ORIGINS=*`), `access-control-allow-methods`, and
`access-control-allow-headers`.

## Lovable setup

### 1. Configure the API base URL

Add a Lovable project environment variable:

```text
VITE_SYNC_API_BASE_URL=https://synq-api-staging.up.railway.app
```

No trailing slash. Do not add `/api` or `/v1`; routes are mounted at the root.

### 2. Ask the supported question (`POST /answers`)

The only supported question is `What are the payment terms?` (matched
case-insensitively after trimming). The request body must contain exactly
`supplier` and `question`.

```ts
// src/lib/synq.ts
const API_BASE_URL = (
  import.meta.env.VITE_SYNC_API_BASE_URL ?? "https://synq-api-staging.up.railway.app"
).replace(/\/+$/, "");

// Demo-only fallback. Prefer a server-side proxy so the key is never public.
// Use a reader key for a synthetic staging company; never an admin/feed key.
const READER_KEY = import.meta.env.VITE_SYNC_DEMO_READER_KEY;

export type Citation = {
  document_id: string;
  revision: number;
  supplier: string;
  evidence: string;
};

export type AnswerResponse = {
  status: "answered" | "insufficient_evidence" | "conflicting_evidence";
  net_days: number | null;
  citations: Citation[];
};

export async function askPaymentTerms(supplier: string): Promise<AnswerResponse> {
  const response = await fetch(`${API_BASE_URL}/answers`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${READER_KEY}`,
    },
    body: JSON.stringify({
      supplier,
      question: "What are the payment terms?",
    }),
  });

  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail =
      typeof body.detail === "string" ? body.detail : "Request validation failed.";
    throw new Error(detail);
  }

  return response.json() as Promise<AnswerResponse>;
}
```

Response (`200`):

```json
{
  "status": "answered",
  "net_days": 45,
  "citations": [
    {
      "document_id": "DOC-101",
      "revision": 2,
      "supplier": "Kite Bearings",
      "evidence": "Payment terms: net 45 days."
    }
  ]
}
```

- `status: "answered"` — render `net_days` and citations.
- `status: "insufficient_evidence"` — `net_days` is `null` and `citations` is
  `[]`; show an empty state.
- `status: "conflicting_evidence"` — `net_days` is `null` and `citations`
  contains the conflicting evidence; show the conflicting values and sources.
- Only `operations`/`finance` reader keys work. `operations` sees
  operations-visible revisions; `finance` sees operations- and finance-visible
  revisions. The latest revision pointer decides what is active; withdrawn
  documents return no evidence.
- Answers are extracted only from full lines matching
  `Payment terms: net N days.` (exact wording/capitalization and trailing
  period; surrounding line whitespace ignored).

### 3. Provision a staging company (operator/server only)

Do this from a trusted terminal or server, never from browser code. The
response contains the only copies of the three keys — capture them securely.

```http
POST /admin/companies HTTP/1.1
Host: synq-api-staging.up.railway.app
X-Platform-Admin-Key: <PLATFORM_ADMIN_API_KEY>
Content-Type: application/json

{
  "name": "Lovable Demo Co",
  "slug": "lovable-demo-co"
}
```

Use a unique slug per company; duplicate slugs return `409`. Response (`201`)
contains `company_id`, `company_name`, `company_slug`, and `identities[]`
(`feed`, `operations` reader, `finance` reader), each with `api_key` returned
only once.

### 4. Ingest synthetic documents (`POST /events`, server/backend only)

Use a `feed` key from a trusted server or script, not from the browser:

```http
POST /events HTTP/1.1
Host: synq-api-staging.up.railway.app
Authorization: Bearer <feed api_key>
Content-Type: application/json

{
  "event_id": "evt-demo-0001",
  "document_id": "DOC-DEMO-101",
  "revision": 1,
  "operation": "upsert",
  "supplier": "Kite Bearings",
  "visibility": "operations",
  "excerpt": "Payment terms: net 30 days."
}
```

Response (`200`): `{"event_id":"...","document_id":"...","revision":1,"status":"applied"}`.
Other `200` statuses are `retry`, `stale`, and `duplicate_revision`. Withdraw
with `{"event_id":"...","document_id":"...","revision":2,"operation":"withdraw"}`
(omit `supplier`, `visibility`, `excerpt`). Conflicts return `409`.

### 5. Error handling

Errors are JSON with a `detail` field (string, or a list of field errors for
`422`; input values are not echoed). Every response includes `X-Request-ID` for
support correlation.

| Status | Meaning | UI action |
| --- | --- | --- |
| `401` | Missing/invalid/expired/revoked key | Show sign-in/config error; do not retry blindly |
| `403` | Key role cannot call this route | Fix which key the caller uses |
| `404` | Wrong path (for example `/api/answers`) | Use the root routes listed above |
| `409` | Event/revision conflict or duplicate company slug | Choose a new ID/slug |
| `422` | Schema or question validation error | Show validation feedback |
| `429` | Not currently implemented | — |
| `500` | Generic processing failure | Show generic retry message |
| `502`/`503` | App starting/restarting or database unavailable | Back off and retry; check `/health/ready` |
| CORS/preflight failure | Origin not allowed or wrong URL | Verify `VITE_SYNC_API_BASE_URL` and `CORS_ALLOWED_ORIGINS` |

## Staging operations, rollback, and troubleshooting

- **Source:** branch `deployment/staging` in `Devansh-react/Sync_AI`; Railway
  service `synq-api` in project `synq-backend`, environment `staging`, region
  Singapore. The service is connected to this branch and builds the repository
  `Dockerfile`. After pushing, verify the new deployment's commit matches the
  branch head; if no deployment appears, trigger or reconnect the Railway
  deployment for `deployment/staging`. Never deploy another branch to staging.
- **Container:** non-root user `synq` (uid `10001`), Uvicorn
  `app.main:app` on `$PORT` (Railway assigns `8080`), healthcheck
  `/health/ready` (30s timeout), single replica.
- **Database:** Neon staging branch `stage6-migration-test` (`neondb`,
  PostgreSQL 18.7) through the pooled TLS endpoint. Runtime uses the
  least-privilege role `synq_staging_app` (SELECT/INSERT/UPDATE only on the
  business tables, no DELETE/DDL/`alembic_version` access). The schema is
  already migrated; the app never runs migrations at startup.
- **Secrets:** `DATABASE_URL`, `CREDENTIAL_HMAC_SECRET`, and
  `PLATFORM_ADMIN_API_KEY` are injected only as Railway service variables.
  Never commit them, put them in build args, or paste them into Lovable.
- **Rollback:** redeploy the previous successful deployment from the Railway
  dashboard/CLI, or revert the offending commit on `deployment/staging` and
  push. Schema changes are forward-only; do not auto-downgrade a database.
  Production is not connected to this pipeline.
- **Troubleshooting commands (operator, secrets never printed):**
  - `curl.exe -s https://synq-api-staging.up.railway.app/health/live`
  - `curl.exe -s https://synq-api-staging.up.railway.app/health/ready`
  - `curl.exe -s https://synq-api-staging.up.railway.app/openapi.json`
  - `railway logs --project <id> --environment staging --service synq-api --deployment`
- **Common causes:** `502` during a deploy/restart means the container is
  starting — retry after `/health/ready` returns `200`. `401` usually means a
  reader key was used on `/events` (or vice versa), the key expired/was
  revoked, or the `Authorization: Bearer ` prefix is missing. `503` on
  protected routes or readiness means the database connection is unavailable.

## Known gaps to address before production

- No end-user login/session or authorization model; API keys are long-lived
  shared credentials. Add a backend-for-frontend/auth service before exposing
  real customer flows in a browser.
- Staging uses wildcard CORS (`*`) for demo convenience; production should use
  an exact origin allowlist.
- No rate limiting, WAF, metrics endpoint, alerting, or automated backups/PITR
  configured as part of this staging deployment.
- Only the fixed payment-terms question and document ingestion are exposed;
  there are no browsing/search/LLM routes.
