# Synq AI — Stage 2 Authentication, Authorization, and Provisioning

Stage 2 builds on the completed Stage 1 PostgreSQL foundation in `synq-fde`.
It adds API-key authentication, role/identity authorization dependencies,
transactional company provisioning, a protected platform-admin API, an
administrative credential CLI, and environment-restricted seed data. The six
tenant-aware Stage 1 tables, migration, Docker Compose configuration, and
real-PostgreSQL tests remain in place; **no Stage 2 schema change or migration
was required**.

> **Scope:** Stages 1 and 2 only. `POST /events` and `POST /answers` business
> logic is **not** implemented. Isolated test-only routes exercise the
> authorization dependencies for the feed/reader permission matrix. See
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
framework, or other runtime dependency is installed.

## Directory structure

```text
synq-fde/
├── .dockerignore
├── .env                          # local secrets, git-ignored, never committed
├── .env.example                  # documented placeholders
├── .gitignore
├── Dockerfile                    # optional app/healthcheck image
├── README.md
├── alembic.ini                   # no credentials stored here
├── docker-compose.yml            # PostgreSQL 16.4 service + named volume
├── pytest.ini
├── requirements.txt
├── app/
│   ├── __init__.py
│   ├── main.py                   # FastAPI create_app()/app; no DB on import
│   ├── api/
│   │   ├── router.py             # includes protected admin router
│   │   └── admin/
│   │       └── companies.py      # POST /admin/companies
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
│   │   └── security.py           # UTC helpers + constant-time comparison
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
│   ├── modules/                  # placeholders only (documents, events)
│   ├── schemas/
│   │   └── provisioning.py       # strict request/response schemas (no hashes)
│   └── services/
│       ├── authentication_service.py  # DB-backed key verification, throttle
│       ├── credential_service.py      # issue/expire/rotate/revoke/list
│       └── company_provisioning.py    # shared transactional provisioner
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
    │   └── stage2.py             # Stage 2 test app/settings/provisioning helpers
    ├── unit/                     # config, credentials, security, schemas, ORM
    ├── integration/              # Stage 1 DB suites + Stage 2 auth/API/CLI/seed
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

**Stage 2:** the existing Stage 1 schema already stores everything Stage 2
needs (`companies`, `identities`, `api_credentials.key_id`, 32-byte
`credential_hash`, `expires_at`, `revoked_at`, `last_used_at`). No table,
column, or migration was added or changed, and `alembic check` still reports
no drift.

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

# 6. Optional: serve the protected admin API locally
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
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
| `require_feed_identity()` | Only `identity_type == "feed"` and `role IS NULL`. Intended for `POST /events`. |
| `require_reader_identity()` | Only `identity_type == "reader"` with role `operations` or `finance`. Intended for `POST /answers`. |
| `require_platform_admin()` | Separate platform administrator secret only; never authenticates company credentials. |

An authenticated identity lacking permission receives `403`
`{"detail": "Insufficient permissions."}`; an unauthenticated request receives
`401` generic first. Stage 2 does **not** implement `POST /events` or
`POST /answers` business logic. Isolated test-only routes
(`tests/fixtures/stage2.py`) prove the matrix:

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
| `503` | `PLATFORM_ADMIN_API_KEY` (or HMAC secret) is not configured; fails closed. |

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
- `Dockerfile` is an optional Stage 1 image (Python 3.11.9-slim, non-root user
  `synq`, dependencies installed from pinned `requirements.txt`, default CMD
  runs `python -m scripts.db_healthcheck --wait 30`). Compose currently defines
  only the PostgreSQL service; wiring an app service is a later stage.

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

Last full local run against real PostgreSQL 16.4 (Stage 1 + Stage 2):
**285 passed** in a fresh run (0 failed, 0 skipped, 0 deselected in the full
run):

| Suite | Tests | Focus |
| --- | --- | --- |
| `tests/unit` | 122 | Settings/URL validation and secret guards, credential format/HMAC derivation, bearer extraction, Stage 2 schema/expiry policy, constant-time helpers, ORM `validate()` and `before_flush` behaviour |
| `tests/integration` | 156 | All Stage 1 DB/migration/constraint/bootstrap/healthcheck suites plus Stage 2 real-PostgreSQL authentication, permission matrix, platform-admin protection, provisioning API/rollback/duplicates/CLI sharing, expiration/grace/manual rotation/revocation, CLI lifecycle/output security, seed idempotency/environment restrictions, and two-company isolation |
| `tests/concurrency` | 7 | Concurrent document creation (`ON CONFLICT` convergence and plain unique-violation loser), concurrent event reservation with observed lock wait, commit winner vs rollback-then-winner, `SELECT ... FOR UPDATE` blocking and `FOR UPDATE NOWAIT` (`55P03`) under commit/rollback |

Stage 2 added 80 tests (40 unit, 40 integration) while all 205 Stage 1 tests
continue to pass. Stage 2 integration tests use the same disposable
`synq_test_*` database with fresh Alembic migrations; the test-only `/events`
and `/answers` probe routes exist only inside tests and implement no Stage 3
business logic.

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

Stage 2 stops after authentication, authorization dependencies, credential
lifecycle, provisioning, CLI, and seed data. The following are intentionally
not implemented and must not be presented as complete:

- `POST /events` and `POST /answers` production HTTP endpoints, request/response
  schemas, and their business logic. The authorization dependencies intended
  for them exist and are proven with isolated test-only routes.
- Stage 3 event-processing transaction logic itself (idempotent reservation,
  document locking, revision ordering/classification, historical queries,
  supplier search API). The DB constraints and concurrency tests prove the
  primitives only.
- Database-level enforcement that `latest_revision_id` is the highest revision
  number (documented limitation; Stage 3 row-lock rule).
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
  `--require-schema`. No Stage 2 migration is needed; the existing Stage 1
  schema is already current.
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
  type/role is not allowed for that route (feeds are intended only for
  `/events`; readers only for `/answers`).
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
