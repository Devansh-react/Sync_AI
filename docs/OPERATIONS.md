# Operations runbook

## Readiness and diagnosis

Check `/health/live` first, then `/health/ready`. A live/ready failure means the process is running but PostgreSQL cannot serve database-backed traffic. Check the deployment platform's redacted application logs using the `X-Request-ID` response header. The application intentionally logs no request headers, secrets, payloads, raw SQL, or raw database error text.

Database-availability failures on protected routes return HTTP 503 with `{"detail":"Service temporarily unavailable."}`. Authentication failures are 401/403; validation failures are 422; event conflicts are 409. Do not treat a 503 as a bad API key.

## Verifying an answer with a customer

1. Confirm the reader credential's company and role.
2. Ask the supported question for the supplier.
3. Review every returned citation: document ID, revision, and exact evidence line.
4. Explain `insufficient_evidence` as no visible current revision containing a valid exact line. Explain `conflicting_evidence` as current visible documents disagreeing; do not choose a payment term.
5. If expected evidence is absent, check whether its latest revision was withdrawn or became Finance-only. The service deliberately never falls back to an older revision.

## Incident and recovery boundaries

For repeated 5xx/503s, preserve request IDs and timestamps, check database reachability and connection capacity, and run the read-only `python -m scripts.db_healthcheck --require-schema` using the intended connection. Do not reseed staging, reset volumes, delete ledger rows, or run a downgrade as an incident response. App rollback is described in [DEPLOYMENT.md](DEPLOYMENT.md) and must preserve ingested records.

Known gaps: no checked-in assignment fixture/replay utility, no captured remote smoke or migration-rehearsal report, and no evidence in this checkout for a production release. The next operational priority is a redacted, repeatable staging evidence run on an isolated Neon branch.
