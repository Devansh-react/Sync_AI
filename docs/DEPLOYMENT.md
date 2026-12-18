# Deployment and Container Operations (Stages 5–6C)

This document covers the containerized deployment assets in `synq-fde` after
Stage 6C. It records what was implemented and verified locally and on staging,
the correct split between application startup, migrations, database
healthcheck, and HTTP probes, and the expected behavior during a PostgreSQL
outage.

**Scope:** Stage 6A verification was local only. Stage 6C now runs a **staging**
deployment on Railway (`https://synq-api-staging.up.railway.app`, Singapore)
backed by a non-primary Neon staging branch. **Production was not modified,
migrated, or deployed.** Frontend/Lovable integration details are in
[`docs/FRONTEND_INTEGRATION.md`](FRONTEND_INTEGRATION.md).

## Container image and application startup

`Dockerfile` builds a lightweight Python 3.11.9-slim image that:

- installs pinned dependencies from `requirements.txt`;
- copies only `alembic.ini`, `app/`, `migrations/`, and `scripts/`;
- excludes `.env`, tests, and local artifacts via `.dockerignore`;
- runs as non-root user `synq` (uid `10001`);
- exposes port `8000` (override with the `PORT` environment variable);
- starts Uvicorn by default with:

```text
python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
```

Build the image:

```powershell
docker build -t synq-fde-app:local .
```

The default `CMD` is **application startup**, not a one-shot database check.
The image does not contain secrets or a `.env` file; inject configuration at
container runtime. To use another container port, set `PORT`, for example:

```powershell
docker run --rm -e PORT=9000 -p 127.0.0.1:9000:9000 ... synq-fde-app:local
```

The container must be given database connectivity on its Docker network. A
`localhost` database URL inside a container refers to the container itself, not
the host. Use the PostgreSQL service/container DNS name on a shared Docker
network, or a reachable external/managed host if one is explicitly authorized.

## Required environment variables

| Variable | Required | Notes |
| --- | --- | --- |
| `DATABASE_URL` | one of URL/fallback | Must use `postgresql+psycopg://` and include a database name. Takes precedence over `POSTGRES_*`. |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | fallback | Used to derive the SQLAlchemy URL when `DATABASE_URL` is absent. |
| `CREDENTIAL_HMAC_SECRET` | yes for auth/issuance | At least 32 characters. Changing it makes existing stored credential HMAC hashes unverifiable. |
| `PLATFORM_ADMIN_API_KEY` | yes for admin API | At least 32 characters; separate from company API keys. Missing/short fails closed with `503` on `POST /admin/companies`. |
| `APP_ENV` | recommended | Use `staging`/`production` for non-development deployments; seed scripts refuse those environments. |
| `CREDENTIAL_DEFAULT_TTL_DAYS` | no | Default `365` (1–3650). |
| `CREDENTIAL_ALLOW_NON_EXPIRING` | no | Default `false`; keep false unless explicitly required. |
| `CREDENTIAL_LAST_USED_UPDATE_INTERVAL_SECONDS` | no | Default `300`; `0` updates on every authenticated request. |
| `CREDENTIAL_ROTATION_GRACE_MINUTES` | no | Default `15` (1–1440). |
| `CORS_ALLOWED_ORIGINS` | no | Comma-separated browser origins for CORS; empty disables CORS, `*` allows any origin (no cookies/credentials are used). |
| `PORT` | no | Container listen port; default `8000`. |

Prepare runtime environment files outside the repository, restrict their
permissions, and never bake secrets into the image or commit them. The image
runs as uid `10001`, so mounted files must be readable by that user.

### PostgreSQL connectivity requirements

- PostgreSQL 16.x (verified locally with 16.4) reachable from the application
  container over TCP port 5432 (or the configured port).
- Network routing/firewall rules must allow app-container egress to PostgreSQL
  and deny public/unnecessary access to the database itself.
- Database credentials must be supplied at runtime; no connection string is
  stored in the image.
