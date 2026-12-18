# Synq AI Forward Deployed Engineer exercise

This repository implements the Synq pilot service: an authenticated document feed and a deterministic payment-terms answer API. It is deliberately not an LLM/RAG system. The authoritative routes are `POST /events`, `POST /answers`, `POST /admin/companies`, `GET /health/live`, and `GET /health/ready`.

## Architecture

```mermaid
flowchart LR
    Feed[Feed credential] --> Events[POST /events]
    Reader[Reader credential] --> Answers[POST /answers]
    Admin[Platform admin key] --> Provision[POST /admin/companies]
    Events --> Service[FastAPI services]
    Answers --> Service
    Provision --> Service
    Service --> PG[(PostgreSQL / Neon)]
```

The service derives company, identity type, and reader role from the credential; the request body cannot select them. Feed identities may ingest. Reader identities may answer: Operations sees `operations` revisions; Finance sees both `operations` and `finance` revisions.

## Event ingestion

`POST /events` accepts one strict JSON object. Unknown fields (including `company_id`) are rejected.

```json
{"event_id":"evt-001","document_id":"DOC-101","revision":1,"operation":"upsert","supplier":"Kite Bearings","visibility":"operations","excerpt":"Payment terms: net 30 days."}
```

`revision` is a positive integer. `upsert` requires `supplier`, `visibility`, and `excerpt`; `withdraw` must omit them or set them to `null`. Responses are HTTP 200 with one of `applied`, `stale`, `retry`, or `duplicate_revision`. Changed contents for a reused `event_id`, or changed business fields for an already-used document revision, return HTTP 409.

Each ingestion runs one PostgreSQL transaction. It reserves `(company_id, event_id)` with `INSERT … ON CONFLICT DO NOTHING`, creates/fetches the company-scoped document, takes `SELECT … FOR UPDATE` on that document, checks an existing revision before classifying staleness, writes immutable history, updates the latest pointer only for a higher revision, and finalizes the ledger row. A withdrawal is a latest revision tombstone; a delayed upsert cannot restore it, but a higher upsert can. The database's deferred trigger prevents a committed `processing` event.

## Answers and evidence

`POST /answers` accepts exactly the trimmed, case-insensitive literal question `What are the payment terms?` and an exact, case-insensitive trimmed supplier name.

```json
{"supplier":"Kite Bearings","question":"What are the payment terms?"}
```

The service reads only each document's latest revision in one SQL statement; withdrawn and inaccessible latest revisions never fall back to older content. A supporting line must be exactly `Payment terms: net N days.` where `N` is a positive PostgreSQL `int4` value. Matching values return `answered` with `net_days` and citations (`document_id`, `revision`, `supplier`, `evidence`). No valid line returns `insufficient_evidence`; differing visible values return `conflicting_evidence`, no chosen value, and all supporting citations.

## Data model and guarantees

The sole migration, `0001_initial_schema`, creates `companies`, `identities`, `api_credentials`, `documents`, `document_revisions`, and `ingestion_events`. Key constraints are company-scoped unique event/document IDs, unique `(document_id, revision)`, a same-document composite latest-revision foreign key, revision/operation/visibility checks, and a company-consistent event-to-document foreign key. Credentials store a key id and 32-byte HMAC-SHA256 hash, never a plaintext key.

Details of the operational model are in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md); the runbook is [docs/OPERATIONS.md](docs/OPERATIONS.md). See [docs/AI_USAGE.md](docs/AI_USAGE.md) for the required disclosure.

## Local setup

Prerequisites: Python 3.11, Docker/Compose, and a PostgreSQL server available to the URL in `.env`. Exact Python dependencies are pinned in [`requirements.txt`](requirements.txt); Compose uses `postgres:16.4-alpine`.

```powershell
Copy-Item .env.example .env
# Replace all placeholder passwords/keys in .env; do not commit it.
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker compose up -d postgres
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m scripts.bootstrap
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

`scripts.bootstrap` creates Alder/Birch, six identities, and prints newly issued keys once. Store that output privately. It does not rotate existing credentials. `scripts.seed_data` is a separate, environment-restricted seed for `development`, `local`, `test`, or `testing` only.

## Tests and replay

```powershell
# All suites require a PostgreSQL server; each run creates/drops synq_test_<hex>.
.\.venv\Scripts\python.exe -m pytest -q

# Real PostgreSQL race tests
.\.venv\Scripts\python.exe -m pytest tests/concurrency -q

# Migration rehearsal on the configured disposable test database is exercised by tests.
.\.venv\Scripts\python.exe -m pytest tests/integration/test_migrations.py -q
```

The repository currently contains no checked-in `events.jsonl` nor a replay script. Therefore no reproducible fixture-replay command, including the assignment's intentional final Alder 409, can be truthfully supplied from this checkout. When the supplied file is available, replay each line in file order, send only its `event` field under the matching `alder_feed`/`birch_feed` credential, and continue after the expected final Alder HTTP 409.

Audit verification on 2026-12-18 collected 609 tests and ran the unit suite: **314 passed in 1.55s**. The integration, concurrency, acceptance, Docker, migration, and remote-staging suites were not rerun because a usable local PostgreSQL connection was not available during the audit; no result is claimed for them.

## Known gaps / next priority

The fixture replay file and an auditable remote deployment/migration report are not in this checkout. The next priority is to add the supplied fixture and a safe replay utility, then capture redacted, timestamped evidence for a Neon branch migration and staging smoke check. There is no frontend, real connector, LLM, background retry queue, production deployment, or CI evidence here.

An important design risk is classifying a reused revision as stale before comparing its business fields; that would incorrectly accept a conflicting revision. `tests/concurrency/test_stage3_ingestion_races.py` includes the real-PostgreSQL same-revision/different-content race test for this risk.
