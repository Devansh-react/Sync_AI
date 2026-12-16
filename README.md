# Synq AI — Stage 1 Database Foundation

Stage 1 delivers the PostgreSQL data foundation for the Synq AI backend in
`synq-fde`: six tenant-aware tables, one reversible Alembic migration, Docker
Compose for PostgreSQL, an idempotent demo bootstrap script, a read-only
health check, and a real-PostgreSQL test suite covering unit, integration,
and concurrency behaviour.

> **Scope:** Stage 1 only. There are no HTTP endpoints (`/events`, `/answers`),
> authentication middleware, LLM/RAG logic, or Redis integration yet. See
> [Out of scope / incomplete acceptance criteria](#out-of-scope--incomplete-acceptance-criteria).

## Stack and pinned dependencies

| Component | Version / choice |
| --- | --- |
| Python | 3.11+ (verified with 3.11.9) |
| PostgreSQL | 16.4 (`postgres:16.4-alpine` in Compose) |
| SQLAlchemy | 2.0.59 |
| psycopg | 3.3.10 (`psycopg[binary]`, psycopg 3 driver) |
| Alembic | 1.20.1 |
| pydantic-settings | 2.16.4 |
| pytest | 9.2.0 |

Exact pins live in [`requirements.txt`](requirements.txt). No Redis, web
framework, ORM wrapper, or other dependency is installed.

## Directory structure

```text
synq-fde/
├── .dockerignore
├── .env                          # local secrets, git-ignored, never committed
├── .env.example                  # documented placeholders
├── .gitignore
├── Dockerfile                    # optional Stage 1 app/healthcheck image
├── README.md
├── alembic.ini                   # no credentials stored here
├── docker-compose.yml            # PostgreSQL 16.4 service + named volume
├── pytest.ini
├── requirements.txt
├── app/
│   ├── __init__.py
│   ├── main.py                   # placeholder entrypoint; no endpoints
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py             # pydantic-settings, URL derivation, secret guards
│   │   └── credentials.py        # key generation + HMAC-SHA256 derivation
│   ├── db/
│   │   ├── __init__.py
│   │   ├── base.py               # declarative Base + before_flush validation hook
│   │   ├── constants.py          # enums mirrored by DB CHECK constraints
│   │   ├── session.py            # lazy engine/session factory, session_scope()
│   │   └── models/
│   │       ├── __init__.py
│   │       ├── company.py
│   │       ├── identity.py
│   │       ├── api_credential.py
│   │       ├── document.py
│   │       ├── document_revision.py
│   │       └── ingestion_event.py
│   └── modules/                  # placeholders only (documents, events)
├── docker/
│   └── postgres/
│       └── init/
│           └── README.md         # initdb mount docs; no SQL is required
├── migrations/
│   ├── env.py                    # shared settings / programmatic URL override
│   ├── script.py.mako
│   └── versions/
│       └── 0001_initial_schema.py
├── scripts/
│   ├── __init__.py
│   ├── bootstrap.py              # idempotent demo seed, one-time key display
│   └── db_healthcheck.py         # connectivity + schema/revision checks
└── tests/
    ├── __init__.py
    ├── conftest.py               # disposable DB + transaction/committed fixtures
    ├── fixtures/
    │   ├── database.py           # synq_test_<12 hex> create/drop + Alembic helpers
    │   └── data.py               # Core row factories/inserts/error assertions
    ├── unit/                     # config, credentials, ORM validation
    ├── integration/              # migrations, catalog, constraints, JSONB, bootstrap
    └── concurrency/              # real multi-connection lock/race tests
```

## Database schema

All six tables use a UUID primary key (`gen_random_uuid()` server default),
timezone-aware `timestamptz` columns, and `NO ACTION` foreign keys (no silent
cascades). Every tenant-owned row is tied to a company directly or through its
parent.

### Tables and ownership chain

```text
companies
 ├──< identities ──< api_credentials
 ├──< documents ──< document_revisions
 │       ^               ^
 │       └── latest_revision_id (same document, composite FK)
 └──< ingestion_events >── document_id (same company, composite FK)
```

- `companies` — tenant root. `slug` is globally unique (`uq_companies_slug`).
- `identities` — a `feed` (no role) or `reader` (`role` in `finance`,
  `operations`) owned by a company. Unique `(company_id, identity_name)`.
- `api_credentials` — many per identity are allowed for rotation/expiry/revoke.
  `key_id` is globally unique. Only `key_id` and a 32-byte `bytea`
  HMAC-SHA256 hash are stored; there is no plaintext key column. Indexed by
  `identity_id`.
- `documents` — current document state per company, unique
  `(company_id, external_document_id)`. `latest_revision_id` is nullable so a
  document can be inserted before its first revision; it is updated in the
  same transaction that creates the revision.
- `document_revisions` — append-only history. Unique `(document_id, revision)`.
  An `upsert` requires non-NULL `supplier`, `visibility` (`finance` or
  `operations`), and `excerpt`; a `withdraw` requires all three to be NULL.
  A withdrawal is itself a revision and can be the latest revision, so history
  is retained rather than deleted.
- `ingestion_events` — event idempotency/deduplication ledger. Unique
  `(company_id, event_id)`. `payload` is `JSONB`. Indexed by
  `(company_id, document_id, revision)`.

### Composite foreign keys and the circular pointer

| Constraint | Definition | Purpose |
| --- | --- | --- |
| `fk_documents_company_id` | `documents(company_id) → companies(id)` | Document owner |
| `fk_documents_latest_revision` | `documents(id, latest_revision_id) → document_revisions(document_id, id)` | A latest pointer can only reference a revision of the **same** document |
| `fk_document_revisions_document_id` | `document_revisions(document_id) → documents(id)` | Revision owner |
| `fk_ingestion_events_company_document` | `ingestion_events(company_id, document_id) → documents(company_id, id)` | An event cannot reference another company's document |
| `fk_ingestion_events_company_id` | `ingestion_events(company_id) → companies(id)` | Event owner |
| `fk_identities_company_id` | `identities(company_id) → companies(id)` | Identity owner |
| `fk_api_credentials_identity_id` | `api_credentials(identity_id) → identities(id)` | Credential owner |

Supporting unique constraints for the composite keys:
`uq_documents_company_id_id (company_id, id)` and
`uq_document_revisions_document_id_id (document_id, id)` (in addition to each
table's UUID primary key). `ingestion_events.company_id` uses the existing
`companies` primary key.

The `documents ↔ document_revisions` cycle is broken as follows: the migration
creates `documents` without `fk_documents_latest_revision`, creates
`document_revisions`, then adds `fk_documents_latest_revision` with
`ALTER TABLE ... ADD CONSTRAINT`. Downgrade drops that constraint and the
trigger function before dropping either table.

**Important limitation:** PostgreSQL enforces that the latest pointer belongs
to the same document, but it does not enforce that it points to the highest
revision number. Monotonic pointer updates are a Stage 3 transactional
responsibility (see below).

### CHECK constraints (all enforced by PostgreSQL)

| Table | Constraint | Rule |
| --- | --- | --- |
| `identities` | `ck_identities_identity_type` | `identity_type IN ('feed', 'reader')` |
| `identities` | `ck_identities_identity_type_role` | `feed` ⇒ `role IS NULL`; `reader` ⇒ `role IS NOT NULL AND role IN ('finance', 'operations')` |
| `api_credentials` | `ck_api_credentials_hash_length` | `octet_length(credential_hash) = 32` |
| `document_revisions` | `ck_document_revisions_revision_positive` | `revision > 0` |
| `document_revisions` | `ck_document_revisions_operation_valid` | `operation IN ('upsert', 'withdraw')` |
| `document_revisions` | `ck_document_revisions_visibility_valid` | `visibility IS NULL OR visibility IN ('finance', 'operations')` |
| `document_revisions` | `ck_document_revisions_operation_fields` | `upsert` ⇒ supplier/visibility/excerpt all NOT NULL; `withdraw` ⇒ all three NULL |
| `ingestion_events` | `ck_ingestion_events_revision_positive` | `revision > 0` |
| `ingestion_events` | `ck_ingestion_events_status_valid` | `status IN ('processing', 'applied', 'stale', 'duplicate_revision')` |
| `ingestion_events` | `ck_ingestion_events_final_requires_document` | `status = 'processing' OR document_id IS NOT NULL` |

ORM models also expose `validate()` methods invoked by a `before_flush` hook
for fast, clear feedback. PostgreSQL constraints remain the final authority;
integration tests bypass the ORM with Core SQL to prove the database rejects
invalid rows with SQLSTATE `23514`.

### Ingestion event finalization guard

`processing` is a transient in-flight reservation state only. A transaction may
insert `status = 'processing'` (even with `document_id IS NULL`) while it
creates/locks the document and revision, then must update the row to one of the
three final statuses with a non-NULL `document_id` before committing.

PostgreSQL CHECK constraints are immediate, so commit-time enforcement uses a
deferred constraint trigger:

- Function: `synq_assert_ingestion_event_finalized()`
- Trigger: `trg_ingestion_events_finalized`
  `AFTER INSERT OR UPDATE ON ingestion_events`
  `DEFERRABLE INITIALLY DEFERRED FOR EACH ROW`
- At COMMIT it re-reads the row and raises SQLSTATE `23514`
  (`check_violation`) if the row still exists with a non-final status, or with
  no document. It also catches final → `processing` reverts before commit.

Therefore committed rows can only have status `applied`, `stale`, or
`duplicate_revision`; `processing` can exist only inside an uncommitted
transaction and disappears on rollback.

### Indexes

| Index | Definition | Why |
| --- | --- | --- |
| `idx_api_credentials_identity_id` | `api_credentials(identity_id)` | Credential lookup per identity |
| `idx_revisions_supplier_normalized` | `document_revisions(LOWER(BTRIM(supplier)))` | Normalized, case-insensitive supplier lookup |
| `idx_events_company_document_revision` | `ingestion_events(company_id, document_id, revision)` | Event history / duplicate-revision checks |

Primary keys and unique constraints create their own unique indexes. No
redundant `idx_documents_company` exists because
`uq_documents_company_external_id (company_id, external_document_id)` already
has `company_id` as its leading column for company-scoped lookups.

## Migrations (Alembic)

- `alembic.ini` intentionally contains no database URL credentials. `migrations/env.py`
  resolves the URL from `config.attributes["database_url"]` (tests) or shared
  app settings (`DATABASE_URL`, otherwise assembled from `POSTGRES_*`).
- Single head: `0001_initial_schema` (base → head in one step).
- The migration is hand-written SQL via Alembic operations, including
  PostgreSQL-specific `JSONB`, `UUID`, expression index, trigger, and function.
- `alembic check` compares ORM metadata to the migrated live database and
  reports no drift.
- `alembic downgrade base` removes the trigger, function, all indexes, all six
  tables, and `alembic_version`; re-running `upgrade head` works on the same
  database.

```powershell
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\alembic.exe current
.\.venv\Scripts\alembic.exe check
.\.venv\Scripts\alembic.exe downgrade base   # destructive to schema/data; dev only
```

## Quick start

Prerequisites: Python 3.11+, Docker Desktop/Engine with Compose v2, and an
installed PostgreSQL client is **not** required (scripts use psycopg).

```powershell
# 1. Create and populate the virtual environment
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Create local configuration and replace placeholder secrets
Copy-Item .env.example .env
# Edit .env: set a strong POSTGRES_PASSWORD and CREDENTIAL_HMAC_SECRET (32+ chars).
# Keep DATABASE_URL in sync, or remove DATABASE_URL to derive it from POSTGRES_*.

# 3. Start PostgreSQL and wait for its healthcheck
docker compose up -d postgres
docker compose ps

# 4. Wait for connectivity, then apply migrations
.\.venv\Scripts\python.exe -m scripts.db_healthcheck --wait 30
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m scripts.db_healthcheck --require-schema

# 5. Seed demo data. Capture the one-time keys securely if you need them.
.\.venv\Scripts\python.exe -m scripts.bootstrap
```

The bootstrap step is optional for schema acceptance, but required if you want
the Alder/Birch demo companies, identities, and credentials. Never paste its
output into shared logs, tickets, or commits.

### Environment variables

| Variable | Required | Notes |
| --- | --- | --- |
| `APP_NAME` | no | Defaults to `Synq AI` |
| `APP_ENV` | no | Defaults to `development` |
| `DATABASE_URL` | no* | Must be `postgresql+psycopg://...` with a database name. If set, it is authoritative and takes precedence over `POSTGRES_*`. |
| `POSTGRES_DB` | Compose + fallback | Default `synq_db`; consumed by Compose and URL derivation |
| `POSTGRES_USER` | Compose + fallback | Default `synq_user` |
| `POSTGRES_PASSWORD` | Compose + fallback* | Required when `DATABASE_URL` is absent; Compose requires it |
| `POSTGRES_HOST` | fallback | Default `localhost` |
| `POSTGRES_PORT` | fallback | Default `5432`; also the published host port |
| `CREDENTIAL_HMAC_SECRET` | bootstrap | Minimum 32 characters; server-side HMAC key |

\* Either `DATABASE_URL` must be set or `POSTGRES_PASSWORD` must be set so the
URL can be derived. `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`
(and `CREDENTIAL_HMAC_SECRET` for bootstrap) are required for a complete local
setup.

Settings are cached with `lru_cache`; restart a process after changing `.env`.
`SecretStr` and `repr=False` keep password fields out of settings reprs, and
scripts never print connection URLs.

## Docker configuration

`docker-compose.yml`:

- Service `postgres`, image `postgres:16.4-alpine` (pinned official image).
- Required env interpolation with `${VAR:?message}` for database, user, and
  password so Compose fails fast if `.env` is missing.
- Port mapping `${POSTGRES_PORT:-5432}:5432`.
- Healthcheck: `pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"` every 5s
  (timeout 5s, 12 retries, 5s start period).
- `restart: unless-stopped`, `stop_grace_period: 30s`.
- Named volume `synq_postgres_data` with explicit name
  `synq-fde-postgres-data` mounted at `/var/lib/postgresql/data`.
- `./docker/postgres/init` mounted read-only at
  `/docker-entrypoint-initdb.d`; it intentionally contains only a README (no
  init SQL). The Alembic migration remains the single source of schema truth.

### Persistence and restart verification

Data lives in the named volume, not the container. Both a container restart and
a full `down`/`up` without `-v` preserve it:

```powershell
docker compose restart postgres              # or: docker compose down; docker compose up -d postgres
docker compose ps                            # wait for "healthy"
.\.venv\Scripts\python.exe -m scripts.db_healthcheck --require-schema
```

To destroy data and start from a blank PostgreSQL volume (destructive):

```powershell
docker compose down -v
docker compose up -d postgres
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m scripts.bootstrap
```

Caveats:

- `POSTGRES_PASSWORD` is applied by PostgreSQL only when initializing an empty
  data directory. Editing `.env` later does not change the role password in an
  existing volume; use `ALTER ROLE` or recreate the volume.
- Downstream developers must use the same `CREDENTIAL_HMAC_SECRET` used when
  their credentials were issued; changing it invalidates verification of
  existing hashes.
- `Dockerfile` is an optional Stage 1 image (Python 3.11.9-slim, non-root user
  `synq`, dependencies installed from pinned `requirements.txt`, default CMD
  runs `python -m scripts.db_healthcheck --wait 30`). Compose currently defines
  only the PostgreSQL service; wiring an app service is a later stage.

## Bootstrap and credential handling

`python -m scripts.bootstrap` runs in a single transaction and writes demo
records for Alder and Birch:

- Companies: `Alder` (`alder`), `Birch` (`birch`).
- Six identities: one `feed` per company plus `finance` and `operations`
  `reader` identities per company (`alder_feed`, `alder_finance`,
  `alder_operations`, `birch_feed`, `birch_finance`, `birch_operations`).
- One API credential per identity, created only if that identity has **zero**
  credential rows.

Idempotency and safety guarantees:

- Re-running creates only missing companies, identities, or credentials;
  existing rows are not overwritten. If a company exists with the same slug but
  a different name, that name is left untouched.
- Existing credentials are never rotated, replaced, un-revoked, or extended,
  even if expired or revoked. An identity with any credential row is skipped.
- Uses `INSERT ... ON CONFLICT DO NOTHING` for companies/identities and locks
  each identity row before checking for credentials, so concurrent bootstrap
  runs cannot both issue a credential for the same identity.
- Fails fast with an actionable message if migrations have not been applied or
  if `CREDENTIAL_HMAC_SECRET` is missing/short.
- If any step fails, the transaction rolls back; newly issued keys from the
  failed run are not valid.

Credential format and storage:

- Key format: `synq_<uuid key_id>_<url-safe random secret>` (32 random bytes
  encoded with `secrets.token_urlsafe`).
- Stored hash: raw 32-byte `HMAC-SHA256(key=CREDENTIAL_HMAC_SECRET,
  message=full_api_key)` in `api_credentials.credential_hash` (`bytea`), with
  a DB CHECK requiring exactly 32 bytes.
- Newly issued keys are printed **once** under an explicit `SENSITIVE` banner.
  They are never written to the database, files, or logs by this repository and
  cannot be recovered from the stored hash. Credential dataclasses/result
  objects suppress keys from `repr`.
- If the one-time output is lost, reset the development volume
  (`docker compose down -v`) and bootstrap again; there is no recovery path.
- Verification/authentication (including constant-time `hmac.compare_digest`
  checks), rotation APIs, and rate limiting are Stage 2+ work and are not
  implemented here.

## Health check script

```powershell
.\.venv\Scripts\python.exe -m scripts.db_healthcheck                  # connectivity + status
.\.venv\Scripts\python.exe -m scripts.db_healthcheck --wait 30        # retry up to 30s
.\.venv\Scripts\python.exe -m scripts.db_healthcheck --require-schema # non-zero if incomplete
```

It performs read-only queries: current database, server version, presence of
the six required tables, and the Alembic revision. It never prints the database
URL or password. Exit code is non-zero on connection failure, or on missing
schema when `--require-schema` is set. `--interval SECONDS` controls the retry
delay (default 0.5s).

## Tests

The database suites require a running PostgreSQL reachable with the configured
settings. They **never** touch the development database `synq_db` for writes or
schema changes:

- The session fixture connects to the server's `postgres` admin database and
  creates a database named `synq_test_<12 lowercase hex>`, runs Alembic
  `upgrade head` on it, and force-drops it at session end.
- Helpers refuse any database name that does not match
  `^synq_test_[0-9a-f]{12}$`.
- The configured PostgreSQL role therefore needs `CREATEDB` (the Docker Compose
  bootstrap user owns the cluster and has it).
- Migration tests create and drop their own separate `synq_test_*` databases so
  downgrade/upgrade runs on truly empty databases.
- Most tests run inside an outer transaction that is always rolled back.
  Committed-write tests use a fixture that truncates the six test tables before
  and after each test. Concurrency tests use independent engines/connections
  to the disposable test database and observe real PostgreSQL lock waits via
  `pg_stat_activity`.

Run everything:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Or by suite (directory-based markers are added automatically):

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit -q
.\.venv\Scripts\python.exe -m pytest -m integration -q
.\.venv\Scripts\python.exe -m pytest -m concurrency -q
```

Last full local run against real PostgreSQL 16.4: **205 passed** in a fresh run
(0 failed, 0 skipped):

| Suite | Tests | Focus |
| --- | --- | --- |
| `tests/unit` | 82 | Settings/URL validation and secret guards, credential format/HMAC derivation, ORM `validate()` and `before_flush` behaviour |
| `tests/integration` | 116 | Connectivity/isolation, upgrade from empty DB, downgrade+re-upgrade, no Alembic drift, catalog constraints/types/indexes, deferred trigger metadata, company/identity/credential/document/revision/event constraints, JSONB equality, transaction rollback, bootstrap idempotency/credential preservation/one-time output, healthcheck functions |
| `tests/concurrency` | 7 | Concurrent document creation (`ON CONFLICT` convergence and plain unique-violation loser), concurrent event reservation with observed lock wait, commit winner vs rollback-then-winner, `SELECT ... FOR UPDATE` blocking and `FOR UPDATE NOWAIT` (`55P03`) under commit/rollback |

Notable database-level cases verified with Core SQL (bypassing ORM
validation): cross-company document references in events are rejected with
`23503`, a latest-revision pointer to another document's revision is rejected
with `23503`, deleting a pointed-to withdrawal is blocked, reader with NULL
role is rejected (three-valued-logic-safe CHECK), every `upsert`/`withdraw`
field combination is checked, deferred trigger rejects committed `processing`
rows (with or without document) with `23514`, and reverting a finalized row to
`processing` cannot commit.

## Stage 3 concurrency and transaction design

Stage 1 proves the database primitives and constraints; Stage 3 must implement
the event-processing transaction using them. Planned flow per incoming event
(`company_id`, `event_id`, document external ID, `revision`, payload):

1. **Begin one READ COMMITTED transaction** and validate the payload/identity
   before taking locks.
2. **Reserve the event idempotently** with
   `INSERT INTO ingestion_events (..., document_id = NULL, status = 'processing')
   ... ON CONFLICT (company_id, event_id) DO NOTHING RETURNING id`.
   - Winner: owns an uncommitted reservation and must finalize it before
     commit. Saving `processing` is allowed; committing it is rejected by the
     deferred trigger.
   - Loser (same event arriving concurrently): `INSERT ... ON CONFLICT DO
     NOTHING` blocks on the winner's unique-index entry until the winner
     commits or rolls back. If the winner committed, the loser reads the
     existing event row and returns an idempotent duplicate response without
     mutating it. If the winner rolled back, the loser inserts its own
     reservation and becomes the winner. This is exercised with real
     connections and observed `Lock` waits in `tests/concurrency`.
3. **Create-or-select the document safely** with
   `INSERT INTO documents (company_id, external_document_id, ...) ... ON
   CONFLICT (company_id, external_document_id) DO NOTHING RETURNING id`,
   falling back to a `SELECT` when no row was returned.
4. **Serialize per-document processing** with
   `SELECT ... FROM documents WHERE id = :id FOR UPDATE`. This row lock makes
   concurrent events for the same document queue behind each other. The
   pointer check below, revision insert, and pointer update are all protected
   by this lock. (Stage 1 verifies that this lock blocks other backends until
   commit/rollback and that `NOWAIT` fails fast with `55P03`.)
5. **Classify revision ordering** while holding the document lock:
   compare the incoming revision with the current latest revision and history.
   - If this revision was already applied (`UNIQUE (document_id, revision)` or
     latest pointer already at/above it), finalize the event as
     `duplicate_revision` or `stale` as appropriate without changing history.
   - Otherwise insert the immutable revision row (`upsert` or `withdraw`; a
     withdrawal carries NULL supplier/visibility/excerpt) and advance
     `documents.latest_revision_id` only to the newly inserted revision id.
   - Pointer updates are monotonic: never move the pointer to an older
     revision. PostgreSQL cannot express "highest revision" as a constraint, so
     this transaction rule is the authority.
6. **Finalize the event row** with `status IN ('applied', 'stale',
   'duplicate_revision')` and the non-NULL `document_id`, all in the same
   transaction.
7. **Commit atomically.** Event reservation/finalization, document creation,
   revision insert, and pointer update become visible together or not at all.
   A crash rolls back the reservation, so no committed `processing` row can
   exist; the deferred trigger independently refuses any commit that forgets
   to finalize.
8. **Lock ordering / deadlock avoidance:** always acquire locks in one
   consistent order (event reservation first, then the single document row),
   and avoid holding document locks while waiting on unrelated events. Stage 3
   should set statement/lock timeouts and consider bounded retries for
   deadlock (`40P01`) / serialization failures if additional lock paths are
   introduced.

## Out of scope / incomplete acceptance criteria

Stage 1 intentionally stops at the database foundation. The following are not
implemented and must not be presented as complete:

- `POST /events` and `POST /answers` HTTP endpoints and request/response
  schemas.
- Authentication/authorization middleware, API-key verification
  (`hmac.compare_digest`), authorization by company/role, and revocation /
  expiry enforcement at request time.
- Stage 3 event-processing transaction logic itself (idempotent reservation,
  document locking, revision ordering/classification, historical queries,
  supplier search API). The DB constraints and concurrency tests prove the
  primitives only.
- Database-level enforcement that `latest_revision_id` is the highest revision
  number (documented limitation; Stage 3 row-lock rule).
- LLM/RAG features, answer generation, Redis, queues/workers, and embeddings.
- Production deployment hardening: TLS, secret manager, backups, monitoring,
  connection-pool sizing/load testing, CI pipeline, and non-demo users.
- GitHub remote/push: local Git repository only, pending a user-provided
  repository URL and private/public choice.

## Troubleshooting

- **`POSTGRES_* must be set in .env`** — copy `.env.example` to `.env` and fill
  required values before `docker compose`.
- **`DATABASE_URL must use ... postgresql+psycopg://`** — update `DATABASE_URL`
  in `.env`; asyncpg/psycopg2 URLs are rejected.
- **Schema warning / missing tables** — run
  `.\.venv\Scripts\alembic.exe upgrade head`, then re-run the health check with
  `--require-schema`.
- **`SchemaNotInitializedError` from bootstrap** — migrations have not been
  applied to that database.
- **Connection refused / password authentication failed after changing `.env`**
  — the container may not be healthy yet, or the PostgreSQL role password in
  the existing volume differs from `.env`. For a disposable local volume only,
  `docker compose down -v` and re-bootstrap.
- **Port 5432 already in use** — set `POSTGRES_PORT` (and the matching port in
  `DATABASE_URL` if you keep it explicit, or remove `DATABASE_URL` so it is
  derived).
- **Lost demo API keys** — hashes are one-way and the plaintext is not stored.
  Reset the disposable local volume and bootstrap again; do not rotate
  automatically on rerun.
