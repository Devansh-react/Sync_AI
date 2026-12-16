# Synq AI --- Database Architecture & Stage 1 Design Reference

**Purpose:** Long-term reference for the Synq AI FDE database design,
including the implemented Stage 1 schema, UML/ER diagram, transaction
strategy, concurrency model, testing evidence, and known boundaries.

**Implementation report:** Stage 1 acceptance report states 205 tests
passed against PostgreSQL 16.4. Local Git branch `main`, commit
`5fc182a`, clean working tree, no remote configured, and nothing pushed
to GitHub.

> This document describes the reported implementation. It distinguishes
> database-enforced guarantees from application responsibilities
> deferred to later stages.

## 1. System requirements

The service receives supplier-document events from multiple companies
and answers payment-term questions for authenticated readers.

Core invariants:

-   Companies are isolated from one another.
-   External event IDs and document IDs are unique within a company, not
    globally.
-   A reader belongs to one company and has role `finance` or
    `operations`.
-   Event retries are idempotent.
-   Reusing an event ID with a different payload is a conflict.
-   A document revision number cannot be accepted twice with different
    business content.
-   Higher revisions replace the current state; lower revisions are
    stale.
-   Withdrawals remain in history and remain the current state until a
    higher upsert arrives.
-   Event, revision, and current-state changes commit atomically.
-   Concurrent updates cannot move a document's latest-revision pointer
    backwards.
-   Answers use a consistent committed database snapshot.
-   A reader cannot fall back to an older revision when the latest
    revision is inaccessible.

## 2. Technology and design choices

  ----------------------------------------------------------------------------
  Concern                 Choice                       Reason
  ----------------------- ---------------------------- -----------------------
  Database                PostgreSQL 16                Transactions,
                                                       constraints, JSONB,
                                                       MVCC, row locks

  Local runtime           Docker Compose               Reproducible local
                                                       database and persistent
                                                       volume

  ORM                     SQLAlchemy 2.0               Python data mapping and
                                                       transaction/session
                                                       support

  Driver                  psycopg 3                    PostgreSQL driver

  Migrations              Alembic                      Versioned schema
                                                       evolution

  Configuration           pydantic-settings            Environment-based
                                                       configuration

  Tests                   pytest + real PostgreSQL     Validate actual
                                                       database behaviour

  Tenant scoping          Composite unique/FK          Permit same external
                          constraints                  IDs across companies
                                                       safely

  Idempotency             `(company_id, event_id)` +   Retry and
                          JSONB payload                changed-payload
                                                       detection

  Concurrency             READ COMMITTED + row locks + Serialize updates per
                          unique constraints           document

  Cache/queue             None                         Not required by this
                                                       workload
  ----------------------------------------------------------------------------

**Redis is intentionally omitted.** PostgreSQL already provides the
durable event ledger, uniqueness arbitration, transactions, row-level
locks, and query capabilities needed here. Redis would add
infrastructure and consistency concerns without meeting a currently
unmet requirement.

## 3. UML / ER diagram

``` mermaid
erDiagram
    COMPANIES ||--o{ IDENTITIES : owns
    IDENTITIES ||--o{ API_CREDENTIALS : has
    COMPANIES ||--o{ DOCUMENTS : owns
    DOCUMENTS ||--o{ DOCUMENT_REVISIONS : contains
    DOCUMENT_REVISIONS o|--o| DOCUMENTS : latest_revision
    COMPANIES ||--o{ INGESTION_EVENTS : receives
    DOCUMENTS o|--o{ INGESTION_EVENTS : referenced_by

    COMPANIES {
        uuid id PK
        varchar name
        varchar slug UK
        timestamptz created_at
    }
    IDENTITIES {
        uuid id PK
        uuid company_id FK
        varchar identity_name
        varchar identity_type
        varchar role
        boolean is_active
        timestamptz created_at
    }
    API_CREDENTIALS {
        uuid id PK
        uuid identity_id FK
        uuid key_id UK
        bytea credential_hash
        timestamptz created_at
        timestamptz expires_at
        timestamptz revoked_at
        timestamptz last_used_at
    }
    DOCUMENTS {
        uuid id PK
        uuid company_id FK
        varchar external_document_id
        uuid latest_revision_id FK
        timestamptz created_at
        timestamptz updated_at
    }
    DOCUMENT_REVISIONS {
        uuid id PK
        uuid document_id FK
        integer revision
        varchar operation
        varchar supplier
        varchar visibility
        text excerpt
        timestamptz created_at
    }
    INGESTION_EVENTS {
        uuid id PK
        uuid company_id FK
        uuid document_id FK
        varchar event_id
        integer revision
        jsonb payload
        varchar status
        timestamptz received_at
    }
```

