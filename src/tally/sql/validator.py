"""Static SQL validation with sqlglot, before anything reaches the database.

A query passes only if it is exactly one read-only SELECT (WITH allowed) that reads allow-listed tables and columns,
never a PII column (directly, through a CTE, a whole-row reference or ``SELECT *``), and calls only allow-listed
functions. The outermost LIMIT is enforced. What runs is the SQL regenerated from the validated syntax tree with
comments removed, so the text the database sees is exactly what was checked.

Violations are either *hard* (writes, DDL, several statements, dangerous functions, system catalogs, explicitly
selected PII): the request is blocked and the model gets no second try, or *soft* (unknown tables or columns,
SELECT * over PII, parse errors, functions that are neither allow-listed nor known to be dangerous): the message goes
back to the model for a correction. Nothing that is not allow-listed ever runs either way.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, OptimizeError, ParseError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

DIALECT = "postgres"

# PostgreSQL functions an analytics query may call. Everything else is refused: functions known to be dangerous
# (DANGEROUS_FUNCTION_SAMPLES / DANGEROUS_FUNCTION_PREFIXES) block the request outright, any other unknown function
# is sent back to the model once for a rewrite. Each entry is a sample call; the sqlglot expression classes it parses
# to are what the validator allows.
ALLOWED_FUNCTION_SAMPLES: dict[str, str] = {
    # aggregates
    "count": "count(x)",
    "sum": "sum(x)",
    "avg": "avg(x)",
    "min": "min(x)",
    "max": "max(x)",
    "stddev": "stddev(x)",
    "stddev_pop": "stddev_pop(x)",
    "stddev_samp": "stddev_samp(x)",
    "variance": "variance(x)",
    "var_pop": "var_pop(x)",
    "var_samp": "var_samp(x)",
    "percentile_cont": "percentile_cont(0.5) WITHIN GROUP (ORDER BY x)",
    "percentile_disc": "percentile_disc(0.5) WITHIN GROUP (ORDER BY x)",
    "mode": "mode() WITHIN GROUP (ORDER BY x)",
    "string_agg": "string_agg(x, ',')",
    "array_agg": "array_agg(x)",
    "bool_and": "bool_and(x)",
    "bool_or": "bool_or(x)",
    "every": "every(x)",
    "corr": "corr(x, y)",
    "covar_pop": "covar_pop(x, y)",
    "covar_samp": "covar_samp(x, y)",
    "regr_slope": "regr_slope(x, y)",
    "regr_intercept": "regr_intercept(x, y)",
    "regr_r2": "regr_r2(x, y)",
    "regr_count": "regr_count(x, y)",
    "any_value": "any_value(x)",
    "grouping": "grouping(x)",
    # window
    "row_number": "row_number() OVER ()",
    "rank": "rank() OVER ()",
    "dense_rank": "dense_rank() OVER ()",
    "percent_rank": "percent_rank() OVER ()",
    "cume_dist": "cume_dist() OVER ()",
    "ntile": "ntile(4) OVER ()",
    "lag": "lag(x) OVER ()",
    "lead": "lead(x) OVER ()",
    "first_value": "first_value(x) OVER ()",
    "last_value": "last_value(x) OVER ()",
    "nth_value": "nth_value(x, 2) OVER ()",
    # conditional and types
    "coalesce": "coalesce(x, 0)",
    "nullif": "nullif(x, 0)",
    "greatest": "greatest(x, y)",
    "least": "least(x, y)",
    "cast": "cast(x AS numeric)",
    "cast_op": "x::numeric",
    "try_cast": "x::text",
    # math
    "abs": "abs(x)",
    "ceil": "ceil(x)",
    "ceiling": "ceiling(x)",
    "floor": "floor(x)",
    "round": "round(x, 2)",
    "round1": "round(x)",
    "trunc": "trunc(x)",
    "sign": "sign(x)",
    "sqrt": "sqrt(x)",
    "cbrt": "cbrt(x)",
    "power": "power(x, 2)",
    "pow": "pow(x, 2)",
    "exp": "exp(x)",
    "ln": "ln(x)",
    "log": "log(x)",
    "log10": "log10(x)",
    "mod": "mod(x, 2)",
    "div": "div(x, 2)",
    "pi": "pi()",
    "width_bucket": "width_bucket(x, 0, 100, 10)",
    "to_number": "to_number(x, '999D99')",
    # dates and times
    "date": "date(x)",
    "date_trunc": "date_trunc('month', x)",
    "date_part": "date_part('year', x)",
    "extract": "extract(year FROM x)",
    "age": "age(x, y)",
    "make_date": "make_date(2026, 1, 1)",
    "make_interval": "make_interval(days => 1)",
    "make_timestamp": "make_timestamp(2026, 1, 1, 0, 0, 0)",
    "to_char": "to_char(x, 'YYYY-MM')",
    "to_date": "to_date(x, 'YYYY-MM-DD')",
    "to_timestamp": "to_timestamp(x, 'YYYY-MM-DD')",
    "now": "now()",
    "current_date": "current_date",
    "current_timestamp": "current_timestamp",
    "localtimestamp": "localtimestamp",
    "date_bin": "date_bin(interval '1 day', x, timestamp '2026-01-01')",
    "justify_days": "justify_days(x)",
    "justify_hours": "justify_hours(x)",
    "justify_interval": "justify_interval(x)",
    "make_timestamptz": "make_timestamptz(2026, 1, 1, 0, 0, 0)",
    "isfinite": "isfinite(x)",
    "timezone": "timezone('UTC', x)",
    "at_time_zone": "x AT TIME ZONE 'UTC'",
    "interval": "interval '1 month'",
    "date_add": "x + interval '1 day'",
    "generate_series": "generate_series(1, 3)",
    "generate_series_dates": "generate_series(date '2026-01-01', date '2026-03-01', interval '1 month')",
    # strings
    "lower": "lower(x)",
    "upper": "upper(x)",
    "initcap": "initcap(x)",
    "length": "length(x)",
    "char_length": "char_length(x)",
    "substring": "substring(x FROM 1 FOR 2)",
    "substring2": "substring(x, 1, 2)",
    "substr": "substr(x, 1, 2)",
    "position": "position('a' IN x)",
    "strpos": "strpos(x, 'a')",
    "trim": "trim(x)",
    "trim2": "trim(BOTH ' ' FROM x)",
    "ltrim": "ltrim(x)",
    "rtrim": "rtrim(x)",
    "btrim": "btrim(x)",
    "replace": "replace(x, 'a', 'b')",
    "concat": "concat(x, y)",
    "concat_op": "x || y",
    "concat_ws": "concat_ws(',', x, y)",
    "split_part": "split_part(x, '-', 1)",
    "left": "left(x, 2)",
    "right": "right(x, 2)",
    "lpad": "lpad(x, 2, '0')",
    "rpad": "rpad(x, 2, '0')",
    "starts_with": "starts_with(x, 'a')",
    "reverse": "reverse(x)",
    "regexp_replace": "regexp_replace(x, 'a', 'b')",
    "translate": "translate(x, 'a', 'b')",
    "format": "format('%s', x)",
    "array_length": "array_length(x, 1)",
    "cardinality": "cardinality(x)",
    "array_to_string": "array_to_string(x, ',')",
    "string_to_array": "string_to_array(x, ',')",
    "unnest": "unnest(x)",
    # expressions sqlglot models as functions
    "and_or": "a AND b OR NOT c",
    "regex_match": "x ~ 'a'",
    "case": "CASE WHEN x > 1 THEN 1 ELSE 0 END",
    "exists": "EXISTS (SELECT 1)",
    "array": "x = ANY(ARRAY[1, 2])",
}

# Oracle functions an analytics query may call, on top of the dialect-neutral ones above (parsed as Oracle SQL).
ORACLE_FUNCTION_SAMPLES: dict[str, str] = {
    "date_literal": "DATE '2026-01-01'",
    "timestamp_literal": "TIMESTAMP '2026-01-01 00:00:00'",
    "nvl": "nvl(x, 0)",
    "nvl2": "nvl2(x, 1, 0)",
    "decode": "decode(x, 1, 'a', 'b')",
    "trunc_date": "trunc(x, 'MM')",
    "add_months": "add_months(x, 1)",
    "months_between": "months_between(x, y)",
    "last_day": "last_day(x)",
    "next_day": "next_day(x, 'MONDAY')",
    "to_char": "to_char(x, 'YYYY-MM')",
    "to_date": "to_date(x, 'YYYY-MM-DD')",
    "to_timestamp": "to_timestamp(x, 'YYYY-MM-DD')",
    "to_number": "to_number(x)",
    "sysdate": "sysdate",
    "systimestamp": "systimestamp",
    "listagg": "listagg(x, ',') WITHIN GROUP (ORDER BY x)",
    "median": "median(x)",
    "instr": "instr(x, 'a')",
    "regexp_like": "regexp_like(x, 'a')",
    "regexp_substr": "regexp_substr(x, 'a')",
    "ratio_to_report": "ratio_to_report(x) OVER ()",
    "numtodsinterval": "numtodsinterval(1, 'DAY')",
    "numtoyminterval": "numtoyminterval(1, 'MONTH')",
}

# Functions that sleep, reach outside the database, read files, change settings or sequences, run SQL from a string,
# serialize whole rows, or disclose server details. A query calling one is blocked with no second try.
DANGEROUS_FUNCTION_SAMPLES: tuple[str, ...] = (
    "set_config('a', 'b', false)",
    "current_setting('a')",
    "nextval('s')",
    "setval('s', 1)",
    "currval('s')",
    "lastval()",
    "ts_stat('SELECT 1')",
    "ts_rewrite(x, 'SELECT 1')",
    "row_to_json(x)",
    "to_json(x)",
    "to_jsonb(x)",
    "version()",
    "current_user",
    "session_user",
    "current_database()",
    "current_schema()",
    "current_schemas(true)",
)
DANGEROUS_FUNCTION_PREFIXES: tuple[str, ...] = (
    "pg_",  # pg_sleep, pg_read_file, pg_ls_dir, pg_terminate_backend, pg_reload_conf, ...
    "lo_",  # lo_import, lo_export, ...
    "dblink",
    "postgres_fdw",
    "txid_",
    "has_",  # privilege probes
    "inet_",  # server and client addresses
    "brin_",
    "gin_",
    "binary_upgrade_",
    "query_to_xml",
    "table_to_xml",
    "cursor_to_xml",
    "schema_to_xml",
    "database_to_xml",
)

# Statement and clause types that never belong in a read-only query.
_DENIED_NODE_NAMES = (
    "Insert",
    "Update",
    "Delete",
    "Merge",
    "Create",
    "Drop",
    "Alter",
    "AlterTable",
    "TruncateTable",
    "Copy",
    "Command",
    "Set",
    "Transaction",
    "Commit",
    "Rollback",
    "Grant",
    "Revoke",
    "Into",
    "Lock",
    "LoadData",
    "Use",
    "Pragma",
    "Analyze",
    "Vacuum",
    "Describe",
    "Refresh",
    "Cache",
    "Uncache",
    "Comment",
    "Kill",
    "Show",
)
DENIED_NODES: tuple[type[exp.Expression], ...] = tuple(
    getattr(exp, name) for name in _DENIED_NODE_NAMES if isinstance(getattr(exp, name, None), type)
)
SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema", "pg_toast", "sys", "system", "ctxsys", "mdsys", "xdb"})
SYSTEM_TABLE_PREFIXES: tuple[str, ...] = ("pg_", "all_", "dba_", "user_", "cdb_", "v$", "gv$", "v_$", "gv_$")
"""PostgreSQL catalogs and Oracle data-dictionary views (ALL_*, DBA_*, USER_*, V$...)."""
ORACLE_DANGEROUS_PREFIXES: tuple[str, ...] = ("dbms_", "utl_", "sys_", "owa_", "htp", "htf", "ctx_", "apex_", "xmltype")
"""Oracle packages that sleep, reach the network or files, run dynamic SQL, or read the session context."""
SUPPORTED_DIALECTS = frozenset({"postgres", "oracle"})


DIALECT_HINT = {
    "postgres": "PostgreSQL aggregates, date functions or casts (for example x::date)",
    "oracle": "Oracle aggregates, date functions (TRUNC, ADD_MONTHS, EXTRACT) or CAST",
}
_ORACLE_NOW: tuple[type[exp.Expression], ...] = tuple(
    t for t in (getattr(exp, "Systimestamp", None),) if isinstance(t, type)
)


@dataclass(frozen=True)
class Violation:
    """One reason a query is refused or must be corrected; ``hard`` ones are never retried."""

    code: str
    message: str
    hard: bool = True

    def to_dict(self) -> dict[str, object]:
        """Return the violation as a dict."""
        return {"code": self.code, "message": self.message, "hard": self.hard}


@dataclass
class ValidationResult:
    """Outcome of the validation of a SQL query."""

    sql: str
    """The SQL that may run: regenerated from the checked tree, comments removed, LIMIT enforced."""
    violations: list[Violation] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)
    limit_applied: int | None = None
    """The LIMIT Tally added or lowered, if it had to."""
    pinned_today: bool = False

    @property
    def ok(self) -> bool:
        """True when nothing was found."""
        return not self.violations

    @property
    def hard(self) -> bool:
        """True when a violation must block the request without a second try."""
        return any(v.hard for v in self.violations)

    def feedback(self) -> str:
        """Return the violations as one message for the model's correction."""
        return "; ".join(v.message for v in self.violations)

    def to_dict(self) -> dict[str, object]:
        """Return the result as a dict for the API."""
        return {
            "ok": self.ok,
            "sql": self.sql,
            "violations": [v.to_dict() for v in self.violations],
            "tables": self.tables,
            "columns": self.columns,
            "functions": self.functions,
            "limit_applied": self.limit_applied,
            "pinned_today": self.pinned_today,
        }


