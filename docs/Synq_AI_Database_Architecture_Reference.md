# Database architecture reference

The canonical schema is [`migrations/versions/0001_initial_schema.py`](../migrations/versions/0001_initial_schema.py), not this summary.

`companies` own `identities` and `documents`; identities own `api_credentials`; documents own append-only `document_revisions`; and `ingestion_events` is the company-scoped idempotency ledger. `documents` holds the latest revision pointer, constrained so it references a revision belonging to the same document.

The migration enforces positive revisions, valid operations and visibility, company-scoped document/event uniqueness, unique document revision numbers, credential-hash length, and final event ledger states. The ingesting service, not a schema trigger, enforces monotonic advancement of the latest pointer under a document row lock. See [README.md](../README.md) for the transaction sequence and [OPERATIONS.md](OPERATIONS.md) for operational handling.
