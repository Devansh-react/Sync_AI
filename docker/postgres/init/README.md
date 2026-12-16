# PostgreSQL init scripts

Place optional `*.sql`, `*.sql.gz`, or `*.sh` files here. The official PostgreSQL
entrypoint executes them **only when the data volume is first initialized**.

Stage 1 does not require an init script: schema management belongs to Alembic and
demo data belongs to `scripts/bootstrap.py`. Test databases are disposable and are
created by the test suite at runtime.
