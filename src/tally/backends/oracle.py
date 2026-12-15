"""Oracle backend: connection pool, schema introspection and the read-only execution guard.

Only the *reader* account is needed. It must hold CREATE SESSION and SELECT on the allowed tables and nothing else
(see docs/oracle.md); the data dictionary views ALL_* then show exactly what it may read, so the grants are the source
of truth for which tables exist. Oracle has no column-level SELECT grant: personal data is declared in the semantic
layer (`pii: true`) or hidden behind a view.

Every generated query runs in `SET TRANSACTION READ ONLY` (always rolled back) with a call timeout and a row cap,
after an EXPLAIN PLAN cost check. Each session gets a fixed CURRENT_SCHEMA, time zone and NLS formats, so unqualified
table names and date literals mean the same thing on every connection.

Catalog names are lower case (as written in the semantic layer); Oracle folds unquoted identifiers to upper case, so
tables and columns created without quotes match. Mixed-case quoted names are not supported.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlsplit

import oracledb

from tally.schema.catalog import MAX_SAMPLE_DISTINCT, SAMPLE_TYPES, Catalog, ColumnInfo, TableInfo, table_of
from tally.schema.semantic import EMPTY_LAYER, SemanticLayer
from tally.sql.executor import PlanCost, QueryError, QueryResult, ResultColumn

_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,127}$")


@dataclass(frozen=True)
class OracleTarget:
    """Connection details of an Oracle database (user, password, host, port, service, schema)."""

    user: str
    password: str
    dsn: str
    """host:port/service_name"""


def parse_oracle_url(url: str) -> OracleTarget:
    """oracle://user:password@host:1521/SERVICE (also oracle+oracledb://...)."""
    parts = urlsplit(url)
    if not parts.scheme.startswith("oracle"):
        raise ValueError(f"not an Oracle URL (expected oracle://user:password@host:port/service): {parts.scheme}://")
    if not parts.username or not parts.hostname or not parts.path.strip("/"):
        raise ValueError("an Oracle URL needs a user, a host and a service name: oracle://user:pw@host:1521/SERVICE")
    dsn = f"{parts.hostname}:{parts.port or 1521}/{parts.path.strip('/')}"
    return OracleTarget(unquote(parts.username), unquote(parts.password or ""), dsn)


def is_oracle_url(url: str) -> bool:
    """Tell whether a database URL points to Oracle.

    Args:
        url: The URL.

    Returns:
        True for ``oracle://`` URLs.
    """
    return urlsplit(url).scheme.startswith("oracle")


def _identifier(name: str) -> str:
    """A dictionary name, checked and quoted (it comes from ALL_* views or settings, never from the model)."""
    if not _IDENT.match(name):
        raise ValueError(f"unexpected Oracle identifier {name!r}")
    return f'"{name}"'


class OracleDatabase:
    """A pool of reader sessions, each set to the data schema, a time zone and ISO date formats."""

    def __init__(
        self, reader_url: str, *, schema: str, timezone: str = "UTC", pool_size: int = 4, call_timeout_ms: int = 0
    ) -> None:
        self.target = parse_oracle_url(reader_url)
        self.schema = schema.upper()
        _identifier(self.schema)
        self.timezone = timezone
        self.call_timeout_ms = call_timeout_ms
        self._pool_size = pool_size
        self._pool: oracledb.ConnectionPool | None = None

    def _init_session(self, conn: oracledb.Connection, requested_tag: str | None) -> None:
        with conn.cursor() as cur:
            cur.execute(f"ALTER SESSION SET CURRENT_SCHEMA = {_identifier(self.schema)}")
            cur.execute("ALTER SESSION SET TIME_ZONE = '" + self.timezone.replace("'", "") + "'")
            cur.execute("ALTER SESSION SET NLS_DATE_FORMAT = 'YYYY-MM-DD'")
            cur.execute("ALTER SESSION SET NLS_TIMESTAMP_FORMAT = 'YYYY-MM-DD HH24:MI:SS.FF'")
            cur.execute("ALTER SESSION SET NLS_TIMESTAMP_TZ_FORMAT = 'YYYY-MM-DD HH24:MI:SS.FF TZH:TZM'")
            cur.execute("ALTER SESSION SET NLS_NUMERIC_CHARACTERS = '.,'")

    @contextmanager
    def reader(self) -> Iterator[oracledb.Connection]:
        """Yield a pooled connection of the read-only account, its session set up.

        Yields:
            The connection.
        """
        if self._pool is None:
            self._pool = oracledb.create_pool(
                user=self.target.user,
                password=self.target.password,
                dsn=self.target.dsn,
                min=1,
                max=self._pool_size,
                session_callback=self._init_session,
            )
        with self._pool.acquire() as conn:
            conn.call_timeout = self.call_timeout_ms
            try:
                yield conn
            finally:
                conn.rollback()

    # The owner connection is never used with Oracle: introspection runs as the reader.
    owner = reader

    def close(self) -> None:
        """Close the pool."""
        if self._pool is not None:
            self._pool.close(force=True)
            self._pool = None