### Relationship interpretation

-   A company owns multiple identities and documents.
-   An identity may have multiple API credentials, enabling credential
    rotation.
-   A document has multiple historical revisions.
-   `documents.latest_revision_id` points to the current revision, and a
    composite foreign key ensures that revision belongs to that
    document.
-   An ingestion event belongs to one company and, once finalized,
    references a document belonging to that same company.
-   An event reservation may temporarily have `document_id = NULL`
    inside an uncommitted transaction. A committed event must have a
    document reference.

The document/revision relationship is circular by design: revisions
reference their document, while the document points to its latest
revision. The migration creates the tables first and adds the
latest-revision foreign key after both tables exist.

## 4. Tables and constraints

### `companies`

Tenant root.

-   `id`: UUID primary key.
-   `name`: display name.
-   `slug`: globally unique internal company key.
-   `created_at`: timestamp with time zone.

### `identities`

Represents feed or reader actors inside a company.

-   `company_id` references `companies.id`.
-   `UNIQUE(company_id, identity_name)`.
-   `identity_type` is `feed` or `reader`.
-   A feed must have `role IS NULL`.
-   A reader must have a non-NULL role of `finance` or `operations`.
-   `is_active` supports disabling an identity.

The reader role is explicitly required. PostgreSQL CHECK constraints
accept UNKNOWN results, so a condition that merely says `role IN (...)`
is not sufficient to reject NULL in every compound expression.

### `api_credentials`

-   `identity_id` references `identities.id`.
-   `key_id` is unique and is used to locate the credential.
-   `credential_hash` is 32-byte `BYTEA`, containing an HMAC-SHA256
    result.
-   `expires_at`, `revoked_at`, and `last_used_at` support lifecycle
    management.
-   Multiple credentials per identity are allowed.
-   Plaintext API keys are never stored.

The HMAC secret is held in application configuration, not in the
database. Bootstrap-generated plaintext credentials are displayed once
and must be handled as secrets.

### `documents`

-   `company_id` references `companies.id`.
-   `external_document_id` is the upstream document identifier.
-   `UNIQUE(company_id, external_document_id)`.
-   `UNIQUE(company_id, id)` supports composite foreign keys.
-   `latest_revision_id` is nullable during initial document creation.
-   The composite latest-revision foreign key ensures the pointer
    belongs to this document.

The database guarantees pointer ownership, but not that the pointed-to
revision is numerically the highest. Stage 3 must enforce monotonic
pointer updates while holding the document row lock.

### `document_revisions`

-   `document_id` references `documents.id`.
-   `UNIQUE(document_id, revision)`.
-   `UNIQUE(document_id, id)` supports the composite latest-revision FK.
-   `revision > 0`.
-   `operation` is `upsert` or `withdraw`.
-   Upsert requires supplier, visibility, and excerpt.
-   Withdraw requires supplier, visibility, and excerpt to be NULL.
-   Visibility is `finance` or `operations` when present.

A withdrawal is a revision, not a physical deletion. If revision 4
withdraws a document, the document points to revision 4. Revision 3 must
not be exposed as a fallback.

### `ingestion_events`

