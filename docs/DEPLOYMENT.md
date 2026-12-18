# Deployment

## Container and database connections

The Docker image is built from Python `3.11.9-slim`, installs the pins in `requirements.txt`, runs as uid 10001 (`synq`), and starts:

```text
python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
```

Build it with `docker build -t synq-fde-app:local .`. Docker Compose provides only local PostgreSQL `16.4-alpine` and a named volume; it does not start the API or apply migrations.

`DATABASE_URL` is authoritative for both application and Alembic. It must use `postgresql+psycopg://` and include a database name. If absent, the same URL is assembled from `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`. Alembic uses a `NullPool`; the application SQLAlchemy engine uses its normal pool with `pool_pre_ping=True`.

Use a direct, owner-capable connection for Alembic migrations and a least-privilege runtime connection for the application when the managed provider offers those separately. This application uses explicit transaction boundaries and row locks, not provider-specific session state, so a transaction-pooling endpoint is compatible in principle. The exact current Neon endpoint type and role grants were not independently available to this audit and are not claimed here.

## Required runtime configuration

Keep values in the deployment platform's secret-variable store, not in Git, Docker build arguments, shell history, or screenshots.

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` or `POSTGRES_*` | PostgreSQL connection |
| `CREDENTIAL_HMAC_SECRET` | 32+ character HMAC key for API credential hashes |
| `PLATFORM_ADMIN_API_KEY` | separate 32+ character admin key |
| `APP_ENV` | environment label; use `staging` outside local development |
| `PORT` | Uvicorn port; defaults to 8000 |
| `CORS_ALLOWED_ORIGINS` | optional comma-separated browser origin allowlist |

Changing `CREDENTIAL_HMAC_SECRET` invalidates verification of existing stored credential hashes. `scripts.seed_data` refuses staging/production environments.

## Operator sequence

```powershell
# Local only: after creating .env and starting Compose PostgreSQL
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\alembic.exe current
.\.venv\Scripts\alembic.exe check
.\.venv\Scripts\python.exe -m scripts.db_healthcheck --wait 30 --require-schema
```

Migrations are a separate operator action; the image start command never runs them. The local health endpoints are:

```powershell
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
```

`/health/live` is process-only and returns `{"status":"alive"}`. `/health/ready` runs `SELECT 1` and returns either `{"status":"ready","database":"available"}` or HTTP 503 with `{"status":"not_ready","database":"unavailable"}`.

## Railway and Neon staging

The current branch's earlier documentation names `https://synq-api-staging.up.railway.app` and a Neon staging branch. During this audit, the Railway metadata integration could not be read and public health URLs were inaccessible to the available browser tool. Consequently, no current Railway deployment status, region, service ID, Neon branch, PostgreSQL version, role privileges, migration revision, or smoke result is asserted.

Before presenting a staging deployment, obtain and retain redacted evidence for: the deployed commit and service health-check path, `/health/live` and `/health/ready` responses, `scripts.db_healthcheck --require-schema` through the intended Neon runtime connection, and `alembic current` through the owner connection. Never place either connection string or credentials in the report.

## Migration rehearsal and rollback

The only revision is `0001_initial_schema`. Rehearse an upgrade, downgrade to `base`, re-upgrade, and `alembic check` only on a disposable local database or a disposable Neon branch—not the staging data branch. The audit did not find a saved rehearsal report, so this remains a required execution step rather than a verified result.

Roll back an application by redeploying a prior image/commit. Do not include `alembic downgrade` in an application rollback: ingestion history must survive the application rollback. Verify the old image is compatible with the already migrated schema before using it.