# ---- introspection --------------------------------------------------------------------------------------------------
def _type_name(data_type: str, precision: int | None, scale: int | None) -> str:
    """Oracle types mapped to the names the rest of Tally (prompts, sample selection) uses."""
    t = data_type.upper()
    if t in {"VARCHAR2", "NVARCHAR2", "VARCHAR", "CLOB", "NCLOB"}:
        return "character varying"
    if t in {"CHAR", "NCHAR"}:
        return "character"
    if t == "NUMBER":
        if scale == 0:
            return "smallint" if precision is not None and precision <= 4 else "integer"
        return "numeric"
    if t in {"BINARY_FLOAT", "BINARY_DOUBLE", "FLOAT"}:
        return "double precision"
    if t == "DATE":
        return "date (with time of day)"
    if t.startswith("TIMESTAMP"):
        return "timestamp with time zone" if "TIME ZONE" in t else "timestamp"
    return t.lower()


def introspect_oracle(
    conn: oracledb.Connection,
    *,
    schema: str,
    layer: SemanticLayer = EMPTY_LAYER,
    sample_values: bool = True,
    exact_count_below: int = 1_000_000,
) -> Catalog:
    """Introspect an Oracle schema and merge it with the semantic layer.

    Args:
        conn: Connection of the read-only account.
        schema: Owner of the tables.
        layer: The semantic layer.
        sample_values: Read sample values of low-cardinality text columns (never of personal data).
        exact_count_below: Count rows exactly below this size, else use the statistics.

    Returns:
        The catalog.
    """
    owner = schema.upper()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.table_name, c.column_name, c.data_type, c.data_precision, c.data_scale, c.nullable,
                   cc.comments, tc.comments, t.num_rows
            FROM all_tab_columns c
            JOIN all_tables t ON t.owner = c.owner AND t.table_name = c.table_name
            LEFT JOIN all_col_comments cc
              ON cc.owner = c.owner AND cc.table_name = c.table_name AND cc.column_name = c.column_name
            LEFT JOIN all_tab_comments tc ON tc.owner = c.owner AND tc.table_name = c.table_name
            WHERE c.owner = :owner AND t.nested = 'NO' AND t.secondary = 'N'
            ORDER BY c.table_name, c.column_id
            """,
            owner=owner,
        )
        columns = cur.fetchall()
        cur.execute(
            """
            SELECT k.table_name, kc.column_name, k.constraint_type, rc.table_name, rc.column_name
            FROM all_constraints k
            JOIN all_cons_columns kc ON kc.owner = k.owner AND kc.constraint_name = k.constraint_name
            LEFT JOIN all_cons_columns rc
              ON rc.owner = k.r_owner AND rc.constraint_name = k.r_constraint_name AND rc.position = kc.position
            WHERE k.owner = :owner AND k.constraint_type IN ('P', 'R')
            """,
            owner=owner,
        )
        keys = cur.fetchall()

    primary: set[tuple[str, str]] = set()
    foreign: dict[tuple[str, str], str] = {}
    for table, column, kind, ref_table, ref_column in keys:
        if kind == "P":
            primary.add((table.lower(), column.lower()))
        elif ref_table:
            foreign[(table.lower(), column.lower())] = f"{ref_table.lower()}.{ref_column.lower()}"
    for left, right in layer.joins:
        lt, lc = left.rsplit(".", 1)
        foreign.setdefault((lt, lc), right)

    raw: dict[str, list[ColumnInfo]] = {}
    table_meta: dict[str, tuple[str, str, int | None]] = {}
    for table_name, column_name, data_type, precision, scale, nullable, col_comment, tab_comment, num_rows in columns:
        table, column = table_name.lower(), column_name.lower()
        meta = layer.tables.get(table)
        if meta is not None and not meta.allowed:
            continue
        col_meta = meta.columns.get(column) if meta else None
        table_meta.setdefault(table, (table_name, tab_comment or "", num_rows))
        raw.setdefault(table, []).append(
            ColumnInfo(
                name=column,
                type=_type_name(data_type, precision, scale),
                nullable=nullable == "Y",
                primary_key=(table, column) in primary,
                references=foreign.get((table, column)),
                description=(col_meta.description if col_meta and col_meta.description else col_comment or ""),
                pii=bool(col_meta and col_meta.pii),
            )
        )

    tables: dict[str, TableInfo] = {}
    for table, cols in raw.items():
        dictionary_name, comment, num_rows = table_meta[table]
        meta = layer.tables.get(table)
        info = TableInfo(
            name=table,
            columns=cols,
            row_count=int(num_rows or 0),
            description=(meta.description if meta and meta.description else comment),
            synonyms=list(meta.synonyms) if meta else [],
            notes=list(meta.notes) if meta else [],
        )
        if num_rows is None or num_rows < exact_count_below:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) FROM {_identifier(owner)}.{_identifier(dictionary_name)}")  # noqa: S608
                row = cur.fetchone()
                info.row_count = int(row[0]) if row else 0
        if sample_values:
            _add_samples(conn, owner, dictionary_name, info, layer)
        tables[table] = info

    view_types, view_values = _semantic_views(conn, layer, sample_values=sample_values)
    views: dict[str, TableInfo] = {}
    for name, view in layer.semantic_views.items():
        typed = dict(view_types.get(name, []))
        names = list(typed) or list(view.columns)
        views[name] = TableInfo(
            name=name,
            columns=[
                ColumnInfo(
                    name=c,
                    type=typed.get(c, ""),
                    description=view.columns.get(c, ""),
                    samples=view_values.get(name, {}).get(c, []),
                )
                for c in names
            ],
            description=view.description,
            synonyms=list(view.synonyms),
            is_view=True,
            sql=view.sql.strip(),
        )
    joins = [(f"{t}.{c}", ref) for (t, c), ref in foreign.items() if t in tables and table_of(ref) in tables]
    return Catalog(tables=tables, views=views, layer=layer, joins=sorted(set(joins)))


TIMEOUT_CODES = frozenset({"DPY-4024", "ORA-03156", "DPI-1067", "ORA-01013"})
"""Errors of a call cancelled by its timeout (thin and thick modes)."""
SAMPLE_TIMEOUT_MS = 10_000
"""Limit of the query that reads a column's sample values while the schema is read."""