-   `UNIQUE(company_id, event_id)`.
-   `revision > 0`.
-   `payload` is JSONB.
-   Allowed statuses: `processing`, `applied`, `stale`,
    `duplicate_revision`.
-   A finalized event must have a non-NULL `document_id`.
-   Composite FK `(company_id, document_id)` references
    `(company_id, id)` in documents.

`processing` is a temporary reservation status. It must not remain
committed. A deferred constraint trigger checks the final row state at
transaction commit and rejects a transaction that leaves an unfinished
reservation. Conflicting requests that return HTTP 409 are not stored as
accepted events.

## 5. Company isolation and composite IDs

External IDs are scoped by company:

``` sql
UNIQUE (company_id, event_id)
UNIQUE (company_id, external_document_id)
UNIQUE (document_id, revision)
```

Thus Alder and Birch may both use `EVT-001` and `DOC-101`. Reuse within
the same company is subject to retry/conflict rules.

Internal UUID primary keys remain globally unique.

**Application security rule:** future APIs must derive company scope
from the authenticated identity, never from a request-body `company_id`.
Composite foreign keys add database-level protection against
cross-company references.

## 6. Idempotency and event reservation

The idempotency key is `(company_id, event_id)`.

1.  Validate the event shape and allowed fields.
2.  Start a transaction.
3.  Try to reserve the event using
    `INSERT ... ON CONFLICT DO NOTHING RETURNING id`, initially with
    status `processing`.
4.  If reservation succeeds, this transaction owns processing.
5.  If it conflicts, read the existing event:
    -   Same JSON values: return `retry`, without reapplying.
    -   Different JSON values: return HTTP 409.
6.  Create/find the document, classify the revision, update state if
    needed, and finalize the event.
7.  Commit all changes together.

JSONB equality ignores object-key ordering, which matches the
assignment's retry requirement. Strict request validation must happen
before storing the payload.

A concurrent insert of the same unique key waits for the competing
transaction's outcome: - If the first transaction commits, the second
sees the existing event and returns retry or conflict. - If the first
transaction rolls back, the second can reserve the event and proceed.

The deferred commit guard prevents a `processing` reservation from being
committed unfinished.

## 7. Transaction and concurrency strategy

### Atomicity

Event ledger, revision history, and current document pointer must be
updated in one transaction. Either all changes commit, or all roll back.
This avoids partial states such as an inserted revision with an
unchanged pointer, or an applied event with no corresponding document
state.

### Document-level serialization

Use a row lock for the target document:

``` sql
SELECT id, latest_revision_id
FROM documents
WHERE id = :document_id
FOR UPDATE;
```

Only one transaction at a time can hold the conflicting row lock for
that document. A competing event waits, then evaluates revision order
against the committed state. Different documents can still be processed
concurrently.

### Stage 3 transaction sequence

``` text
BEGIN (READ COMMITTED)

1. Reserve (company_id, event_id).
   - Existing ID + same JSON payload => retry.
   - Existing ID + changed payload => HTTP 409.

2. Create/find document.
   - INSERT ... ON CONFLICT DO NOTHING.
   - If not inserted, SELECT existing document.

3. Lock document row with SELECT ... FOR UPDATE.

4. Check whether this document/revision already exists.
   - Same business fields => duplicate_revision.
   - Different business fields => HTTP 409.

5. Compare incoming revision with current revision.
   - Lower revision => stale.
   - Higher revision => insert immutable revision and advance pointer.

6. Finalize event as applied, stale, or duplicate_revision.
   - Set non-NULL document_id.

COMMIT
```

**Ordering nuance:** check for an existing revision number and compare
its business fields before classifying an event as merely stale. The
assignment requires a changed payload for an already-used
document/revision to return 409 even when the incoming revision is
stale.

Reserve the event before locking the document. Keep lock order
consistent. Do not call external services while holding database locks.
Add bounded handling for lock timeouts/deadlocks if future code adds
more lock paths.

### Isolation level