- The application uses SQLAlchemy 2 + psycopg 3 with `pool_pre_ping=True` and
  bound-parameter hiding. After a database restart, pooled connections are
  revalidated and requests recover without restarting the app process.
- The schema must be migrated before serving traffic (see below).

## Operation commands (keep these distinct)

| Operation | Purpose | Command |
| --- | --- | --- |
| Application startup | Run the API server as a long-lived process | `docker run ... synq-fde-app:local` (default `CMD` runs Uvicorn on `0.0.0.0:${PORT:-8000}`) |
| Database migration | Create/upgrade the schema once before starting/rolling the app | `docker run --rm --env-file <container-env> --entrypoint alembic synq-fde-app:local upgrade head` |
| Migration status | Verify current revision / drift | `... --entrypoint alembic ... current` and `... --entrypoint alembic ... check` |
| CLI database healthcheck | One-off connectivity + six-table/Alembic-revision check | `docker run --rm --env-file <container-env> --entrypoint python synq-fde-app:local -m scripts.db_healthcheck --wait 30 --require-schema` |
| HTTP liveness | Process-level container probe | `GET /health/live` |
| HTTP readiness | Database-backed readiness probe | `GET /health/ready` |

The sole Alembic head remains `0001_initial_schema`; Stage 6A adds no schema or
migration. `scripts.db_healthcheck` remains a separate command and is **not**
used as container startup. It exits non-zero when connectivity/schema checks
fail and prints sanitized output without DB URLs or credentials.

For a local run on the host (development only):

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## HTTP health endpoints

### `GET /health/live`

- No authentication, no PostgreSQL query, no external dependency.
- Returns HTTP `200`:

```json
{"status": "alive"}
```

It must remain `200` while PostgreSQL is unavailable, proving only that the
application process is alive.

### `GET /health/ready`

- No authentication; runs a read-only `SELECT 1` through the existing
  SQLAlchemy session/engine infrastructure.
- Returns HTTP `200` when PostgreSQL is reachable:

```json
{"status": "ready", "database": "available"}
```

- Returns HTTP `503` when PostgreSQL is unreachable/unavailable:

```json
{"status": "not_ready", "database": "unavailable"}
```

- Never exposes database hostnames, credentials, connection strings, SQL, or
  exception details in the response. Failure logging is sanitized as described
  below.
- Public `/openapi.json` is static and stays `200` during an outage; it is not a
  readiness signal.

Verify locally after starting the service:

```powershell
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
```

## Local container execution

1. Build the image:

   ```powershell
   docker build -t synq-fde-app:local .
   ```

2. Start PostgreSQL (existing Compose service) and wait for it to be healthy:

   ```powershell
   docker compose up -d postgres
   docker compose ps
   ```

3. Apply migrations (run on the host with `.env`, or in a one-off container
   attached to the PostgreSQL network using a container runtime env file):

   ```powershell
   .\.venv\Scripts\alembic.exe upgrade head
   .\.venv\Scripts\alembic.exe current
   .\.venv\Scripts\alembic.exe check
   ```

4. Run the image as a long-lived service. The env file must set `DATABASE_URL`
   to the PostgreSQL service/container hostname reachable from the app
   container (not `localhost`), plus the HMAC/admin secrets:

   ```powershell
   docker run -d --name synq-fde-app --env-file <container-env-file> `
     -p 127.0.0.1:8000:8000 synq-fde-app:local
   ```

   Publish only to loopback locally; use TLS termination in front of the app
   for any shared environment. Do not expose PostgreSQL publicly.

5. Verify HTTP health from the host:

   ```powershell
   curl.exe -i http://127.0.0.1:8000/health/live
   curl.exe -i http://127.0.0.1:8000/health/ready
   ```

6. Run the independent CLI database healthcheck (same image/env, separate
   command):

   ```powershell
   docker run --rm --env-file <container-env-file> --entrypoint python `
     synq-fde-app:local -m scripts.db_healthcheck --wait 30 --require-schema
   ```

