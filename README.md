# Synq AI — Stages 1–5 with Stage 6A Hardening and Stage 6C Staging Deployment

Stage 4 builds on the completed Stage 1 PostgreSQL foundation, Stage 2 API-key
authentication, and Stage 3 transactional event ingestion in `synq-fde`. It adds
the read-only `POST /answers` endpoint for authenticated `operations` and
`finance` reader identities: strict request/response validation, company- and
role-scoped retrieval from each document's latest revision pointer, exact
payment-term line extraction, deterministic conflict resolution, and
evidence-backed citations over one consistent PostgreSQL snapshot. Stage 1
tables/constraints, Stage 2 authentication/lifecycle/provisioning/CLI/seed data,
and Stage 3 ingestion remain in place. **No Stage 4 schema change or migration
was required** — the existing schema, composite foreign keys, and
`idx_revisions_supplier_normalized` expression index already support the answer
query. Answers are deterministic rule-based results, not LLM output.

Stage 5 verification adds **no product features or schema changes**. It adds a
real-HTTP acceptance suite in `tests/acceptance/` (actual Uvicorn process +
disposable PostgreSQL + real HTTP, including controlled PostgreSQL lock
barriers), local containerized staging-like deployment verification, and
deployment documentation in [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md). Remote
staging deployment was **blocked/not executed at Stage 5** because there was no
staging target or deployment credentials and no paid infrastructure had been
authorized; Stage 6C later added a staging-only Railway/Neon deployment (see
below).

Stage 6A deployment readiness and hardening adds **no product features or schema
changes**. It changes the image's default startup from a one-shot health check
to the long-lived Uvicorn service (`app.main:app`, `0.0.0.0`,
`PORT` configurable with default `8000`) as the existing non-root `synq` user,
adds unauthenticated `GET /health/live` and `GET /health/ready` probes, maps
expected PostgreSQL availability failures on protected routes to sanitized HTTP
`503` responses while preserving authentication errors and non-availability
failures, and adds controlled request-ID logging without raw database exception
text, tracebacks, credentials, or connection details. Deployment startup,
migrations, CLI health checks, and HTTP probes remain distinct operations; see
[Stage 6A deployment readiness and hardening](#stage-6a-deployment-readiness-and-hardening).

Stage 6C adds a **staging-only** deployment on Railway
(`https://synq-api-staging.up.railway.app`, Singapore) backed by a non-primary
Neon staging branch and least-privilege runtime role, plus optional
env-driven CORS (`CORS_ALLOWED_ORIGINS`) for the Lovable frontend. Production
was not modified, migrated, or deployed. See
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) and
[`docs/FRONTEND_INTEGRATION.md`](docs/FRONTEND_INTEGRATION.md) for staging and
Lovable integration details.