Use PostgreSQL `READ COMMITTED` with explicit row locks and unique
constraints. `SERIALIZABLE` is not necessary for this design and would
introduce additional serialization failures and retry logic without
replacing the explicit business rules.

## 8. Simultaneous `/events` and `/answers`

Suppose revision 3 is Net 30 and ingestion is committing revision 4, Net
45.

-   If the answer SQL statement reads before revision 4 commits, it may
    return revision 3.
-   If it reads after revision 4 commits, it returns revision 4.
-   It must never see uncommitted or partially updated state.

This is PostgreSQL MVCC: readers see committed row versions without
ordinarily blocking writers.

**Preferred answer implementation:** retrieve each document's latest
revision and evidence in one SQL statement. That statement gets one
consistent READ COMMITTED snapshot.

If answer processing needs multiple SQL statements that must share the
same snapshot, use a read-only `REPEATABLE READ` transaction.

This guarantees consistency at the database read snapshot, not the
absolute newest revision at the instant the HTTP response reaches the
caller.

### Visibility ordering

For each document:

1.  Select its latest revision.
2.  Exclude it if the latest revision is a withdrawal.
3.  Apply role visibility to that latest revision.
4.  Never fall back to an older revision because the latest is
    Finance-only.

Only then extract terms and compare evidence across separate documents
for the supplier.

## 9. Indexing

Reported indexes and unique indexes support:

  ---------------------------------------------------------------------------
  Index / constraint                      Purpose
  --------------------------------------- -----------------------------------
  Unique                                  Company-scoped document lookup
  `(company_id, external_document_id)`    

  Unique `(company_id, event_id)`         Idempotency reservation

  Unique `(document_id, revision)`        Revision lookup and duplicate
                                          prevention

  Unique `api_credentials.key_id`         Credential lookup

  Index `api_credentials.identity_id`     Credential lookup by identity

  Expression index                        Exact normalized supplier lookup
  `LOWER(BTRIM(supplier))`                

  Index                                   Event history lookup
  `(company_id, document_id, revision)`   
  on events                               
  ---------------------------------------------------------------------------

Unique constraints already create indexes. Avoid redundant indexes; for
example, a separate documents index on `company_id` is unnecessary for
the expected lookup because the unique index begins with that column.

## 10. Authentication model

Stage 1 creates the tables; Stage 2 implements request-time credential
verification and authorization.

  Identity           Company   Type     Role
  ------------------ --------- -------- ------------
  alder_feed         Alder     feed     NULL
  alder_finance      Alder     reader   finance
  alder_operations   Alder     reader   operations
  birch_feed         Birch     feed     NULL
  birch_finance      Birch     reader   finance
  birch_operations   Birch     reader   operations

A credential resolves to an identity. The identity determines company,
type, and reader role. A caller cannot choose their own company or role
in the request body.

Bootstrap creates Alder, Birch, six identities, and a credential for an
identity that has none. It is safe to rerun and does not silently rotate
existing credentials.

## 11. Docker and migration strategy

-   Docker Compose runs the official `postgres:16.4-alpine` image.
-   Database settings are injected through environment variables.
-   A named volume persists PostgreSQL data across restarts and
    container recreation.
-   `pg_isready` is used as the health check.
-   Alembic is the authority for schema changes.
-   The initial migration creates the six tables, constraints, indexes,
    deferred trigger function, and deferred trigger.
-   The circular latest-revision FK is added after the related tables
    exist.
-   The acceptance report records successful fresh upgrade, downgrade to
    base, re-upgrade, and `alembic check` with no drift.

Do not use `Base.metadata.create_all()` as the production schema
migration mechanism.

## 12. Test strategy and reported results

``` text
tests/
├── unit/
├── integration/
├── concurrency/
└── fixtures/
```

Use real PostgreSQL for integration and concurrency tests. SQLite or
mocks cannot prove PostgreSQL unique-index waits, row locks, deferred
constraints, or rollback behaviour.