def _function_label(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return type(node).__name__


@lru_cache(maxsize=8)
def allowed_function_classes(extra: tuple[str, ...] = (), dialect: str = DIALECT) -> frozenset[str]:
    """Sqlglot class names (and lower-case names of functions sqlglot does not model) for the allow-list.

    The PostgreSQL samples name the dialect-neutral classes; Oracle adds its own functions, parsed as Oracle SQL.
    """
    labels: set[str] = set()
    batches: list[tuple[str, list[str]]] = [(DIALECT, list(ALLOWED_FUNCTION_SAMPLES.values()))]
    if dialect == "oracle":
        batches.append(("oracle", list(ORACLE_FUNCTION_SAMPLES.values())))
    batches.append((dialect, [f"{name}(x)" for name in extra]))
    for read, samples in batches:
        for sample in samples:
            tree = sqlglot.parse_one(f"SELECT {sample} FROM t", read=read)  # noqa: S608  # constant samples
            for node in tree.find_all(exp.Func):
                labels.add(_function_label(node))
    labels.update(name.lower() for name in extra)
    return frozenset(labels)


@lru_cache(maxsize=1)
def dangerous_function_classes() -> frozenset[str]:
    """Sqlglot class names (and lower-case names) of the functions that are blocked outright."""
    labels: set[str] = set()
    for sample in DANGEROUS_FUNCTION_SAMPLES:
        tree = sqlglot.parse_one(f"SELECT {sample} FROM t", read=DIALECT)  # noqa: S608  # constant samples
        for node in tree.find_all(exp.Func):
            labels.add(_function_label(node))
    return frozenset(labels)


def is_dangerous_function(label: str, display: str) -> bool:
    """Return the label and display name of a function call.

    `label` is the sqlglot class name (or the lower-case name sqlglot does not model), `display` the lower-case
    function name.
    """
    return label in dangerous_function_classes() or display.startswith(
        DANGEROUS_FUNCTION_PREFIXES + ORACLE_DANGEROUS_PREFIXES
    )


def _qualified_call(node: exp.Func) -> str | None:
    """Return the qualified name of a package function call.

    `pkg.fn(...)` / `schema.pkg.fn(...)`: the qualified name, or None for a plain call. sqlglot keeps only `fn` as
    the function's name, so without this check dbms_lock.sleep(5) would look like an unknown function `sleep`.
    """
    parent = node.parent
    if isinstance(parent, exp.Dot) and parent.expression is node:
        return parent.sql().split("(")[0].lower()
    return None


class SQLValidator:
    """Static checks of generated SQL with sqlglot, before anything reaches the database.

    Args:
        schema: Allowed tables and their columns with types (``table`` for the data schema,
            ``schema.table`` for the extra schemas).
        pii: Personal-data columns of each table.
        max_rows: LIMIT enforced on the outermost query.
        data_schema: The primary schema.
        extra_functions: Functions allowed on top of the built-in list.
        today: Pin ``CURRENT_DATE`` / ``NOW()`` to this date (the demo).
        dialect: SQL dialect (``postgres`` or ``oracle``).
        extra_schemas: Other schemas the SQL may read.

    Raises:
        ValueError: Unsupported dialect.
    """

    def __init__(
        self,
        *,
        schema: Mapping[str, Mapping[str, str]],
        pii: Mapping[str, Iterable[str]],
        max_rows: int = 1000,
        data_schema: str = "public",
        extra_functions: Iterable[str] = (),
        today: dt.date | None = None,
        dialect: str = DIALECT,
        extra_schemas: Iterable[str] = (),
    ) -> None:

        if dialect not in SUPPORTED_DIALECTS:
            raise ValueError(f"unsupported SQL dialect {dialect!r} (supported: {sorted(SUPPORTED_DIALECTS)})")
        self.dialect = dialect
        self.schema = {t.lower(): {c.lower(): ty for c, ty in cols.items()} for t, cols in schema.items()}
        self.pii = {t.lower(): {c.lower() for c in cols} for t, cols in pii.items()}
        self.max_rows = max_rows
        self.data_schema = data_schema.lower()
        self.extra_schemas = frozenset(s.lower() for s in extra_schemas) - {self.data_schema}
        self.allowed_functions = allowed_function_classes(tuple(sorted(extra_functions)), dialect)
        self.today = today
        """When set (the demo), CURRENT_DATE / NOW() are pinned to this date so answers are reproducible."""

    # ---- entry point ------------------------------------------------------------------------------------------
    def validate(self, sql: str) -> ValidationResult:
        """Check a query and return the SQL that may run.

        Args:
            sql: The SQL written by the model.

        Returns:
            The verdict: the regenerated SQL (comments removed, LIMIT enforced) and the violations found.
        """
        result = ValidationResult(sql="")
        text = sql.strip().rstrip(";").strip()
        if not text:
            result.violations.append(Violation("empty", "the query is empty", hard=False))
            return result
        try:
            statements = [
                s for s in sqlglot.parse(text, read=self.dialect, error_level=ErrorLevel.RAISE) if s is not None
            ]
        except ParseError as exc:
            message = str(exc).splitlines()[0][:300]
            result.violations.append(Violation("parse_error", f"could not parse the SQL: {message}", hard=False))
            return result
        except Exception as exc:  # sqlglot can raise TokenError and friends
            result.violations.append(Violation("parse_error", f"could not parse the SQL: {exc}"[:300], hard=False))
            return result
        if len(statements) != 1:
            result.violations.append(
                Violation("multiple_statements", f"exactly one statement is allowed, got {len(statements)}")
            )
            return result
        tree = cast("exp.Expression", statements[0])
        self._check_statement(tree, result)
        if result.hard:
            return result
        self._check_tables(tree, result)
        self._check_functions(tree, result)
        if result.hard:
            return result
        self._check_columns(tree, result)
        if result.violations:
            return result
        self._enforce_limit(tree, result)
        if self.today is not None:
            tree = self._pin_today(tree, result)
        result.sql = tree.sql(dialect=self.dialect, comments=False)
        return result

    # ---- checks -----------------------------------------------------------------------------------------------
    def _check_statement(self, tree: exp.Expression, result: ValidationResult) -> None:
        if not isinstance(tree, exp.Query):
            kind = type(tree).__name__.upper()
            result.violations.append(
                Violation("not_select", f"only SELECT queries are allowed (got {kind}); Tally never changes data")
            )
            return
        for node in tree.walk():
            if isinstance(node, DENIED_NODES):
                kind = type(node).__name__.upper()
                result.violations.append(Violation("write_or_ddl", f"{kind} is not allowed inside a read-only query"))
                return

    def _key(self, schema: str, name: str) -> str:
        """The catalog key of a table: bare in the data schema, "schema.table" in an extra schema."""
        return name if not schema or schema == self.data_schema else f"{schema}.{name}"

    def _qualify_schema(self) -> dict[str, object]:
        """The mapping sqlglot resolves columns against: flat with one schema, nested by schema with several."""
        if not self.extra_schemas:
            return cast("dict[str, object]", self.schema)
        nested: dict[str, dict[str, dict[str, str]]] = {self.data_schema: {}}
        for key, columns in self.schema.items():
            schema, _, name = key.rpartition(".")
            nested.setdefault(schema or self.data_schema, {})[name] = columns
        return cast("dict[str, object]", nested)

    def _cte_names(self, tree: exp.Expression) -> set[str]:
        return {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}

    def _check_tables(self, tree: exp.Expression, result: ValidationResult) -> None:
        ctes = self._cte_names(tree)
        seen: list[str] = []
        for table in tree.find_all(exp.Table):
            if isinstance(table.this, exp.Func):
                continue  # table functions such as generate_series(...) are checked as functions
            name = table.name.lower()
            schema = (table.db or "").lower()
            catalog = (table.catalog or "").lower()
            if catalog or schema in SYSTEM_SCHEMAS or name.startswith(SYSTEM_TABLE_PREFIXES):
                result.violations.append(
                    Violation("system_table", f"system catalogs are not allowed: {table.sql(dialect=self.dialect)}")
                )
                continue
            if schema and schema != self.data_schema and schema not in self.extra_schemas:
                allowed = ", ".join(repr(s) for s in sorted({self.data_schema, *self.extra_schemas}))
                result.violations.append(
                    Violation("schema_not_allowed", f"only these schemas may be queried: {allowed}")
                )
                continue
            if not schema and name in ctes:
                continue
            key = self._key(schema, name)
            if key not in self.schema:
                result.violations.append(
                    Violation("unknown_table", f"table {key!r} does not exist or is not allowed", hard=False)
                )
                continue
            if key not in seen:
                seen.append(key)
        result.tables = seen

    def _check_functions(self, tree: exp.Expression, result: ValidationResult) -> None:
        used: list[str] = []
        for node in tree.find_all(exp.Func):
            qualified = _qualified_call(node)
            if qualified is not None:
                result.violations.append(
                    Violation(
                        "function_not_allowed",
                        f"package or schema-qualified call {qualified}() is not allowed in a read-only query",
                    )
                )
                continue
            label = _function_label(node)
            display = str(node.name).lower() if isinstance(node, exp.Anonymous) else (node.sql_name() or label).lower()
            if label not in self.allowed_functions:
                if is_dangerous_function(label, display):
                    result.violations.append(
                        Violation("function_not_allowed", f"function {display}() is not allowed in a read-only query")
                    )
                else:
                    result.violations.append(
                        Violation(
                            "function_not_allowed",
                            f"function {display}() is not on the allow-list; rewrite the query with standard "
                            + DIALECT_HINT[self.dialect],
                            hard=False,
                        )
                    )
            elif display not in used:
                used.append(display)
        result.functions = used

    def _columns_hint(self, tree: exp.Expression, limit: int = 40) -> str:
        """The real columns of the tables the query reads, so the correction is not another guess."""
        lines = []
        for name in dict.fromkeys(self._key((t.db or "").lower(), t.name.lower()) for t in tree.find_all(exp.Table)):
            columns = list(self.schema.get(name, {}))
            if columns:
                more = f", ... ({len(columns) - limit} more)" if len(columns) > limit else ""
                lines.append(f"{name}: {', '.join(columns[:limit])}{more}")
        return ". Available columns: " + "; ".join(lines) if lines else ""

    def _check_columns(self, tree: exp.Expression, result: ValidationResult) -> None:
        explicit = {ident.name.lower() for ident in tree.find_all(exp.Identifier)}
        try:
            qualified = qualify(
                tree.copy(),
                schema=self._qualify_schema(),
                db=self.data_schema if self.extra_schemas else None,
                dialect=self.dialect,
                validate_qualify_columns=True,
                quote_identifiers=False,
                identify=False,
            )
        except OptimizeError as exc:
            message = str(exc).split(". Line:")[0] + self._columns_hint(tree)
            result.violations.append(Violation("unknown_column", message, hard=False))
            return
        except Exception as exc:
            result.violations.append(
                Violation("analysis_error", f"could not analyse the query: {exc}"[:300], hard=False)
            )
            return
        columns: list[str] = []
        for scope in traverse_scope(qualified):
            aliases = self._source_aliases(scope)
            named = {s.lower() for s in getattr(scope.expression, "named_selects", [])}
            projections = list(getattr(scope.expression, "expressions", []))
            for column in scope.columns:
                name = column.name.lower()
                table_alias = column.table.lower()
                if not table_alias:
                    in_projection = any(column is p or column in list(p.find_all(exp.Column)) for p in projections)
                    if not in_projection and name in named:
                        continue  # ORDER BY / GROUP BY an output alias, even one named like a table or CTE
                    if name in aliases:
                        result.violations.append(
                            Violation("whole_row", f"whole-row reference {name!r} is not allowed; select columns")
                        )
                    elif in_projection or name not in named:
                        result.violations.append(
                            Violation("unresolved_column", f"column {name!r} could not be resolved", hard=False)
                        )
                    continue
                source = self._resolve(scope, table_alias)
                if isinstance(source, exp.Table):
                    base = self._key((source.db or "").lower(), source.name.lower())
                    if name in self.pii.get(base, set()):
                        if name in explicit:
                            result.violations.append(
                                Violation("pii_column", f"{base}.{name} is personal data and may not be queried")
                            )
                        else:
                            result.violations.append(
                                Violation(
                                    "pii_via_star",
                                    f"SELECT * on {base} would include personal data ({name}); list the columns needed",
                                    hard=False,
                                )
                            )
                    label = f"{base}.{name}"
                    if label not in columns:
                        columns.append(label)
        # Whole-row references (SELECT c FROM customers c, row_to_json(c)): the qualifier turns them into TableColumn.
        for node in qualified.find_all(exp.TableColumn):
            result.violations.append(
                Violation("whole_row", f"whole-row reference {node.name!r} is not allowed; select columns")
            )
        for scope in traverse_scope(qualified):
            aliases = self._source_aliases(scope)
            named = {s.lower() for s in getattr(scope.expression, "named_selects", [])}
            projections = list(getattr(scope.expression, "expressions", []))
            for column in scope.expression.find_all(exp.Column):
                name = column.name.lower()
                if column.table or name not in aliases or column in scope.columns:
                    continue
                in_projection = any(column is p or column in list(p.find_all(exp.Column)) for p in projections)
                if not in_projection and name in named:
                    continue
                result.violations.append(
                    Violation("whole_row", f"whole-row reference {column.name!r} is not allowed; select columns")
                )
        result.columns = columns
        seen: set[tuple[str, str]] = set()
        result.violations[:] = [
            v
            for v in result.violations
            if (v.code, v.message) not in seen and not seen.add((v.code, v.message))  # type: ignore[func-returns-value]
        ]

    @staticmethod
    def _source_aliases(scope: Scope) -> set[str]:
        aliases: set[str] = set()
        current: Scope | None = scope
        while current is not None:
            aliases.update(alias.lower() for alias in current.sources)
            current = current.parent
        return aliases

    @staticmethod
    def _resolve(scope: Scope, alias: str) -> object:
        current: Scope | None = scope
        while current is not None:
            for key, source in current.sources.items():
                if key.lower() == alias:
                    return source
            current = current.parent
        return None

    def _pin_today(self, tree: exp.Expression, result: ValidationResult) -> exp.Expression:
        assert self.today is not None
        day = self.today.isoformat()

        def replace(node: exp.Expression) -> exp.Expression:
            if isinstance(node, exp.CurrentDate):
                result.pinned_today = True
                return exp.cast(exp.Literal.string(day), exp.DataType.Type.DATE)
            if isinstance(node, (exp.CurrentTimestamp, exp.Localtimestamp, *_ORACLE_NOW)):
                result.pinned_today = True
                return exp.cast(exp.Literal.string(f"{day} 00:00:00+00"), exp.DataType.Type.TIMESTAMPTZ)
            return node

        return tree.transform(replace)

    def _enforce_limit(self, tree: exp.Expression, result: ValidationResult) -> None:
        fetch = tree.args.get("fetch")
        if fetch is not None:
            count = fetch.args.get("count")
            value = _literal_int(count)
            if value is None or value > self.max_rows:
                tree.set("fetch", None)
            else:
                return
        limit = tree.args.get("limit")
        if isinstance(limit, exp.Fetch):
            # FETCH FIRST n ROWS ONLY (sqlglot stores it as the limit): kept when n is a literal within the cap and
            # not a percentage.
            options = limit.args.get("limit_options")
            percent = bool(options and options.args.get("percent"))
            value = _literal_int(limit.args.get("count"))
            if value is not None and value <= self.max_rows and not percent:
                return
        elif limit is not None:
            value = _literal_int(limit.expression)
            if value is not None and value <= self.max_rows:
                return
        tree.set("limit", exp.Limit(expression=exp.Literal.number(self.max_rows)))
        result.limit_applied = self.max_rows


def _literal_int(node: exp.Expression | None) -> int | None:
    if isinstance(node, exp.Literal) and node.is_int:
        return int(node.this)
    return None