> **Scope:** Stages 1, 2, 3, and the Stage 4 `POST /answers` endpoint described
> under [Stage 4 answer API](#stage-4-answer-api-post-answers), alongside the
> Stage 3 `POST /events` endpoint under
> [Stage 3 event ingestion API](#stage-3-event-ingestion-api-post-events).
> Historical document/revision browsing APIs, supplier search APIs,
> LLM/RAG/embeddings features, and frontend code are **not** implemented.
> Isolated Stage 2 test-only routes continue to exercise the authorization
> dependencies for the feed/reader permission matrix. See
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
| FastAPI | 0.168.1 |
| Uvicorn | 0.58.0 |
| httpx2 | 2.18.1 (used by Starlette 1.10's TestClient; `httpx` removed) |
| pytest | 9.2.0 |

Exact pins live in [`requirements.txt`](requirements.txt). No Redis, LLM/RAG
framework, embedding library, or other runtime dependency is installed.

## Directory structure

```text
synq-fde/
├── .dockerignore
├── .env                          # local secrets, git-ignored, never committed
├── .env.example                  # documented placeholders
├── .gitignore
├── Dockerfile                    # FastAPI service image (Uvicorn default CMD)
├── README.md
├── alembic.ini                   # no credentials stored here
├── docker-compose.yml            # PostgreSQL 16.4 service + named volume
├── docs/
│   └── DEPLOYMENT.md             # Stages 5–6A local deployment + hardening guide
├── pytest.ini
├── requirements.txt
├── app/
│   ├── __init__.py
│   ├── main.py                   # FastAPI create_app()/app; global error handlers
│   ├── api/
│   │   ├── router.py             # includes health + admin + events + answers routers
│   │   ├── admin/
│   │   │   └── companies.py      # POST /admin/companies
│   │   └── routes/
│   │       ├── answers.py        # POST /answers (Stage 4)
│   │       ├── events.py         # POST /events (Stage 3)
│   │       └── health.py         # GET /health/live, GET /health/ready (Stage 6A)
│   ├── auth/
│   │   ├── api_key.py            # Bearer extraction + credential re-exports
│   │   ├── dependencies.py       # get_current_principal(), per-request session
│   │   ├── permissions.py        # require_feed/reader/platform-admin deps
│   │   └── principal.py          # immutable AuthenticatedPrincipal
│   ├── cli/
│   │   └── credentials.py        # python -m app.cli.credentials ...
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py             # pydantic-settings, URL/secret/Stage 2 policy guards
│   │   ├── credentials.py        # synq_<key_id>.<secret> generation, parsing, HMAC
│   │   ├── observability.py      # request/error correlation IDs + sanitized error logs
│   │   └── security.py           # UTC helpers + constant-time comparison
│   ├── db/
│   │   ├── __init__.py
│   │   ├── base.py               # declarative Base + before_flush validation hook
│   │   ├── constants.py          # enums mirrored by DB CHECK constraints
│   │   ├── errors.py             # PostgreSQL availability-error classifier (Stage 6A)
│   │   ├── session.py            # lazy engine/session factory, session_scope()
│   │   └── models/
│   │       ├── __init__.py
│   │       ├── company.py
│   │       ├── identity.py
│   │       ├── api_credential.py
│   │       ├── document.py
│   │       ├── document_revision.py
│   │       └── ingestion_event.py
│   ├── modules/                  # placeholders only (documents, events)
│   ├── schemas/
│   │   ├── answers.py            # strict Stage 4 answer request/response schemas
│   │   ├── events.py             # strict Stage 3 event request/response schemas
│   │   ├── health.py             # Stage 6A liveness/readiness response schemas
│   │   └── provisioning.py       # strict request/response schemas (no hashes)
│   └── services/
│       ├── answer_service.py          # Stage 4 latest-revision answer query/resolution
│       ├── authentication_service.py  # DB-backed key verification, throttle
│       ├── credential_service.py      # issue/expire/rotate/revoke/list
│       ├── company_provisioning.py    # shared transactional provisioner
│       ├── event_ingestion_service.py # Stage 3 transaction, locking, revisions
│       └── payment_term_extractor.py  # deterministic exact full-line extraction
├── docker/
│   └── postgres/
│       └── init/
│           └── README.md         # initdb mount docs; no SQL is required
├── migrations/
│   ├── env.py                    # shared settings / programmatic URL override
│   ├── script.py.mako
│   └── versions/
│       └── 0001_initial_schema.py  # unchanged from Stage 1; sole head
├── scripts/
│   ├── __init__.py
│   ├── bootstrap.py              # Stage 1 dev demo seed (Alder/Birch)
│   ├── db_healthcheck.py         # connectivity + schema/revision checks
│   └── seed_data.py              # Stage 2 env-restricted, idempotent seed
└── tests/
    ├── __init__.py
    ├── conftest.py               # disposable DB + transaction/committed fixtures
    ├── fixtures/
    │   ├── database.py           # synq_test_<12 hex> create/drop + Alembic helpers
    │   ├── data.py               # Core row factories/inserts/error assertions
    │   ├── stage2.py             # Stage 2 test app/settings/provisioning helpers
    │   ├── stage3.py             # Stage 3 ingestion test helpers/failure triggers
    │   ├── stage4.py             # Stage 4 answer helpers/seeding/reader keys
    │   └── stage5.py             # Stage 5 acceptance HTTP/lock/integrity helpers
    ├── unit/                     # config, credentials, security, schemas, ORM, extractor, Stage 6A classifier/logging
    ├── integration/              # Stage 1 DB + Stage 2 auth/API + Stages 3/4 endpoints + Stage 6A health/outage
    ├── concurrency/              # real multi-connection lock/race/snapshot tests (Stages 1, 3, 4)
    └── acceptance/               # Stage 5–6A real Uvicorn/HTTP/PostgreSQL + Docker startup/healthcheck tests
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
revision number. Monotonic pointer updates are enforced by the Stage 3
transactional row-lock rule (see
[Revision ordering](#revision-ordering-withdrawals-and-restoration)).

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

**Stage 2:** the existing Stage 1 schema already stores everything Stage 2
needs (`companies`, `identities`, `api_credentials.key_id`, 32-byte
`credential_hash`, `expires_at`, `revoked_at`, `last_used_at`). No table,
column, or migration was added or changed, and `alembic check` still reports
no drift.

**Stage 3:** the same is true for event ingestion. `ingestion_events`,
`documents`, and `document_revisions` already provide the unique keys, composite
foreign keys, field CHECK constraints, indexes, and deferred finalization
trigger that `POST /events` needs. No table, column, or migration was added or
changed, and `alembic check` still reports no drift.

**Stage 4:** the same is true for deterministic answers. `documents` and
`document_revisions` already provide `latest_revision_id`, external document
IDs, stored supplier/visibility/excerpt fields, and the
`idx_revisions_supplier_normalized` index on `lower(btrim(supplier))` used by
the answer query. No table, column, index, constraint, or migration was added or
changed, and `alembic check` still reports no drift.

## Quick start

Prerequisites: Python 3.11+, Docker Desktop/Engine with Compose v2, and an
installed PostgreSQL client is **not** required (scripts use psycopg).

```powershell
# 1. Create and populate the virtual environment
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Create local configuration and replace placeholder secrets
Copy-Item .env.example .env
# Edit .env with strong values for:
#   POSTGRES_PASSWORD, CREDENTIAL_HMAC_SECRET (32+ chars),
#   PLATFORM_ADMIN_API_KEY (32+ chars, separate from company keys).
# Keep DATABASE_URL in sync, or remove DATABASE_URL to derive it from POSTGRES_*.
# Leave CREDENTIAL_ALLOW_NON_EXPIRING=false unless non-expiring keys are required.

# 3. Start PostgreSQL and wait for its healthcheck
docker compose up -d postgres
docker compose ps

# 4. Wait for connectivity, then apply migrations
.\.venv\Scripts\python.exe -m scripts.db_healthcheck --wait 30
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m scripts.db_healthcheck --require-schema

# 5. Seed Stage 2 demo data (development/local/test/testing only).
# Capture the one-time keys securely if you need them; reruns print no keys.
.\.venv\Scripts\python.exe -m scripts.seed_data
# Optional legacy Stage 1 demo seed (Alder/Birch): .\.venv\Scripts\python.exe -m scripts.bootstrap

# 6. Optional: serve the API locally (health probes + admin + Stage 3 ingestion + Stage 4 answers)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
#    GET http://127.0.0.1:8000/health/live   -> 200 {"status":"alive"}
#    GET http://127.0.0.1:8000/health/ready  -> 200 ready or 503 not_ready

# 7. With a feed API key from provisioning/rotation, POST /events
#    (see "Stage 3 event ingestion API" below for request/response examples).

# 8. With an operations/finance reader API key, POST /answers
#    (see "Stage 4 answer API" below for request/response examples).
```

`scripts.seed_data` and `scripts.bootstrap` are manual steps and never run
automatically. Never paste their `SENSITIVE` output into shared logs, tickets,
or commits. If `PLATFORM_ADMIN_API_KEY` is unset or shorter than 32 characters,
`POST /admin/companies` fails closed with `503` rather than accepting requests.

### Environment variables

| Variable | Required | Notes |
| --- | --- | --- |
| `APP_NAME` | no | Defaults to `Synq AI` |
| `APP_ENV` | no | Defaults to `development`. Seed script permits only `development`, `local`, `test`, `testing` (case-insensitive). |
| `DATABASE_URL` | no* | Must be `postgresql+psycopg://...` with a database name. If set, it is authoritative and takes precedence over `POSTGRES_*`. |
| `POSTGRES_DB` | Compose + fallback | Default `synq_db`; consumed by Compose and URL derivation |
| `POSTGRES_USER` | Compose + fallback | Default `synq_user` |
| `POSTGRES_PASSWORD` | Compose + fallback* | Required when `DATABASE_URL` is absent; Compose requires it |
| `POSTGRES_HOST` | fallback | Default `localhost` |
| `POSTGRES_PORT` | fallback | Default `5432`; also the published host port |
| `CREDENTIAL_HMAC_SECRET` | auth/issuance | Minimum 32 characters; server-side HMAC key. Changing it invalidates verification of existing stored hashes. |
| `PLATFORM_ADMIN_API_KEY` | admin API | Minimum 32 characters; separate platform administrator secret for `/admin/companies`. Never stored in `api_credentials`; unset/short fails closed with `503`. |
| `CREDENTIAL_DEFAULT_TTL_DAYS` | no | Default `365` (range 1–3650); default expiration for newly issued credentials. |
| `CREDENTIAL_ALLOW_NON_EXPIRING` | no | Default `false`; non-expiring credentials require BOTH this server opt-in and an explicit request `non_expiring=true`. |
| `CREDENTIAL_LAST_USED_UPDATE_INTERVAL_SECONDS` | no | Default `300` (range 0–86400); throttles `last_used_at` writes; `0` updates every request. |
| `CREDENTIAL_ROTATION_GRACE_MINUTES` | no | Default `15` (range 1–1440); default grace window for grace-mode rotation. |
| `CORS_ALLOWED_ORIGINS` | no | Comma-separated browser origins allowed by CORS; empty disables CORS headers, `*` allows any origin (no cookies/credentials are used). |

\* Either `DATABASE_URL` must be set or `POSTGRES_PASSWORD` must be set so the
URL can be derived. `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`
(plus `CREDENTIAL_HMAC_SECRET`, and `PLATFORM_ADMIN_API_KEY` for the admin API)
are required for a complete local setup.

Settings are cached with `lru_cache`; restart a process after changing `.env`.
`SecretStr` and `repr=False` keep password, HMAC, admin-key, DB-URL, and API-key
fields out of settings/result reprs, and scripts never print connection URLs.

## Stage 2 architecture and authentication

### API key format and storage

- Format: `synq_<key_id>.<secret>`, where `key_id` is a lowercase UUID and
  `secret` is `secrets.token_urlsafe(32)` (256 random bits, 43 URL-safe chars).
- Only `key_id` (UUID) and a raw 32-byte `HMAC-SHA256(key=CREDENTIAL_HMAC_SECRET,
  message=complete_api_key)` in `api_credentials.credential_hash` (`bytea`) are
  stored. There is no plaintext column. A DB CHECK requires exactly 32 bytes.
- Verification uses constant-time `hmac.compare_digest`; a syntactically valid
  key with an unknown `key_id` performs a dummy HMAC comparison before failing.
- Malformed tokens, unknown `key_id`, wrong secret, expired/revoked credential,
  and inactive identity all return the same `401` body
  `{"detail": "Authentication failed."}` with `WWW-Authenticate: Bearer`.
  Responses never reveal which check failed or whether the key ID exists.
- New plaintext keys are returned/printed exactly once: in the provisioning
  response, CLI `provision`/`rotate` output, or seed output under a `SENSITIVE`
  banner. They are never written to DB, logs, or repository files, and result
  dataclasses suppress them from `repr`.
- An authentication request resolves the principal solely from the database
  join of `api_credentials` → `identities`:
  `AuthenticatedPrincipal(identity_id, company_id, identity_type, role, credential_id)`.
  Request bodies/query parameters/headers cannot override company, identity
  type, or role.
- `last_used_at` tracking writes are throttled by
  `CREDENTIAL_LAST_USED_UPDATE_INTERVAL_SECONDS` and committed before endpoint
  work begins. Failed authentication never updates it.

### Request authentication flow

```text
Authorization: Bearer synq_<key_id>.<secret>
        │
        ▼
extract_bearer_token()  ── missing/malformed ──► 401 generic
        │
        ▼
parse_api_key()         ── malformed ──────────► 401 generic
        │
        ▼
SELECT api_credentials JOIN identities WHERE key_id = :key_id
        │ unknown → dummy HMAC compare ────────► 401 generic
        ▼
HMAC-SHA256(raw key, CREDENTIAL_HMAC_SECRET) compare_digest
        │ mismatch ────────────────────────────► 401 generic
        ▼
revoked_at IS NULL? expires_at > now? identity.is_active?
        │ any failure ─────────────────────────► 401 generic
        ▼
throttled last_used_at update + commit
        │
        ▼
AuthenticatedPrincipal ──► authorization dependency (403 or allow)
```

### Authorization dependencies (`app/auth/permissions.py`)

| Dependency | Policy |
| --- | --- |
| `get_current_principal()` | Authenticated company principal, any active type/role. Returns `401` generic when unauthenticated. |
| `require_feed_identity()` | Only `identity_type == "feed"` and `role IS NULL`. Used by production `POST /events`. |
| `require_reader_identity()` | Only `identity_type == "reader"` with role `operations` or `finance`. Used by production `POST /answers`. |
| `require_platform_admin()` | Separate platform administrator secret only; never authenticates company credentials. |

An authenticated identity lacking permission receives `403`
`{"detail": "Insufficient permissions."}`; an unauthenticated request receives
`401` generic first. The production `POST /events` route uses
`require_feed_identity`, and the production `POST /answers` route uses
`require_reader_identity`. Stage 2 also proved the matrix with isolated
test-only routes (`tests/fixtures/stage2.py`), which still exist only in tests
and do not conflict with the production `/events` or `/answers` routes:

| Caller | `POST /events` (`require_feed_identity`) | `POST /answers` (`require_reader_identity`) |
| --- | --- | --- |
| `feed` identity (`role=NULL`) | allowed | `403` |
| `reader` (`role=operations`) | `403` | allowed |
| `reader` (`role=finance`) | `403` | allowed |
| missing/invalid/expired/revoked/inactive | `401` generic | `401` generic |

### Platform administrator authentication

- `X-Platform-Admin-Key: <PLATFORM_ADMIN_API_KEY>` is the preferred header.
  `Authorization: Bearer <PLATFORM_ADMIN_API_KEY>` is also accepted for operator
  convenience on admin routes. When both headers are supplied,
  `X-Platform-Admin-Key` takes precedence and `Authorization` is ignored; an
  incorrect `X-Platform-Admin-Key` returns `401` even if `Authorization` is valid.
- The configured key must be at least 32 characters. It is compared with
  constant-time `hmac.compare_digest`. Missing/short configuration fails closed
  with `503` `{"detail": "Platform administration is not configured."}`.
- Missing or incorrect admin headers return `401`
  `{"detail": "Platform administrator authentication failed."}`.
- Company API keys in `Authorization: Bearer synq_...` are never checked
  against company credentials on admin routes, so they cannot call the admin
  API. The platform admin key is never stored in `api_credentials` and cannot
  authenticate as a company identity, even if it happens to look like a
  `synq_...` key.

## Company provisioning service and admin API

`app/services/company_provisioning.py` is the single transactional provisioning
implementation shared by the admin API, the CLI, and the seed script. It
creates, in one transaction:

1. A `companies` row with caller-supplied `name` and unique `slug`.
2. A `feed` identity, `role=NULL`, default name `<Company> Feed`.
3. An `operations` `reader` identity, default name `<Company> Operations`.
4. A `finance` `reader` identity, default name `<Company> Finance`.
5. One initial credential per identity, with the same resolved expiration.

Identity types and roles are hard-coded (`feed`/NULL, `reader`/operations,
`reader`/finance). Callers may customize the company name/slug and the three
identity display names, but there is no request field for arbitrary identity
types, roles, or privileged flags (`extra="forbid"` rejects them with `422`).
Any failure rolls back the whole transaction; duplicate slugs (including races
caught by `uq_companies_slug`) raise a conflict and never rotate or replace
existing credentials.

### Protected endpoint: `POST /admin/companies`

Request (strict JSON; unknown fields rejected):

```http
POST /admin/companies HTTP/1.1
Host: localhost:8000
X-Platform-Admin-Key: <PLATFORM_ADMIN_API_KEY>
Content-Type: application/json

{
  "name": "Acme Manufacturing",
  "slug": "acme-manufacturing"
}
```

Optional fields: `feed_identity_name`, `operations_identity_name`,
`finance_identity_name`, `credential_expires_at` (timezone-aware ISO-8601
future timestamp), and `non_expiring` (boolean, default `false`; requires
`CREDENTIAL_ALLOW_NON_EXPIRING=true` and cannot be combined with
`credential_expires_at`).

Example response (`201 Created`; schema exists only in this one-time response
and contains no `credential_hash` field):

```json
{
  "company_id": "<uuid>",
  "company_name": "Acme Manufacturing",
  "company_slug": "acme-manufacturing",
  "identities": [
    {
      "identity_id": "<uuid>",
      "identity_name": "Acme Manufacturing Feed",
      "identity_type": "feed",
      "role": null,
      "credential_id": "<uuid>",
      "key_id": "<uuid>",
      "expires_at": "2027-12-16T00:00:00Z",
      "api_key": "synq_<uuid>.<43-char-secret>"
    },
    {
      "identity_id": "<uuid>",
      "identity_name": "Acme Manufacturing Operations",
      "identity_type": "reader",
      "role": "operations",
      "credential_id": "<uuid>",
      "key_id": "<uuid>",
      "expires_at": "2027-12-16T00:00:00Z",
      "api_key": "synq_<uuid>.<43-char-secret>"
    },
    {
      "identity_id": "<uuid>",
      "identity_name": "Acme Manufacturing Finance",
      "identity_type": "reader",
      "role": "finance",
      "credential_id": "<uuid>",
      "key_id": "<uuid>",
      "expires_at": "2027-12-16T00:00:00Z",
      "api_key": "synq_<uuid>.<43-char-secret>"
    }
  ]
}
```

Status codes:

| Status | Meaning |
| --- | --- |
| `201` | Company, three identities, and three one-time credentials created. |
| `401` | Missing/wrong platform admin key or company key used. |
| `400` | Server-policy/credential expiration error in the service, e.g. `non_expiring=true` while server opt-in is disabled, or an expiration that becomes invalid before persistence. |
| `409` | Company slug already exists; no rows changed, no credentials rotated. |
| `422` | Malformed body, invalid slug/name, unknown/privilege fields, naive/past `credential_expires_at`, conflicting `non_expiring` + expiration. |
| `503` | `PLATFORM_ADMIN_API_KEY` (or HMAC secret) is not configured, or expected PostgreSQL availability failure during provisioning (generic `Service temporarily unavailable.`); no rows changed. |

## Credential expiration, rotation, and revocation

`app/services/credential_service.py` provides the lifecycle operations.

### Expiration

- New credentials expire by default at `now + CREDENTIAL_DEFAULT_TTL_DAYS`
  (default 365 days).
- Callers may request an explicit UTC-aware future `expires_at`; naive, past,
  or equal-to-now values are rejected. Stored timestamps are normalized to UTC.
- Non-expiring credentials (`expires_at IS NULL`) require **both** server
  configuration `CREDENTIAL_ALLOW_NON_EXPIRING=true` and explicit request
  `non_expiring=true`. They cannot be combined with an explicit `expires_at`.
- Requests never silently extend an existing expiration; each newly issued
  credential gets its own expiration.
- Authentication rejects expired credentials (`expires_at <= now`), independent
  of revocation. Revocation is independent of expiration.

### Rotation (`rotate_credential`)

Both modes run in one transaction; the new credential is issued and flushed
before the previous credential is modified, so any failure rolls back both.
The rotation result returns the new plaintext key once and only safe metadata
for the previous credential (never its plaintext or hash).

| Mode | Behavior |
| --- | --- |
| `grace` (default; `CREDENTIAL_ROTATION_GRACE_MINUTES=15`) | Generate Key B; keep Key A valid during grace by setting Key A `expires_at = min(existing_expires_at, now + grace_deadline)` (or exactly the grace deadline if Key A had no expiration). An already-earlier expiration is never extended. After the deadline Key A fails authentication; Key B remains active. |
| `manual` | Generate Key B and leave Key A completely untouched (still active) until an operator explicitly revokes it or it expires. |

- `rotate_credential` targets the identity's most recent active credential
  (not revoked and `expires_at > now`); if none exists it raises
  `NoActiveCredentialError` without changing rows.
- Explicit expiration or non-expiring policy applies to the new credential;
  invalid options fail before any change.
- Grace rotation never revokes Key A early; it only caps/keeps its expiration.

### Revocation and metadata

- `revoke_credential(credential_id)` sets `revoked_at` and is idempotent
  (a second call preserves the original timestamp). Revoked keys fail
  authentication immediately.
- `list_credentials(identity_id)` and `inspect_company(company_slug|company_id)`
  return metadata only (`credential_id`, `key_id`, timestamps) with no plaintext
  or hash fields. Multiple active credentials can exist during manual rotation,
  and any operator can revoke either one explicitly.

## Administrative CLI

`python -m app.cli.credentials` uses the same settings, session factory,
provisioning service, and credential service as the API. New API keys are
printed once under a `SENSITIVE` banner; inspection/listing/revocation commands
never print keys or hashes.

```powershell
# Provision a company + identities + initial credentials
.\.venv\Scripts\python.exe -m app.cli.credentials provision `
  --name "Acme Manufacturing" --slug acme-manufacturing

# Custom identity names and optional expiration/non-expiring policy
.\.venv\Scripts\python.exe -m app.cli.credentials provision `
  --name "Acme Manufacturing" --slug acme-manufacturing `
  --feed-identity-name "Ingest Gateway" `
  --operations-identity-name "Operations Team" `
  --finance-identity-name "Finance Team" `
  --expires-at "2027-06-01T00:00:00Z"

# Rotate the identity's latest active credential (grace is default; 15m)
.\.venv\Scripts\python.exe -m app.cli.credentials rotate `
  --identity-id <identity-uuid> --mode grace --grace-minutes 15

# Manual rotation: old key stays active until explicitly revoked
.\.venv\Scripts\python.exe -m app.cli.credentials rotate `
  --identity-id <identity-uuid> --mode manual

# Revoke a specific credential immediately (idempotent)
.\.venv\Scripts\python.exe -m app.cli.credentials revoke `
  --credential-id <credential-uuid>

# Inspect company, identity, and credential metadata (no secrets)
.\.venv\Scripts\python.exe -m app.cli.credentials inspect `
  --company-slug acme-manufacturing
# or: inspect --company-id <company-uuid>

# List credential metadata for one identity (no secrets)
.\.venv\Scripts\python.exe -m app.cli.credentials list-credentials `
  --identity-id <identity-uuid>
```

CLI exit code is `0` on success and `1` on expected validation, conflict, or
not-found errors printed to stderr without secret material. Unexpected database
errors also exit `1` with a generic message containing only the SQLAlchemy
exception class; bind parameters and exception details are never printed. The
shared engine sets `hide_parameters=True`, so values such as credential hashes
are also omitted from database error messages and server logs.

## Seed data (`scripts/seed_data.py`)

The dedicated Stage 2 seed script is separate from the Stage 1 bootstrap and
uses the shared provisioning service:

```powershell
.\.venv\Scripts\python.exe -m scripts.seed_data
```

- **Environment-restricted:** allowed only when `APP_ENV` (case-insensitive,
  trimmed) is `development`, `local`, `test`, or `testing`. Production,
  staging, typos, and empty values fail closed with exit code `1` before any
  database work. Nothing auto-seeds production.
- **Deterministic records:** one company `Synq Demo` (slug `synq-demo`) with
  identities `Synq Demo Feed` (`feed`, `role=NULL`),
  `Synq Demo Operations` (`reader`, `operations`), and `Synq Demo Finance`
  (`reader`, `finance`), each with one initial credential.
- **First run:** provisions the company atomically, verifies company and
  identity types/roles and active credentials, and prints the three new keys
  once under a `SENSITIVE` banner. Stored values are HMAC hashes, never
  plaintext.
- **Repeated runs:** verify the existing company/identities/active credentials
  and create no rows, no extra credentials, no rotations, and no keys to print.
  Existing credentials (even expired or revoked) are never modified or
  replaced; existing keys cannot be recovered or redisplayed.
- **Verification failure:** if expected identities are missing/inactive or an
  identity has no active credential, the script fails with an actionable error
  and makes no changes (it never silently rotates to "fix" data).
- The Stage 1 `scripts/bootstrap.py` remains for the Alder/Birch demo data and
  now uses the same shared credential generator (dot-format keys).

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
- `Dockerfile` builds the FastAPI service image (Python 3.11.9-slim, non-root
  user `synq` uid 10001, dependencies installed from pinned
  `requirements.txt`). Its default `CMD` starts Uvicorn for `app.main:app` on
  `0.0.0.0:${PORT:-8000}`; `PORT` defaults to `8000` and can be overridden at
  runtime. Database migrations (`alembic upgrade head`) and
  `python -m scripts.db_healthcheck` remain separate one-off commands. Compose
  still defines only the PostgreSQL service; local application container runs
  use `docker run` with a runtime environment file and a reachable PostgreSQL
  network host. See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

## Stage 1 bootstrap script (`scripts/bootstrap.py`)

The original Stage 1 `python -m scripts.bootstrap` remains available for local
development and the Stage 1 tests. It runs in a single transaction and writes
Alder/Birch demo records:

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
  each identity row before checking for credentials, so concurrent runs cannot
  both issue a credential for the same identity.
- Fails fast with an actionable message if migrations have not been applied or
  if `CREDENTIAL_HMAC_SECRET` is missing/short.
- If any step fails, the transaction rolls back; newly issued keys from the
  failed run are not valid.

Credential format and storage (shared with Stage 2):

- Key format: `synq_<uuid key_id>.<url-safe random secret>` (32 random bytes
  encoded with `secrets.token_urlsafe`, 43 chars).
- Stored hash: raw 32-byte `HMAC-SHA256(key=CREDENTIAL_HMAC_SECRET,
  message=full_api_key)` in `api_credentials.credential_hash` (`bytea`), with
  a DB CHECK requiring exactly 32 bytes.
- Newly issued keys are printed **once** under an explicit `SENSITIVE` banner.
  They are never written to the database, files, or logs by this repository and
  cannot be recovered from the stored hash. Credential dataclasses/result
  objects suppress keys from `repr`.
- If the one-time output is lost, reset the disposable development volume
  (`docker compose down -v`) or provision/rotate a new credential; there is no
  recovery path.
- Stage 2 authentication verifies these keys with constant-time comparisons.
  Any credentials created before Stage 2 with the legacy
  `synq_<key_id>_<secret>` underscore format do not parse under the Stage 2
  format; provision new Stage 2 credentials for a local database that predates
  Stage 2 rather than expecting those old keys to authenticate.

## Health check script and HTTP health endpoints

The CLI script and the HTTP probes are **different operations**:

```powershell
.\.venv\Scripts\python.exe -m scripts.db_healthcheck                  # connectivity + status
.\.venv\Scripts\python.exe -m scripts.db_healthcheck --wait 30        # retry up to 30s
.\.venv\Scripts\python.exe -m scripts.db_healthcheck --require-schema # non-zero if incomplete
```

It performs read-only queries: current database, server version, presence of
the six required tables, and the Alembic revision. It never prints the database
URL or password. Exit code is non-zero on connection failure, or on missing
schema when `--require-schema` is set. `--interval SECONDS` controls the retry
delay (default 0.5s). In the image it is invoked explicitly, e.g.
`docker run --rm --env-file <env> --entrypoint python synq-fde-app:local -m scripts.db_healthcheck --wait 30 --require-schema`;
it is **not** the container's default startup command.

The FastAPI process exposes two unauthenticated HTTP probes:

- `GET /health/live` — process liveness only; never queries PostgreSQL or any
  external service. Always returns `200 {"status":"alive"}` while the process
  is serving, including during a database outage.
- `GET /health/ready` — runs read-only `SELECT 1` through SQLAlchemy/psycopg.
  Returns `200 {"status":"ready","database":"available"}` when PostgreSQL is
  reachable, or `503 {"status":"not_ready","database":"unavailable"}` when it
  is not. Responses never include database hostnames, credentials, SQL, or
  exception details; failures emit a sanitized log record with a request ID.

Public `/openapi.json` stays static and returns `200` during an outage, so it
is not a readiness probe. These endpoints add no schema change; the sole
Alembic head remains `0001_initial_schema`.

## Stage 5 acceptance and deployment verification

Stage 5 adds verification only:

- `tests/acceptance/` — **14 real-HTTP acceptance tests** that spawn the actual
  FastAPI app in a real Uvicorn subprocess against a dedicated disposable
  `synq_test_*` PostgreSQL database (created and migrated with Alembic), use
  real HTTP connections, and never use SQLite or route mocks. Coverage includes:
  - OpenAPI `0.4.0`, anonymous/bad-token generic `401`, admin key separation,
    provisioning of `Acceptance Company A`/`acceptance-company-a` and
    `Acceptance Company B`/`acceptance-company-b`, hash-only storage, identity
    ownership, atomic provisioning rollback, duplicate slug `409`, expired,
    revoked, and inactive credential rejection, and the feed/reader permission
    matrix
  - ingestion workflows, idempotent `retry`, same-event payload conflicts,
    duplicate revision content vs same-revision conflicts, stale/higher
    revision ordering, withdrawal tombstones, restoration, and stale-after-withdraw
    behavior
  - answer outcomes (`answered`, `insufficient_evidence`,
    `conflicting_evidence`), role visibility, company isolation with shared
    external document IDs, citation ordering/completeness, exact full-line
    payment-term extraction rules (including int32 bounds), and sanitized `422`
    validation errors
  - real concurrency with controlled PostgreSQL advisory-lock barriers:
    concurrent provisioning of the same slug, simultaneous identical/conflicting
    events and revisions, document row-lock serialization with an unrelated
    document progressing concurrently, out-of-order revision races, and
    withdrawal/upsert races; each test also runs read-only database integrity
    checks over the acceptance database.
- Containerized staging verification and the local deployment procedure are
  documented in [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md). Stage 5 local
  containerized staging verification passed (image build/contents, migration
  upgrade/downgrade/upgrade + `alembic check`, real HTTP smoke, app/DB
  persistence, DB outage/recovery, fail-closed config, security/log checks,
  integrity SQL, and modest load). Stage 5 originally ran the image with an
  explicit Uvicorn command because the default `CMD` was a one-shot health
  check; Stage 6A changed the default `CMD` to the Uvicorn service and re-verified
  default startup locally. Remote staging was not executed at Stage 5 (no
  deployment target, provider account, or credentials then); Stage 6C later
  added a staging-only deployment, documented in
  [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) and
  [`docs/FRONTEND_INTEGRATION.md`](docs/FRONTEND_INTEGRATION.md).

## Stage 6A deployment readiness and hardening

Stage 6A adds no schema change or migration; the sole Alembic head remains
`0001_initial_schema`. It provides:

- **Container startup:** `Dockerfile` defaults to
  `python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}` as
  non-root `synq` (uid `10001`), with `PORT` defaulting to `8000`. Migrations
  (`--entrypoint alembic ... upgrade head`) and the standalone CLI database
  health check (`--entrypoint python ... -m scripts.db_healthcheck ...`) are
  separate commands and are not run as container startup.
- **HTTP health probes:** unauthenticated `GET /health/live`
  (`200 {"status":"alive"}`, no DB/external dependency) and `GET /health/ready`
  (read-only `SELECT 1`; `200 {"status":"ready","database":"available"}` or
  `503 {"status":"not_ready","database":"unavailable"}` with no internal
  details). Both are in `/openapi.json` under version `0.4.0`.
- **Database outage behavior:** expected PostgreSQL availability failures
  (connection refused/timeout/invalidated, shutdown/crash, pool timeout, too
  many connections, connection-class SQLSTATEs) return sanitized HTTP `503`
  (`{"detail":"Service temporarily unavailable."}`) from protected routes
  (`POST /admin/companies`, `POST /events`, `POST /answers`), including when
  they occur during authentication/session work. Missing/invalid credentials
  that can be evaluated still return `401` (and wrong identity types `403`).
  Ordinary SQL/constraint/programming errors and unexpected exceptions are not
  converted to `503`; existing route-level `500` contracts remain, and
  unexpected errors remain distinguishable. `GET /health/live` stays `200`;
  `GET /health/ready` returns the `503` readiness body. No application restart
  is required after PostgreSQL recovers (`pool_pre_ping=True`).
- **Sanitized logging:** each HTTP response carries a generated `X-Request-ID`.
  Expected outage failures log structured context (`error_category`,
  `error_type`, HTTP method, path, request ID) without raw database exception
  messages, tracebacks, SQL, bound parameters, request payloads, `Authorization`
  headers, API keys, passwords, connection strings, or internal DB hostnames.
  Unexpected database errors log only their class name plus the same context;
  existing safe route error messages (`Answer processing failure (...)`,
  `Answer database failure (...)`, etc.) remain unchanged.
- **Verification and documentation:** real-PostgreSQL tests cover health
  success/outage/sanitization, protected-route `503` vs `401` vs `500` vs
  success, logging redaction, and Docker image build/default Uvicorn
  startup/`0.0.0.0`/non-root/custom `PORT`/standalone CLI healthcheck.
  [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) documents image build, startup,
  required env vars, PostgreSQL connectivity, migration command, CLI health
  check vs HTTP probes, outage/recovery behavior, and local container commands.
  Remote deployment (Stage 6B) was not authorized, implemented, or executed.
  Stage 6C later added a staging-only deployment on Railway/Neon with optional
  CORS configuration; production remains untouched.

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
.\.venv\Scripts\python.exe -m pytest -m acceptance -q
```

Stage 4–6A focused suites:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_stage4_payment_terms.py tests\unit\test_stage4_answer_schemas.py -q
.\.venv\Scripts\python.exe -m pytest tests\integration\test_stage4_answers.py -q
.\.venv\Scripts\python.exe -m pytest tests\concurrency\test_stage4_answer_snapshots.py -q
.\.venv\Scripts\python.exe -m pytest tests\unit\test_stage6a_database_errors.py tests\unit\test_stage6a_observability.py tests\integration\test_stage6a_health_and_outage.py -q
.\.venv\Scripts\python.exe -m pytest tests\acceptance -q
```

The acceptance suite includes Stage 6A Docker verification that builds the
local image, starts the default Uvicorn command as non-root with a custom
`PORT`, and runs the standalone CLI health check; it requires a working Docker
Engine in addition to the PostgreSQL prerequisites above.

Last full local run against real PostgreSQL 16.4 (Stages 1 + 2 + 3 + 4 + Stage 5
acceptance + Stage 6A health/outage/Docker verification): **605 passed** in a
fresh run (0 failed, 0 skipped, 0 deselected in the full run):

| Suite | Tests | Focus |
| --- | --- | --- |
| `tests/unit` | 310 | Settings/URL validation and secret guards, credential format/HMAC derivation, bearer extraction, Stage 2 schema/expiry policy, constant-time helpers, ORM `validate()` and `before_flush` behaviour, Stage 3 event schema strictness/normalization/response contract, Stage 4 exact payment-term extraction (including int32 bounds), strict answer request/response/citation invariants, service input guards, and OpenAPI shape; plus Stage 6A database-availability classifier coverage (connection/capacity vs SQL/constraint/programming errors) and request-context/log-sanitization helpers (no headers, query strings, secrets, connection strings, hostnames, or exception text) |
| `tests/integration` | 260 | All Stage 1 DB/migration/constraint/bootstrap/healthcheck suites, Stage 2 real-PostgreSQL authentication, permission matrix, platform-admin protection, provisioning API/rollback/duplicates/CLI sharing, expiration/grace/manual rotation/revocation, CLI lifecycle/output security, seed idempotency/environment restrictions, and two-company isolation; Stage 3 `POST /events` end-to-end ingestion, idempotent retries (key order and omitted vs explicit-null withdrawal fields), revision ordering/duplicate/conflict/rollback, withdrawal tombstones and restoration, stale-after-withdraw, auth and company isolation, injected-failure atomic rollback at document/revision/pointer/finalization steps, sanitized errors, and OpenAPI; Stage 4 `POST /answers` basics, exact/case-insensitive/trimmed supplier matching including SQL `LOWER(BTRIM(supplier))`, company scoping, principal-only tenancy/role, latest-revision replacement, withdrawal/restoration, visibility rules, inaccessible-latest no-fallback, exact full-line extraction and int32 boundary, answered/insufficient/conflicting resolution (including within one document), citation identity/order/completeness/isolation, reader auth/credential lifecycle/feed 403/sanitized 422/500, and OpenAPI; plus Stage 6A real-PostgreSQL health success and outage responses, protected-route `503` vs `401`/success behavior, sanitized logging without credentials/URLs/hostnames/tracebacks, and non-availability SQL/unexpected errors remaining `500` |
| `tests/concurrency` | 18 | Concurrent document creation (`ON CONFLICT` convergence and plain unique-violation loser), concurrent event reservation with observed lock wait, commit winner vs rollback-then-winner, `SELECT ... FOR UPDATE` blocking and `FOR UPDATE NOWAIT` (`55P03`) under commit/rollback; Stage 3 real-service races: concurrent initial document creation converging on one document, concurrent higher revisions keeping the pointer monotonic, identical event race yielding one `applied` + one `retry`, same-event different-payload race yielding one winner + one `409`, same-revision different-content race yielding one winner + rolled-back loser, same-revision identical-content race yielding `applied` + `duplicate_revision`, observed wait on the document row lock, and non-blocking ingestion for a different document while another is locked; plus Stage 4 snapshot tests: uncommitted newer revision (commit and rollback), no partial multi-document state, and a real Stage 3 ingestion paused mid-transaction while answers consistently read the prior snapshot then the committed revision |
| `tests/acceptance` | 17 | Stage 5 real Uvicorn + real HTTP + dedicated disposable PostgreSQL: provisioning/auth/credential lifecycle, ingestion/idempotency/conflicts, withdrawals/restoration, answer outcomes/citations/extraction/isolation, controlled advisory-lock concurrency races, and read-only database integrity assertions; plus Stage 6A real-HTTP health endpoint acceptance and Docker image build/default Uvicorn startup (`0.0.0.0`, custom `PORT`, non-root uid `10001`), outage `503` without secret leakage in responses/logs, and standalone CLI database health check |

Stages 1–4 remain **576 passed** (304 unit, 254 integration, 18 concurrency);
Stage 5 added 14 acceptance tests for **590 total**; Stage 6A added 15 tests
(6 unit, 6 integration, 3 acceptance) for **605 total**. Stage 3 added 124 tests
(71 unit, 45 integration, 8 concurrency). Stage 4 added 165 tests (110 unit, 52
integration, 3 concurrency). All pre-existing Stage 1/2/3/4/5 tests continue to
pass alongside the Stage 6A tests. The acceptance suite uses its own dedicated
session-scoped disposable `synq_test_*` database and real Uvicorn subprocess;
Stages 2, 3, and 4 test-only probe routes remain distinct from the production
`/events` and `/answers` routes. Stage 1–6A tests require no additional
migration; the sole Alembic head remains `0001_initial_schema`.

Notable database-level cases verified with Core SQL (bypassing ORM
validation): cross-company document references in events are rejected with
`23503`, a latest-revision pointer to another document's revision is rejected
with `23503`, deleting a pointed-to withdrawal is blocked, reader with NULL
role is rejected (three-valued-logic-safe CHECK), every `upsert`/`withdraw`
field combination is checked, deferred trigger rejects committed `processing`
rows (with or without document) with `23514`, and reverting a finalized row to
`processing` cannot commit.

## Stage 3 event ingestion API (`POST /events`)

Stage 3 implements the authenticated event-ingestion path in three layers:

- `app/api/routes/events.py` — thin `POST /events` route using
  `require_feed_identity`, mapping expected failures to safe HTTP errors.
- `app/schemas/events.py` — strict Pydantic request model and four-field
  response model.
- `app/services/event_ingestion_service.py` — one READ COMMITTED transaction
  per event covering reservation, document creation/locking, revision
  classification/insertion, pointer update, and ledger finalization.

No Stage 3 migration was added; the endpoint uses the existing Stage 1 tables
and constraints unchanged.

### Authentication and tenancy

- Authenticate with `Authorization: Bearer <feed_api_key>`.
- Only a `feed` identity (`identity_type = "feed"`, `role IS NULL`) may ingest.
  A valid `reader` credential (`operations` or `finance`) receives
  `403 {"detail": "Insufficient permissions."}`.
- Missing, malformed, unknown, wrong-secret, expired, revoked, or inactive
  credentials follow Stage 2 behavior: `401 {"detail": "Authentication failed."}`
  with `WWW-Authenticate: Bearer`, without revealing which condition failed.
- **Company identity comes exclusively from the authenticated principal**
  (`principal.company_id`). A `company_id` field in the JSON body is rejected
  as an unexpected field (`422`); query parameters such as `?company_id=...` are
  ignored. There is no request field that can select another company.

### Request examples

Upsert (create revision 2 of a document):

```http
POST /events HTTP/1.1
Host: localhost:8000
Authorization: Bearer synq_<key-id>.<secret>
Content-Type: application/json

{
  "event_id": "evt-0001",
  "document_id": "DOC-101",
  "revision": 2,
  "operation": "upsert",
  "supplier": "Kite Bearings",
  "visibility": "finance",
  "excerpt": "Payment terms: net 45 days."
}
```

Response (`200 OK`):

```json
{
  "event_id": "evt-0001",
  "document_id": "DOC-101",
  "revision": 2,
  "status": "applied"
}
```

Withdrawal (revision 3 becomes a tombstone; upsert-only fields are omitted or
may be explicitly `null`):

```http
POST /events HTTP/1.1
Host: localhost:8000
Authorization: Bearer synq_<key-id>.<secret>
Content-Type: application/json

{
  "event_id": "evt-0002",
  "document_id": "DOC-101",
  "revision": 3,
  "operation": "withdraw"
}
```

Response (`200 OK`):

```json
{
  "event_id": "evt-0002",
  "document_id": "DOC-101",
  "revision": 3,
  "status": "applied"
}
```

Every handled (`200`) response contains exactly `event_id`, `document_id`,
`revision`, and `status`. Error responses are JSON objects with a `detail` key.

### Request validation

Validation runs before any write; invalid requests return `422` and mutate
nothing.

| Field | Upsert | Withdraw |
| --- | --- | --- |
| `event_id` | Required non-empty string (whitespace trimmed, max 255 characters) | Same |
| `document_id` | Required non-empty string (whitespace trimmed, max 255 characters) | Same |
| `revision` | Required strict positive integer (`1..2147483647`); booleans, strings, floats, and `null` are rejected | Same |
| `operation` | `"upsert"` | `"withdraw"` |
| `supplier` | Required non-empty string (whitespace trimmed, max 255 characters) | Must be absent or `null` |
| `visibility` | Required, exactly `"operations"` or `"finance"` | Must be absent or `null` |
| `excerpt` | Required non-empty string (whitespace trimmed) | Must be absent or `null` |

Unexpected fields—including `company_id` and privilege flags—are rejected
(`extra="forbid"`). Withdrawals carrying non-null `supplier`, `visibility`, or
`excerpt` are rejected. Upserts missing or nulling any business field are
rejected. Validation errors are structured as
`{"detail": [{"type": ..., "loc": [...], "msg": ...}]}`; the application's
validation handler strips FastAPI's default echoed `input` values and Pydantic
documentation URLs.

### Response statuses and 409 conflicts

| HTTP | `status` / body | Meaning |
| --- | --- | --- |
| `200` | `applied` | New revision inserted and, because it is newer than the current pointer (or first), `documents.latest_revision_id` advanced to it. |
| `200` | `stale` | Revision number is lower than the document's current latest revision and unseen before; it is stored in history for lineage with event status `stale`, but the pointer does not move. |
| `200` | `duplicate_revision` | The exact revision number already exists with identical content (`operation`, `supplier`, `visibility`, `excerpt`). The new event is finalized as `duplicate_revision`; no revision or pointer changes. |
| `200` | `retry` | Same `(company_id, event_id)` was already finalized with the same normalized payload. Nothing is reprocessed or mutated. |
| `409` | Event conflict | Same `event_id` exists in this company with a different normalized payload. The new reservation is rolled back; the original event and all data stay unchanged. |
| `409` | Revision conflict | The revision number already exists for this document with different content (including upsert vs withdraw). The new event reservation is rolled back; neither revision history nor pointer changes. |
| `422` | Validation error | Strict schema violation; nothing written. |
| `401` / `403` | Authentication / permission error | Generic Stage 2 errors; nothing written. |
| `503` | Database unavailable | Expected PostgreSQL availability failure (connection refused/timeout/lost, shutdown/restart, pool exhaustion); generic `{"detail": "Service temporarily unavailable."}`, nothing committed. |
| `500` | Processing failure | Non-availability database or consistency failure; the whole transaction rolls back and `{"detail": "Event processing failed."}` is returned. |

**Conflict precedence:** an already-existing revision is checked by content
**before** staleness. Therefore an incoming lower revision that matches an
existing revision returns `duplicate_revision`, and one that differs from an
existing revision returns `409`—it is never misclassified as `stale`. Only a
revision number not present in history is classified as `stale` when lower than
the current pointer.

`409` bodies use fixed safe messages:

```json
{"detail": "Event ID conflicts with a previously accepted event."}
```

```json
{"detail": "Revision 3 conflicts with an existing revision."}
```

They never contain SQL, URLs, hashes, stack traces, request payload values, or
cross-company data. A conflicting revision never overwrites an existing
revision, and a conflicting event never mutates the original event.

### Idempotency and payload normalization

- The `(company_id, event_id)` unique constraint scopes idempotency per company;
  two companies may independently use the same `event_id` and `document_id`.
- A new event is reserved with
  `INSERT ... ON CONFLICT (company_id, event_id) DO NOTHING RETURNING id` with
  `document_id = NULL` and temporary `status = "processing"`. A concurrent
  reservation of the same event waits on the unique index until the winner
  commits or rolls back. If the winner commits, the loser reads the finalized
  event; if the winner rolls back, the waiter becomes the winner.
- The stored JSONB payload contains the normalized `event_id`, `document_id`,
  `revision`, `operation`, `supplier`, `visibility`, and `excerpt`. JSON object
  key order is irrelevant to equality. Withdrawal fields omitted or explicitly
  `null` both normalize to `null`, so those forms are the same payload for retry
  detection.
- Same event ID + same normalized payload → `200` with `status: "retry"`,
  without creating a document/revision or changing the pointer. The response
  keeps the same four fields; it does not expose or alter the original event's
  stored terminal outcome (`applied`, `stale`, or `duplicate_revision`), which
  remains visible in the event ledger.
- Same event ID + different normalized payload → `409`; the original event is
  never modified.
- Temporary `processing` state is never committed: finalization sets a terminal
  status and a non-NULL `document_id` in the same transaction, and the Stage 1
  deferred trigger independently rejects committing a `processing` row.

### Revision ordering, withdrawals, and restoration

While holding the document's row lock:

1. If `(document_id, revision)` already exists, compare all business fields.
   Identical → `duplicate_revision`; different → `409`.
2. Otherwise compare the incoming revision with the current latest revision:
   - no current revision yet → `applied` (the first revision need not be `1`);
   - incoming revision greater than current → `applied`;
   - incoming revision lower than current → `stale`;
   - equal to current with no matching history row → consistency error (`500`,
     rolled back) rather than silent overwrite.
3. Insert the immutable `document_revisions` row for every handled new revision
   (including stale ones), and advance `documents.latest_revision_id` only for
   `applied` events. The pointer never moves backwards; stale, duplicate, and
   retry outcomes never move it.
4. Finalize the event row's terminal status and non-NULL `document_id` in the
   same transaction.

**Withdrawals** are ordinary revisions with `operation = "withdraw"` and `NULL`
`supplier`, `visibility`, and `excerpt`—tombstones, not deletes:

- A withdrawal newer than the current pointer is `applied` and becomes the
  latest revision.
- A newer upsert after a withdrawal is `applied` and **restores** the document
  by advancing the pointer to the new upsert revision while keeping the prior
  withdrawal in history.
- A stale upsert arriving after a withdrawal is stored with event status
  `stale` but never moves the pointer or restores the document.
- A stale withdrawal is likewise stored as `stale` without moving the pointer.
- Events, documents, and revisions are never deleted; history is append-only.

### Transaction and concurrency design

Each `POST /events` call runs in exactly one `READ COMMITTED` transaction opened
by the service via `session.begin()`. Authentication has already committed its
last-used bookkeeping, so the request session is clean when the endpoint
starts. No `SERIALIZABLE` isolation, Redis, distributed lock, queue, or global
lock is used.

Per-event flow:

1. **Validate and normalize** the payload (and the authenticity/company identity
   before the service is called) before taking locks.
2. **Reserve the event** with
   `INSERT INTO ingestion_events (..., document_id = NULL, status = 'processing')
   ... ON CONFLICT (company_id, event_id) DO NOTHING RETURNING id`.
   - Winner: owns an uncommitted reservation that must be finalized before
     commit. If the transaction rolls back, the reservation disappears and a
     waiting retry becomes the winner.
   - Loser: once the winner commits, reads the existing finalized event and
     returns `retry` (same payload) or `409` (different payload) without
     mutation.
3. **Create or select the document** with
   `INSERT INTO documents (company_id, external_document_id, ...) ...
   ON CONFLICT (company_id, external_document_id) DO NOTHING RETURNING id`,
   falling back to `SELECT` when no row was returned. Simultaneous first
   events for one document converge on one document row.
4. **Lock that single document row** with
   `SELECT ... FROM documents WHERE company_id = :company_id AND
   external_document_id = :external_id FOR UPDATE`. Concurrent events for the
   same document queue behind this lock; events for other documents never wait
   on it.
5. **Inspect/insert the revision** and classify the outcome as described above.
6. **Advance the pointer** only for `applied` (flushed before finalization).
7. **Finalize the event** with a terminal status and non-NULL `document_id`.
8. **Commit atomically.** Any error or conflict rolls back the reservation,
   document creation, revision insertion, pointer update, and finalization
   together. A crash can never leave a committed `processing` event; the
   deferred trigger enforces the invariant independently.

**Lock ordering and deadlock avoidance:** the consistent order is (1) event
reservation, (2) document create-or-select, (3) that one document row lock.
No transaction ever locks a second document or waits on an event after locking
a document. Deadlocks are not expected in this flow, so no application-level
retry loop is required; PostgreSQL's unique-index waits and per-document row
locks provide the serialization.

**Why these primitives:**

- **Unique constraints** (`(company_id, event_id)`,
  `(company_id, external_document_id)`, `(document_id, revision)`) are the
  database-authoritative race arbiters. Using `INSERT ... ON CONFLICT DO
  NOTHING` makes check-and-insert atomic under real concurrency, whereas a
  preceding `SELECT` would let two transactions both believe they won. They
  also enforce tenant scoping and prevent duplicate event/doc/revision rows even
  if application code is bypassed.
- **The document row lock** (`SELECT ... FOR UPDATE`) protects a read-modify-write
  across rows: the revision-history check, revision insertion, and
  `latest_revision_id` pointer update must be one serialized critical section
  per document. Locking at document granularity keeps unrelated documents
  concurrent and avoids a global bottleneck, while avoiding the abort/retry
  behavior of `SERIALIZABLE`. PostgreSQL cannot express "pointer references the
  highest revision" as a static constraint, so the lock plus transactional rule
  is what makes pointer updates monotonic.
- **Composite foreign keys and CHECKs** from Stage 1 guarantee events and
  revisions cannot reference another company's document and that each
  operation's field shape is valid at the database level.

### Error handling

- `401` and `403` reuse the generic Stage 2 messages above.
- `409` conflict messages are fixed strings containing only the conflicting
  revision number when applicable—never payload content, SQL, URLs, hashes, or
  cross-company data.
- `422` responses are sanitized field error objects without echoed input values
  or Pydantic documentation links.
- Expected database availability failures return `503 {"detail": "Service
  temporarily unavailable."}` with a controlled `database_failure` log record
  (category, exception class, method, path, request ID) and no raw exception
  text. Other database and consistency failures return
  `500 {"detail": "Event processing failed."}` after rollback. The route logs
  only a generic message, exception class name, and request context; SQL
  statements, bound parameters, payloads, connection details, credentials, and
  traces are never logged or returned. SQLAlchemy engines also use
  `hide_parameters=True` for exception rendering.
- An event whose request failed after rollback can be retried safely; an event
  that committed but whose response was lost returns `retry` on resend without
  reprocessing.

## Stage 4 answer API (`POST /answers`)

Stage 4 implements the read-only supplier answer endpoint in four focused
layers:

- `app/api/routes/answers.py` — thin `POST /answers` route using
  `require_reader_identity`, mapping expected failures to safe HTTP errors.
- `app/schemas/answers.py` — strict two-field request model, three-field
  response model, citation model, and status/citation invariant validation.
- `app/services/answer_service.py` — company/role-scoped latest-revision lookup
  and deterministic resolution.
- `app/services/payment_term_extractor.py` — exact full-line payment-term
  extraction with safe PostgreSQL integer bounds.

No Stage 4 migration was added. The endpoint reads the existing `documents` and
`document_revisions` tables through `documents.latest_revision_id` and uses the
existing `idx_revisions_supplier_normalized` expression index. The API/OpenAPI
version is `0.4.0`.

### Authentication, authorization, and tenancy

- Authenticate with `Authorization: Bearer <reader_api_key>`.
- Only active `reader` identities with role `operations` or `finance` may call
  the endpoint. A valid `feed` credential receives
  `403 {"detail": "Insufficient permissions."}`.
- Missing, malformed, unknown, wrong-secret, expired, revoked, or inactive
  credentials follow Stage 2 behavior: `401 {"detail": "Authentication failed."}`
  with `WWW-Authenticate: Bearer`, without revealing which check failed or
  echoing credentials.
- **Company and role come exclusively from the authenticated principal**
  (`principal.company_id` and `principal.role`). A `company_id` or `role` field
  in the JSON body is rejected as an unexpected field (`422`); query parameters
  such as `?company_id=...` or `?role=...` are ignored.

### Request contract and examples

The request body must be a JSON object containing exactly two required,
non-empty strings: `supplier` and `question`. Surrounding whitespace is trimmed;
wrong types, blank/whitespace-only values, malformed JSON, non-object bodies,
missing fields, and unexpected fields return `422`.

The only supported question is `What are the payment terms?`, matched
case-insensitively after trimming. Any other question returns `422`.

```http
POST /answers HTTP/1.1
Host: localhost:8000
Authorization: Bearer synq_<reader-key-id>.<secret>
Content-Type: application/json

{
  "supplier": "Kite Bearings",
  "question": "What are the payment terms?"
}
```

Answered response (`200`):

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

Insufficient evidence (`200`):

```json
{
  "status": "insufficient_evidence",
  "net_days": null,
  "citations": []
}
```

Conflicting evidence (`200`):

```json
{
  "status": "conflicting_evidence",
  "net_days": null,
  "citations": [
    {
      "document_id": "DOC-101",
      "revision": 2,
      "supplier": "Kite Bearings",
      "evidence": "Payment terms: net 30 days."
    },
    {
      "document_id": "DOC-205",
      "revision": 1,
      "supplier": "Kite Bearings",
      "evidence": "Payment terms: net 45 days."
    }
  ]
}
```

Every successful response has **exactly** the three keys `status`, `net_days`,
and `citations`; `net_days` is always present and serialized as `null` when not
answered. No internal IDs, principal fields, credentials, or debug metadata are
returned.

### Supplier matching and company scope

- The service normalizes the request with
  `normalized_supplier = supplier.strip().casefold()`.
- The SQL predicate is equivalent to
  `LOWER(BTRIM(document_revisions.supplier)) = normalized_supplier`, scoped to
  `documents.company_id = principal.company_id`.
- Matching is exact after trimming/case normalization: there is no fuzzy,
  substring, prefix, token, or similarity matching. `Kite` or `Bearings` does
  not match `Kite Bearings`, and internal whitespace differences do not match.
- The existing expression index on `lower(btrim(supplier))` supports this
  predicate; citations report the stored supplier value from the matched
  revision.

### Latest revision, withdrawal, and visibility

- Retrieval joins each company document to the revision referenced by
  `documents.latest_revision_id`. The latest revision is identified before
  withdrawal, visibility, operation, or supplier predicates are applied to that
  joined revision.
- Older revisions are never loaded as candidates. If the latest revision is
  withdrawn or outside the reader's visibility, the document is excluded; the
  answer never falls back to an older revision's content or citations.
- A latest `withdraw` revision excludes the document entirely. A higher-numbered
  `upsert` revision moves the pointer and restores the document with the new
  content.
- Visibility is enforced by the principal's role:
  - `operations` readers see only `operations` revisions.
  - `finance` readers see `operations` and `finance` revisions.
- Withdrawn, inaccessible, and historical revision content never affects
  `status`, `net_days`, conflict detection, citations, or errors.

### Evidence extraction

Each joined excerpt is split into lines and each line is trimmed. A line is
accepted only if it matches the exact full-line pattern:

```text
^Payment terms: net ([1-9][0-9]*) days\.$
```

Capitalization, wording, spacing, and the final period must match exactly;
prefix/suffix text and malformed lines are ignored. Every valid line is
extracted independently, including multiple valid lines in one excerpt.
Extracted values must be positive PostgreSQL `INTEGER` values
(`1..2147483647`); zero, leading-zero forms, negative values, non-decimal
digits, and overflow values are skipped safely.

### Deterministic resolution and statuses

| Status | `net_days` | `citations` | Condition |
| --- | --- | --- | --- |
| `answered` | positive integer | non-empty | At least one valid evidence line exists and every valid line agrees on one `net_days` value. |
| `insufficient_evidence` | `null` | `[]` | No matching document has a valid accepted evidence line. |
| `conflicting_evidence` | `null` | non-empty | Valid evidence lines contain at least two distinct `net_days` values, including conflicts within a single document. |

Resolution is purely deterministic: matching evidence values are returned as a
number, while conflicting values are returned as `conflicting_evidence` with
all evidence cited instead of guessing or prioritizing a document.

### Citations

Each valid extracted evidence line contributes one citation with

- `document_id`: the document's external ID (`documents.external_document_id`),
  never the internal UUID;
- `revision`: the latest revision number;
- `supplier`: the stored revision supplier; and
- `evidence`: the exact trimmed evidence line.

Citations are deterministic: ordered by external `document_id` ascending, then
by line order within the excerpt. Every valid evidence line is cited; no
withdrawn document, inaccessible revision, historical revision, or fabricated
ID can appear.

### Snapshot consistency and read-only query strategy

The service issues **one SQL `SELECT` statement** in `READ COMMITTED`: an inner
join from `documents` to `document_revisions` on
`documents.latest_revision_id = document_revisions.id`, with company, upsert,
normalized-supplier, and visibility predicates applied after the join and
deterministic ordering in SQL. There are no document row locks, `FOR UPDATE`
clauses, writes, or multi-statement read transactions; PostgreSQL's
single-statement `READ COMMITTED` snapshot provides one consistent view of all
documents/revisions for the answer. An uncommitted newer revision or an
in-progress Stage 3 ingestion transaction is not visible until commit, and a
multi-document ingestion transaction cannot produce a partial answer.

### Deterministic, not LLM-generated

Answers are generated only by the SQL retrieval, exact regex line extraction,
and deterministic resolution rules above. There is **no LLM, RAG pipeline,
embedding, vector search, Redis, external API, or generative text** in the
request path. No answer is guessed or synthesized: the response contains only
the resolved `status`, `net_days`, and verifiable citations, and identical
committed state with the same principal and request produces the same result.

### Errors and safe logging

- `401` and `403` follow the shared Stage 2 authentication/authorization
  conventions (`Authentication failed.` / `Insufficient permissions.`).
- `422` validation errors contain only sanitized `type`, `loc`, and `msg`
  entries; Pydantic documentation links and echoed input values are omitted.
- Database availability failures return `503 {"detail": "Service temporarily
  unavailable."}` and log a controlled `database_failure` record with category,
  exception class name, method, path, and request ID—no raw exception text or
  traceback. Other database failures return `500 {"detail": "Answer processing
  failed."}` and log only `Answer database failure (<ExceptionClassName>).`;
  unexpected failures return the same safe `500` and log only
  `Answer processing failure (<ExceptionClassName>).` SQL text, bound
  parameters, excerpt/supplier content, URLs, hashes, stack traces, credentials,
  and cross-company data are not returned or logged. The endpoint is read-only,
  so a failed request changes no data and can be retried safely.

## Out of scope / incomplete acceptance criteria

Stage 4 delivers the deterministic `POST /answers` endpoint on top of Stage 3's
ingestion and Stage 2 authentication. The following remain intentionally not
implemented and must not be presented as complete:

- Historical document/revision query APIs, event-ledger browsing APIs, and
  supplier search/listing APIs. Events and revisions are persisted and answers
  read the latest pointer, but no historical or search endpoints exist yet.
- LLM/RAG features, free-form answer generation, embeddings, vector search,
  Redis, queues/workers, and external model/API integrations.
- Frontend code or UI.
- Database-level enforcement that `latest_revision_id` is the highest revision
  number (documented limitation; maintained transactionally by Stage 3 under
  the per-document row lock).
- Request rate limiting, login lockout, audit logging, and alerting for
  credential misuse or admin actions.
- Admin account management or multi-key admin storage: `PLATFORM_ADMIN_API_KEY`
  is a single environment secret with no built-in rotation workflow. Rotating
  it requires updating the environment and restarting the process.
- Recovery or redisplay of existing plaintext API keys; lost keys must be
  rotated or revoked and replaced.
- Dual parsing of legacy Stage 1 underscore-format keys. Stage 2 accepts only
  `synq_<uuid>.<43-char-secret>`.
- Authentication on the Stage 1 `scripts/bootstrap.py`, `db_healthcheck.py`, or
  Alembic commands; they remain operator-local scripts (seed data is
  environment-restricted, bootstrap is manual and not auto-run).
- Remaining production deployment hardening: TLS/reverse proxy, secret manager,
  automated backups/PITR, monitoring/alerting/metrics endpoints, rate limiting,
  connection-pool sizing/tuning, centralized log aggregation, multi-worker/HA,
  and resource limits. Stage 6A implements only application-level HTTP probes,
  database-outage `503` mapping, and sanitized application error logging.
- Production deployment, production database changes, custom domains, CI image
  publish/deploy jobs, or any Stage 6B production work: **not executed**.
  Stage 6C adds a **staging-only** deployment on Railway/Neon
  (`https://synq-api-staging.up.railway.app`) documented in
  [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) and
  [`docs/FRONTEND_INTEGRATION.md`](docs/FRONTEND_INTEGRATION.md); production is
  not connected to it.
- Only the unauthenticated `GET /health/live` and `GET /health/ready` probes
  exist; there is no metrics, diagnostics, or broader `/health` API.
  `GET /health/live` checks process liveness only, `GET /health/ready` checks
  PostgreSQL with `SELECT 1`, and the separate `scripts.db_healthcheck` CLI
  remains the schema/Alembic-revision check. Public `/openapi.json` returning
  `200` does not prove database readiness.
- Git operations for the original Stages 4/5/6A delivery required explicit
  authorization. Stage 6C published only the `deployment/staging` branch to the
  `Devansh-react/Sync_AI` GitHub repository for the staging deploy; `main` and
  earlier stage branches were not modified.

## Troubleshooting

- **`POSTGRES_* must be set in .env`** — copy `.env.example` to `.env` and fill
  required values before `docker compose`.
- **`DATABASE_URL must use ... postgresql+psycopg://`** — update `DATABASE_URL`
  in `.env`; asyncpg/psycopg2 URLs are rejected.
- **Schema warning / missing tables** — run
  `.\.venv\Scripts\alembic.exe upgrade head`, then re-run the health check with
  `--require-schema`. No Stage 2, Stage 3, or Stage 4 migration is needed; the
  existing Stage 1 schema is already current.
- **Admin API returns `503 Platform administration is not configured`** — set
  `PLATFORM_ADMIN_API_KEY` to a value of at least 32 characters in `.env` and
  restart the process.
- **Admin API returns `401`** — check `X-Platform-Admin-Key` (preferred) or
  `Authorization: Bearer <PLATFORM_ADMIN_API_KEY>`. Company API keys are not
  accepted on admin routes.
- **Company API call returns generic `401 Authentication failed`** — the key
  may be missing/malformed, have an unknown key ID, wrong secret, expired,
  revoked, or belong to an inactive identity. `CREDENTIAL_HMAC_SECRET` must be
  the same secret used when the credential was issued. Deliberately generic
  responses do not reveal which condition failed.
- **`403 Insufficient permissions.`** — the credential is valid but the identity
  type/role is not allowed for that route (feeds are allowed only on
  `POST /events`; readers with role `operations` or `finance` are allowed only
  on `POST /answers`).
- **`POST /events` returns `409`** — either the `event_id` was already accepted
  for this company with a different normalized payload, or the document
  revision number already exists with different content. Nothing was changed;
  reconcile the payload or send a new event/revision. Resending an identical
  accepted event returns `200` with `status: "retry"`.
- **`POST /events` returns `422`** — the payload violated strict validation
  (boolean/zero/negative revision, blank string, invalid visibility, missing
  upsert fields, non-null withdrawal fields, or an unexpected field such as
  `company_id`). Inspect `detail[].loc`/`msg` and resend a corrected event;
  nothing was written.
- **`POST /events` returns `500 Event processing failed.`** — a database
  program/consistency failure rolled the transaction back; no event, revision,
  or pointer change committed. Retry is safe; server logs deliberately omit SQL,
  bound parameters, payloads, and connection details. Expected database
  availability failures return `503` instead (see below).
- **`POST /events` or `POST /answers` or `POST /admin/companies` returns `503
  Service temporarily unavailable.`** — expected PostgreSQL availability
  failure (connection refused/timeout/lost, server shutdown/restart, pool
  timeout, too many connections). `GET /health/live` should still return `200`
  while `GET /health/ready` returns `503 {"status":"not_ready","database":"unavailable"}`.
  Check PostgreSQL/network/`DATABASE_URL`; missing/invalid credentials still
  return `401` when authentication can be evaluated. After PostgreSQL recovers,
  requests succeed without restarting the application.
- **`GET /health/ready` returns `503`** — intentionally minimal body
  `{"status":"not_ready","database":"unavailable"}`; it does not expose
  hostnames, passwords, SQL, or exception text. Use
  `python -m scripts.db_healthcheck --wait 30 --require-schema` for a
  connectivity/schema diagnostic. `/openapi.json` is static/public and still
  returns `200` during a database outage; do not use it as a readiness probe.
- **`POST /answers` returns `422`** — the request violated strict validation
  (missing/blank/non-string `supplier` or `question`, non-object/invalid JSON,
  an unexpected field such as `company_id` or `role`, or an unsupported
  question). Inspect `detail[].loc`/`msg` and send exactly the supported
  question; nothing was changed.
- **`POST /answers` returns `500 Answer processing failed.`** — a database
  program or unexpected failure occurred during the read-only answer query. No
  data was changed and retry is safe; server logs contain only the safe failure
  message, exception class name, and controlled request context—never SQL,
  parameters, document content, credentials, connection details, or traces.
  Expected database availability failures return `503` instead.
- **`409 A company with this slug already exists.`** — choose a different slug.
  Provisioning never rotates or replaces credentials on a duplicate request;
  use the credential CLI to rotate/revoke explicitly.
- **`python -m scripts.seed_data` refuses to run** — `APP_ENV` must be one of
  `development`, `local`, `test`, `testing`. Production/staging are deliberately
  blocked before any database access.
- **Seed verification failure (`no active credential`, missing identity)** —
  the script refuses to modify or rotate existing records. Use the admin CLI
  `rotate` or `revoke` commands explicitly.
- **`SchemaNotInitializedError` from bootstrap/seed** — migrations have not
  been applied to that database.
- **Connection refused / password authentication failed after changing `.env`**
  — the container may not be healthy yet, or the PostgreSQL role password in
  the existing volume differs from `.env`. For a disposable local volume only,
  `docker compose down -v` and re-seed/re-bootstrap.
- **Port 5432 already in use** — set `POSTGRES_PORT` (and the matching port in
  `DATABASE_URL` if you keep it explicit, or remove `DATABASE_URL` so it is
  derived).
- **Lost demo API keys** — hashes are one-way and the plaintext is not stored.
  Reset the disposable local volume and seed again, or explicitly rotate/create
  a replacement credential; reruns never rotate automatically.
- **HTTP health probes** — `GET /health/live` reports process liveness
  (`200 {"status":"alive"}`) without PostgreSQL; `GET /health/ready` runs
  `SELECT 1` and reports `200 {"status":"ready","database":"available"}` or
  `503 {"status":"not_ready","database":"unavailable"}`. Use
  `python -m scripts.db_healthcheck --wait 30 --require-schema` (or its
  container one-off form) when you also need the six-table/schema revision
  check. `/openapi.json` is static/public and still returns `200` during a
  database outage; do not use it as a readiness probe.
- **Staging deployment (Stage 6C)** — `https://synq-api-staging.up.railway.app`
  (Railway project `synq-backend`, environment `staging`, service `synq-api`,
  region Singapore, source branch `deployment/staging`, Dockerfile build,
  healthcheck `/health/ready`) backed by Neon staging branch
  `stage6-migration-test` (`neondb`, PostgreSQL 18.7) via least-privilege role
  `synq_staging_app`. Production is untouched. See
  [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) for operations and
  [`docs/FRONTEND_INTEGRATION.md`](docs/FRONTEND_INTEGRATION.md) for Lovable
  setup, CORS (`CORS_ALLOWED_ORIGINS`), troubleshooting, and staging scope.
  Validate with `GET /health/live` and `GET /health/ready`; if a deploy shows
  `502` while starting, wait for readiness and check deployment logs.
- **Startup vs migration vs CLI healthcheck** — the image's default `CMD` now
  runs Uvicorn (`app.main:app` on `0.0.0.0:${PORT:-8000}`, non-root `synq`), so
  the container serves HTTP. Run migrations separately with
  `--entrypoint alembic ... upgrade head`; run the standalone CLI database
  check with `--entrypoint python ... -m scripts.db_healthcheck --wait 30 --require-schema`.
  Override the listen port with `-e PORT=9000 -p 127.0.0.1:9000:9000`.