Reported test results:

  Suite                             Result
  --------------------------- ------------
  Full suite                    205 passed
  Unit                           82 passed
  Integration                   116 passed
  Concurrency                     7 passed
  Failures / skips / xfails              0

Reported coverage includes migrations, catalog/schema constraints,
cross-company FK rejection, latest-pointer ownership, role and operation
checks, JSONB key-order-independent equality, rollback, bootstrap
idempotency, concurrent document creation, concurrent event reservation,
row-lock waiting, and `NOWAIT` behaviour.

These results validate the Stage 1 database foundation only. They do not
mean `/events` or `/answers` has been implemented.

## 13. Seven-stage roadmap

  -----------------------------------------------------------------------
  Stage                   Scope                   Deliverable
  ----------------------- ----------------------- -----------------------
  1                       Database architecture   Six tables,
                          and schema              constraints,
                                                  migrations, Docker
                                                  PostgreSQL, bootstrap,
                                                  DB tests

  2                       Authentication and      API-key verification,
                          authorization           identity resolution,
                                                  role/company
                                                  enforcement

  3                       Event ingestion         `POST /events`,
                                                  idempotency, revision
                                                  classification,
                                                  withdrawals, atomic
                                                  transactions

  4                       Question answering      `POST /answers`,
                                                  latest-state retrieval,
                                                  visibility, term
                                                  extraction, citations

  5                       Comprehensive testing   Scenario matrix,
                                                  end-to-end and
                                                  real-PostgreSQL
                                                  concurrency tests

  6                       Dockerization and       Containerized service
                          deployment              and Neon-backed
                                                  deployed database

  7                       Documentation and final README, operations
                          review                  notes, demo evidence,
                                                  live-review preparation
  -----------------------------------------------------------------------

Each stage should be designed first, implemented from a reviewed
coding-agent instruction, then independently reviewed and tested before
proceeding.

## 14. Stage 1 boundaries and known limitations

Not implemented in Stage 1:

-   `POST /events` and `POST /answers`.
-   Request-time API-key verification or authorization middleware.
-   Event revision-classification service logic.
-   Payment-term extraction or citation generation.
-   A database trigger proving that the latest pointer is numerically
    highest.
-   Production secrets manager, TLS, backups, monitoring, CI, or load
    testing.
-   Redis, queues, vector search, embeddings, or LLM integration.

The database guarantees uniqueness, referential integrity, field
validity, company-consistent references, and finalized event records.
Stage 3 must enforce monotonic latest-pointer updates under the document
row lock.

**Operational note from the acceptance report:** the local development
database was bootstrapped with placeholder `.env` settings. Plaintext
demo keys were displayed once and not retained; they cannot be recovered
from hashes. Fresh demo keys require intentionally resetting the
disposable development volume, applying migrations, and rerunning
bootstrap. Never run a destructive volume reset against data that must
be retained.

## 15. Review checklist for future changes

Before changing the schema or transaction design, verify:

1.  Can two companies reuse the same external event/document ID?
2.  Is event retry detection scoped by company and based on JSON values?
3.  Does changed payload under the same event ID return conflict?
4.  Can two event IDs attempt the same document revision safely?
5.  Can a stale event move the latest pointer backwards?
6.  Does a withdrawal remain current until a higher upsert arrives?
7.  Can a `processing` event accidentally commit?
8.  Can an event reference another company's document?
9.  Can the latest pointer reference another document's revision?
10. Can an Operations reader fall back to an older revision when the
    latest is Finance-only?
11. Are PostgreSQL-specific behaviours tested against real PostgreSQL?

Any change that weakens one of these invariants needs explicit design
review and new tests.

## 16. Repository state from the acceptance report

-   Project: `synq-fde`
-   Branch: `main`
-   Commit: `5fc182a`
-   Working tree: clean
-   Files in commit: 59
-   Git remote: not configured
-   GitHub push: not performed

Review the local implementation before Stage 2. Publishing requires
choosing the intended GitHub repository and confirming whether it should
be private or public.