7. Stop/remove the local container and disposable image when done:

   ```powershell
   docker rm -f synq-fde-app
   docker image rm synq-fde-app:local
   ```

The development PostgreSQL container/volume is separate and was not modified by
Stage 6A verification.

## Database outage behavior and recovery

Expected database **availability** failures (connection refused/timeout,
connection loss/invalidation, server shutdown/crash, pool timeout, too many
connections) are handled distinctly from application/authentication failures:

- Protected API routes (`POST /admin/companies`, `POST /events`, `POST /answers`)
  return HTTP `503` with a generic JSON detail:

  ```json
  {"detail": "Service temporarily unavailable."}
  ```

  This applies whether the failure occurs in authentication/session setup or in
  route-level database work.
- `GET /health/ready` returns HTTP `503` with the fixed readiness body above.
- `GET /health/live` remains HTTP `200`.
- Authentication and credential failures keep their normal HTTP `401`/`403`
  behavior when evaluated; failures that occur because the database cannot be
  reached are `503`, not misreported as bad credentials.
- Ordinary SQL/programming/constraint errors are **not** converted to `503`.
  Routes map unexpected route-level failures to their existing sanitized `500`
  responses; the global handler returns a generic `{"detail": "Internal server
  error."}` with a controlled log record. Unexpected non-database programming
  errors remain distinguishable `500` failures.
- Database restoration requires no app restart: `pool_pre_ping=True` discards
  stale connections and subsequent requests succeed.

### Sanitized logging and correlation

- API handlers never log request `Authorization`, `X-Platform-Admin-Key`
  headers, request payloads, API keys, HMAC secrets, database passwords,
  connection URLs, or raw database exception text.
- Controlled database failures log a structured key/value record with error
  category, exception class name, HTTP method, request path, and generated
  request ID, without a raw traceback:

  ```text
  database_failure category=database_unavailable exception=OperationalError method=POST path=/answers request_id=<id>
  ```

- Each HTTP response carries an `X-Request-ID` correlation header generated by
  the app middleware. Incoming request headers are never trusted or logged.
- `GET /health/ready` failures log `category=readiness_database_unavailable`
  with the same method/path/request-ID context.
- Unexpected database errors use category `database_error` and the existing
  safe route messages; unexpected route processing errors use
  `answer_processing_error`/`event_consistency_error`. Raw SQL, bound
  parameters, supplier/excerpt content, and connection details are omitted.
- Uncaught non-database programming exceptions still propagate to the framework
  as ordinary `500` responses (no stack trace in the HTTP body) and are not
  silently swallowed; production server logs should be access-controlled and
  monitored.

## Staging deployment (Stage 6C)

Staging is a separate, internet-facing environment. Production is untouched.

| Item | Value |
| --- | --- |
| Public base URL | `https://synq-api-staging.up.railway.app` (HTTPS, Railway TLS termination) |
| Platform | Railway project `synq-backend`, environment `staging`, service `synq-api` |
| Region / replicas | Singapore (`asia-southeast1-eqsg3a`), 1 replica |
| Source | GitHub `Devansh-react/Sync_AI`, branch `deployment/staging` |
| Build / start | Repository `Dockerfile` (builder `DOCKERFILE`, `Dockerfile`); non-root Uvicorn on `$PORT` (Railway assigns `8080`) |
| Healthcheck | `GET /health/ready` (30s timeout) |
| Database | Neon project `synq-fde`, staging branch `stage6-migration-test` (non-primary), database `neondb`, PostgreSQL 18.7, pooled TLS endpoint (`sslmode=require&channel_binding=require`) |
| Runtime DB role | `synq_staging_app` — least-privilege login role: SELECT/INSERT/UPDATE only on the exact business tables, no DELETE/DDL/ownership, no access to `alembic_version` |
| Secrets | `CREDENTIAL_HMAC_SECRET`, `PLATFORM_ADMIN_API_KEY`, and `DATABASE_URL` are set only as Railway service variables; not stored in Git or build args |
| CORS | `CORS_ALLOWED_ORIGINS=*` on staging for Lovable demo/preview origins (bearer-header auth only, no cookies) |

