# Tally on Oracle

Tally only ever **reads** an Oracle database, through one dedicated account. History and the audit log stay in
memory (Tally writes nothing to Oracle).

## 1. A read-only account (run as a DBA)

```sql
-- One login, allowed to connect and to SELECT the tables you choose. Nothing else.
CREATE USER tally_reader IDENTIFIED BY "a-long-random-password";
GRANT CREATE SESSION TO tally_reader;

-- Grant table by table (or generate the list from ALL_TABLES). Only granted tables are visible to Tally:
-- the data dictionary (ALL_TAB_COLUMNS, ALL_CONSTRAINTS, comments) is read as this account.
GRANT SELECT ON app_owner.patients_stays TO tally_reader;
GRANT SELECT ON app_owner.units          TO tally_reader;

-- Optional but recommended: cap what one session may consume.
CREATE PROFILE tally_profile LIMIT CPU_PER_CALL 6000 LOGICAL_READS_PER_CALL 5000000 SESSIONS_PER_USER 4;
ALTER USER tally_reader PROFILE tally_profile;
```

Oracle has no column-level SELECT grant. Mark the personal-data columns `pii: true` in the semantic layer (the
validator then refuses any query that selects them, directly or through `SELECT *`), **and** grant SELECT on a view
that leaves them out instead of the table, so that the database refuses them too:

```sql
CREATE VIEW app_owner.patients_v AS SELECT stay_id, unit_id, admitted_at, discharged_at FROM app_owner.patients;
GRANT SELECT ON app_owner.patients_v TO tally_reader;  -- and no grant on app_owner.patients
```

While a marked column is still readable by the reader account, `tally validate-layer` and the save of the tables or
the semantic layer warn about it: only Tally's own checks stand in the way.

`PLAN_TABLE` (a public temporary table on Oracle 12c+) must be usable: Tally runs `EXPLAIN PLAN` before each query to
refuse plans estimated too large (`TALLY_MAX_PLAN_ROWS`, `TALLY_MAX_PLAN_COST`).

## 2. Settings (.env)

```ini
TALLY_DB_DIALECT=oracle
TALLY_READER_DATABASE_URL=oracle://tally_reader:a-long-random-password@db-host:1521/SERVICE_NAME
# The schema that owns the tables (unqualified names in the SQL resolve to it).
TALLY_DATA_SCHEMA=APP_OWNER
TALLY_SEMANTIC_LAYER_FILE=configs/semantic_layer.yaml
TALLY_STATEMENT_TIMEOUT_MS=30000
```

`TALLY_DATABASE_URL` and the reader-role settings are not used with Oracle.

## 3. What each query goes through

1. sqlglot parses it as Oracle SQL: one SELECT only, allow-listed tables and columns, no PII, allow-listed functions.
   Package calls (`DBMS_*`, `UTL_*`, any `pkg.fn()`), `SYS_CONTEXT` and the data dictionary (`ALL_*`, `DBA_*`,
   `V$*`, `SYS.*`) are blocked outright.
2. A row cap is enforced as `FETCH FIRST n ROWS ONLY` (a smaller FETCH FIRST written by the model is kept).
3. `EXPLAIN PLAN`: refused above the estimated row/cost limits.
4. Execution in `SET TRANSACTION READ ONLY`, always rolled back, with a call timeout. Each session is set to
   `CURRENT_SCHEMA = TALLY_DATA_SCHEMA`, the semantic layer's time zone and ISO date formats
   (`NLS_DATE_FORMAT = 'YYYY-MM-DD'`), so date literals mean the same thing everywhere.

## Limits

- Identifiers created with quotes in mixed case (`"MyTable"`) are not supported; unquoted names are.
- Row-level security (`TALLY_REGION_SCOPE`) is PostgreSQL only and applies to the whole instance, not to a user.
  To give users different rows (one care unit, one site), declare **one connection per scope**, each with its own
  reader account restricted in Oracle (views filtered on the scope, or a VPD policy on that account), and give each
  user only the connections they may query (Administration screen). The database then enforces the scope, whatever
  SQL the model writes.
- In the web application, history and the audit log are kept in Tally's own database (`instance/tally.db`). With a
  single Oracle database set by environment variables (CLI, MCP server), they are kept in memory only.

## Benchmark

`tally eval run` works on Oracle: the gold SQL is Oracle SQL and runs read-only as the reader. See
[benchmark.md](benchmark.md) and `configs/benchmark.template.yaml`.

## Tests

```bash
TEST_ORACLE_ADMIN_URL=oracle://SYSTEM:password@127.0.0.1:1521/FREEPDB1 pytest tests/test_oracle.py
```

The fixture (re)creates its own `TALLY_TEST` schema and `TALLY_TEST_READER` account and touches nothing else.