def _distinct_values(conn: oracledb.Connection, column_sql: str, source_sql: str) -> list[str]:
    query = (
        f"SELECT TO_CHAR({column_sql}), COUNT(*) FROM {source_sql} WHERE {column_sql} IS NOT NULL "  # noqa: S608
        f"GROUP BY TO_CHAR({column_sql}) ORDER BY 2 DESC, 1 FETCH FIRST {MAX_SAMPLE_DISTINCT + 1} ROWS ONLY"
    )
    # A full scan of a large production table can take minutes: past the limit the column simply gets no samples.
    previous, conn.call_timeout = conn.call_timeout, SAMPLE_TIMEOUT_MS
    try:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(query)
            values = cur.fetchall()
    except oracledb.DatabaseError as exc:
        if not any(code in str(exc) for code in TIMEOUT_CODES):
            raise
        values = []
    finally:
        conn.rollback()
        conn.call_timeout = previous
    return [str(v[0]) for v in values] if 0 < len(values) <= MAX_SAMPLE_DISTINCT else []


def _add_samples(conn: oracledb.Connection, owner: str, table: str, info: TableInfo, layer: SemanticLayer) -> None:
    meta = layer.tables.get(info.name)
    source = f"{_identifier(owner)}.{_identifier(table)}"
    for column in info.columns:
        col_meta = meta.columns.get(column.name) if meta else None
        if column.pii or column.primary_key or column.references or (col_meta and not col_meta.sample):
            continue
        if column.type not in SAMPLE_TYPES:
            continue
        column.samples = _distinct_values(conn, _identifier(column.name.upper()), source)