Operational rules:

- Migrations are never run at application startup. Apply them as a separate
  operator step against the staging branch only, using an owner/DDL connection
  and never the runtime role. The staging schema is already at head
  (`0001_initial_schema`); automated migration on deploy is intentionally not
  configured.
- The service is connected to `deployment/staging` and builds from
  `Dockerfile`. After each push verify a Railway deployment was created for the
  new commit; if none appears, reconnect or trigger the deployment for that
  branch. Roll back by redeploying the previous successful deployment or
  reverting a commit on that branch; never auto-downgrade the database.
- Application logs contain only startup/shutdown and access lines; secrets,
  API keys, connection strings, and request payloads are not logged.
- Synthetic staging verification uses unique identifiers and is removed
  afterwards by the operator using the owner connection in dependency order
  (the app role has no DELETE privilege).

See [`docs/FRONTEND_INTEGRATION.md`](FRONTEND_INTEGRATION.md) for Lovable
base-URL/auth/CORS setup, API contracts, and troubleshooting.

## Verified local behavior (Stages 5–6A)

Stage 5 established local containerized staging-like verification: fresh image
build/contents, non-root user, migration upgrade/downgrade/upgrade and
`alembic check`, disposable PostgreSQL 16.4, real-HTTP smoke, app/DB persistence,
fail-closed configuration, read-only integrity checks, and modest load.

Stage 6A re-verified the current image after changing startup/health/error
handling:

- Default `docker run` starts Uvicorn `app.main:app` on `0.0.0.0` at the
  configured `PORT`, remains running as uid `10001` (`synq`), and serves HTTP.
- `GET /health/live` returns `200 {"status":"alive"}` even when PostgreSQL is
  unavailable; `GET /health/ready` returns `503 {"status":"not_ready",
  "database":"unavailable"}` without internal details.
- With PostgreSQL unavailable, protected routes return generic `503`, missing
  credentials still return `401`, and no credentials/URLs/passwords/stack
  traces appear in responses or Uvicorn logs.
- `python -m scripts.db_healthcheck` still runs independently via
  `--entrypoint python`, exits non-zero on unreachable PostgreSQL, and prints
  sanitized output.

## Security and remaining limitations

Verified locally:

- Non-root image user `synq` (uid `10001`); no `.env` or tests in image;
  runtime environment is injected and never present in image defaults.
- Controlled error responses contain no SQL, hostnames, connection URLs,
  credentials, or stack traces.
- Controlled database failure logs contain no raw exception messages or
  secrets; request IDs support correlation.

Remaining limitations (not part of Stage 6A):

- No production deployment, production database changes, CI publish/deploy
  job, DNS/custom-domain, secret-manager integration, or automated
  backup/PITR workflow was implemented. Stage 6C covers staging only.
- No metrics endpoint, distributed tracing, rate limiting, WAF, login lockout,
  or alerting.
- `PLATFORM_ADMIN_API_KEY` remains a single environment secret with no built-in
  rotation workflow; changing it requires an environment update/restart.
- The image runs one Uvicorn process by default; multi-worker/HA and
  connection-pool sizing were not tuned. Local Stage 5 measurements were
  modest smoke/load observations, not capacity SLAs.
- Public unauthenticated health endpoints should still be exposed only on the
  intended probe network/port and protected by infrastructure policy as needed.
- Unhandled non-database programming errors still produce framework-level
  server error logs; production log aggregation/access controls are the
  operator's responsibility.
- No end-user authentication/session layer exists; browser clients must not be
  given admin/feed keys. Staging CORS uses `*` for demo convenience and should
  be restricted to exact origins for production.