def _semantic_views(
    conn: oracledb.Connection, layer: SemanticLayer, *, sample_values: bool
) -> tuple[dict[str, list[tuple[str, str]]], dict[str, dict[str, list[str]]]]:
    """Read the output columns and sample values of the semantic views.

    Output columns of each semantic view from a zero-row run (a broken view fails here, at startup), and the
    distinct values of its low-cardinality text columns.
    """
    types: dict[str, list[tuple[str, str]]] = {}
    values: dict[str, dict[str, list[str]]] = {}
    for name, view in layer.semantic_views.items():
        body = view.sql.strip().rstrip(";")
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(f"SELECT * FROM ({body}) v WHERE 1 = 0")  # noqa: S608  # the analyst's own view
            columns = [(d.name.lower(), _result_type(d)) for d in cur.description or []]
        conn.rollback()
        types[name] = columns
        if not sample_values:
            continue
        for column, type_ in columns:
            if type_ in SAMPLE_TYPES and not column.endswith("_id"):
                found = _distinct_values(conn, f"v.{_identifier(column.upper())}", f"({body}) v")
                if found:
                    values.setdefault(name, {})[column] = found
    return types, values


def _result_type(description: Any) -> str:
    type_code = getattr(description, "type_code", None)
    name = getattr(type_code, "name", str(type_code)).removeprefix("DB_TYPE_")
    scale = getattr(description, "scale", None)
    precision = getattr(description, "precision", None)
    return _type_name(name.replace("_", " ") if name.startswith("TIMESTAMP") else name, precision, scale)


# ---- execution ------------------------------------------------------------------------------------------------------
class OracleExecutor:
    """The Oracle :class:`~tally.sql.executor.Executor`: READ ONLY transaction, call timeout, row cap.

    Args:
        db: The database.
        statement_timeout_ms: Timeout of a query.
        max_rows: Row cap.
    """

    def __init__(self, db: OracleDatabase, *, statement_timeout_ms: int = 5000, max_rows: int = 1000) -> None:
        self.db = db
        self.statement_timeout_ms = statement_timeout_ms
        self.max_rows = max_rows

    @contextmanager
    def _session(self) -> Iterator[oracledb.Connection]:
        with self.db.reader() as conn:
            conn.call_timeout = self.statement_timeout_ms
            try:
                yield conn
            finally:
                conn.rollback()
                conn.call_timeout = 0

    def explain(self, sql: str) -> PlanCost:
        """Estimate the cost of a query with EXPLAIN PLAN, without running it.

        EXPLAIN PLAN writes to the session's PLAN_TABLE (a temporary table), so it runs in an ordinary
        transaction that is rolled back; the query itself is not executed.
        """
        statement_id = uuid.uuid4().hex[:24]
        try:
            with self._session() as conn, conn.cursor() as cur:
                cur.execute(f"EXPLAIN PLAN SET STATEMENT_ID = '{statement_id}' FOR {sql}")  # validated SQL only
                cur.execute(
                    "SELECT id, operation, options, cost, cardinality FROM plan_table "
                    "WHERE statement_id = :sid ORDER BY id",
                    sid=statement_id,
                )
                rows = cur.fetchall()
        except oracledb.Error as exc:
            raise _error(exc) from exc
        if not rows:
            return PlanCost(total_cost=0.0, plan_rows=0.0, node="", details={})
        top = rows[0]
        return PlanCost(
            total_cost=float(top[3] or 0),
            plan_rows=float(max((r[4] or 0) for r in rows)),
            node=" ".join(p for p in (top[1], top[2]) if p),
            details={"Node Type": top[1], "Total Cost": top[3], "Plan Rows": top[4], "Steps": len(rows)},
        )

    def execute(self, sql: str) -> QueryResult:
        """See :meth:`tally.sql.executor.Executor.execute`."""
        started = time.monotonic()
        try:
            with self._session() as conn, conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(sql)  # validated SQL only
                description = cur.description or []
                rows = cur.fetchmany(self.max_rows + 1)
                columns = [ResultColumn(d.name.lower(), _result_type(d)) for d in description]
        except oracledb.Error as exc:
            raise _error(exc) from exc
        truncated = len(rows) > self.max_rows
        return QueryResult(
            columns=columns,
            rows=[tuple(r) for r in rows[: self.max_rows]],
            truncated=truncated,
            duration_ms=round((time.monotonic() - started) * 1000, 1),
        )


def _error(exc: oracledb.Error) -> QueryError:
    error = exc.args[0] if exc.args else None
    full_code = str(getattr(error, "full_code", "") or "")
    message = str(getattr(error, "message", exc)).splitlines()[0][:300]
    if full_code in TIMEOUT_CODES:
        return QueryError(
            "the query was cancelled by the statement timeout; aggregate or filter more", code="timeout", timeout=True
        )
    if full_code in {"ORA-01031", "ORA-41900", "ORA-01456", "ORA-16000"}:  # insufficient privilege, read-only txn
        return QueryError(message, code=full_code, permission=True)
    return QueryError(message, code=full_code)
