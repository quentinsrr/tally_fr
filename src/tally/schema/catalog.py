"""Schema introspection merged with the semantic layer.

Schema introspection: tables, columns, types, keys, foreign keys, row counts and sample values, merged with the
semantic layer into one catalog that retrieval, prompting and validation share.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from tally.schema.semantic import EMPTY_LAYER, SemanticLayer

SAMPLE_TYPES = {"text", "character", "character varying", "boolean", "smallint"}
MAX_SAMPLE_DISTINCT = 25


@dataclass
class ColumnInfo:
    """A column as Tally knows it: type, keys, personal-data flag, description and sample values."""

    name: str
    type: str
    nullable: bool = True
    primary_key: bool = False
    references: str | None = None
    """"table.column" this column points to (foreign key or semantic-layer join)."""
    description: str = ""
    pii: bool = False
    samples: list[str] = field(default_factory=list)


@dataclass
class TableInfo:
    """A table or semantic view: its columns, row count, description, synonyms and notes for the model."""

    name: str
    columns: list[ColumnInfo]
    row_count: int = 0
    description: str = ""
    synonyms: list[str] = field(default_factory=list)
    is_view: bool = False
    notes: list[str] = field(default_factory=list)
    """Instructions for the model from the semantic layer, shown under the table in the prompt."""
    sql: str = ""
    """Semantic views only: the SELECT that Tally expands as a CTE."""

    def column(self, name: str) -> ColumnInfo | None:
        """Return a column by name.

        Args:
            name: Column name.

        Returns:
            The column, or None.
        """
        return next((c for c in self.columns if c.name == name), None)

    @property
    def visible_columns(self) -> list[ColumnInfo]:
        """Columns the model may see (personal-data columns removed)."""
        return [c for c in self.columns if not c.pii]


@dataclass
class Catalog:
    """Everything Tally knows about a database: tables, semantic views, joins and the semantic layer."""

    tables: dict[str, TableInfo]
    views: dict[str, TableInfo]
    layer: SemanticLayer = EMPTY_LAYER
    joins: list[tuple[str, str]] = field(default_factory=list)

    @property
    def pii(self) -> dict[str, set[str]]:
        """Return the personal-data columns of each table that has some."""
        return {
            t.name: {c.name for c in t.columns if c.pii} for t in self.tables.values() if any(c.pii for c in t.columns)
        }

    def sqlglot_schema(self) -> dict[str, dict[str, str]]:
        """Return the tables the validator may resolve.

        Base tables only (views are expanded into CTEs before validation); PII columns included so that they
        resolve - and are then refused - instead of looking like typos.
        """
        return {t.name: {c.name: c.type for c in t.columns} for t in self.tables.values()}

    def without_semantic_layer(self) -> Catalog:
        """Return the catalog without the semantic layer (ablation).

        The ablation: introspected names, types, keys, row counts and samples only - no descriptions, synonyms,
        metrics, rules or semantic views. PII flags stay (they are a safety setting, not semantics).
        """
        tables = {
            name: TableInfo(
                name=t.name,
                columns=[
                    ColumnInfo(
                        c.name,
                        c.type,
                        c.nullable,
                        c.primary_key,
                        c.references if c.references else None,
                        pii=c.pii,
                        samples=c.samples,
                    )
                    for c in t.columns
                ],
                row_count=t.row_count,
            )
            for name, t in self.tables.items()
        }
        fk_joins = [(f"{t.name}.{c.name}", c.references) for t in tables.values() for c in t.columns if c.references]
        return Catalog(tables=tables, views={}, layer=EMPTY_LAYER, joins=fk_joins)

    def to_json(self) -> dict[str, Any]:
        """Return the catalog as JSON-ready data (for the schema API and the cache file)."""
        return {
            "tables": [asdict(t) for t in self.tables.values()],
            "views": [asdict(v) for v in self.views.values()],
            "joins": [list(j) for j in self.joins],
        }

    def save(self, path: Path) -> None:
        """Write the catalog to a JSON file.

        Args:
            path: Destination file.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_json(), indent=1, default=str), encoding="utf-8")

    @classmethod
    def from_json(cls, data: dict[str, Any], layer: SemanticLayer = EMPTY_LAYER) -> Catalog:
        """Rebuild a catalog from :meth:`to_json` data.

        Args:
            data: The JSON data.
            layer: The semantic layer to attach.

        Returns:
            The catalog.
        """

        def table(raw: dict[str, Any]) -> TableInfo:
            columns = [ColumnInfo(**c) for c in raw.pop("columns")]
            return TableInfo(columns=columns, **raw)

        tables = {t["name"]: table(dict(t)) for t in data["tables"]}
        views = {v["name"]: table(dict(v)) for v in data.get("views", [])}
        joins = [(a, b) for a, b in data.get("joins", [])]
        return cls(tables=tables, views=views, layer=layer, joins=joins)


def introspect(
    conn: psycopg.Connection,
    *,
    schema: str,
    reader_role: str,
    layer: SemanticLayer = EMPTY_LAYER,
    view_columns: dict[str, list[tuple[str, str]]] | None = None,
    view_sample_values: dict[str, dict[str, list[str]]] | None = None,
    sample_values: bool = True,
) -> Catalog:
    """Read the data schema with the owner connection.

    Only tables the reader role may SELECT from are included, and columns the reader may not select are marked PII (the
    database's grants are the source of truth).
    """
    rows = conn.execute(
        """
        SELECT c.table_name, c.column_name, c.data_type, c.is_nullable = 'YES',
               has_column_privilege(%s, quote_ident(c.table_schema) || '.' || quote_ident(c.table_name),
                                    c.column_name, 'SELECT')
        FROM information_schema.columns c
        JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name
        WHERE c.table_schema = %s AND t.table_type = 'BASE TABLE'
        ORDER BY c.table_name, c.ordinal_position
        """,
        (reader_role, schema),
    ).fetchall()
    keys = conn.execute(
        """
        SELECT tc.table_name, kcu.column_name, tc.constraint_type, ccu.table_name, ccu.column_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON kcu.constraint_name = tc.constraint_name AND kcu.table_schema = tc.table_schema
        LEFT JOIN information_schema.constraint_column_usage ccu
          ON ccu.constraint_name = tc.constraint_name AND ccu.table_schema = tc.table_schema
         AND tc.constraint_type = 'FOREIGN KEY'
        WHERE tc.table_schema = %s AND tc.constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY')
        """,
        (schema,),
    ).fetchall()
    primary: set[tuple[str, str]] = set()
    foreign: dict[tuple[str, str], str] = {}
    for table, column, kind, ref_table, ref_column in keys:
        if kind == "PRIMARY KEY":
            primary.add((table, column))
        elif ref_table:
            foreign[(table, column)] = f"{ref_table}.{ref_column}"
    for left, right in layer.joins:
        lt, lc = left.rsplit(".", 1)
        foreign.setdefault((lt, lc), right)

    raw: dict[str, list[ColumnInfo]] = {}
    readable: dict[str, bool] = {}
    for table, column, data_type, nullable, can_select in rows:
        meta = layer.tables.get(table)
        if meta is not None and not meta.allowed:
            continue
        col_meta = meta.columns.get(column) if meta else None
        pii = (not can_select) or bool(col_meta and col_meta.pii)
        readable[table] = readable.get(table, False) or bool(can_select)
        raw.setdefault(table, []).append(
            ColumnInfo(
                name=column,
                type=data_type,
                nullable=bool(nullable),
                primary_key=(table, column) in primary,
                references=foreign.get((table, column)),
                description=col_meta.description if col_meta else "",
                pii=pii,
            )
        )
    counts: dict[str, int] = dict(
        conn.execute(
            "SELECT relname, GREATEST(reltuples, 0)::bigint FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relkind = 'r'",
            (schema,),
        ).fetchall()
    )
    tables: dict[str, TableInfo] = {}
    for table, columns in raw.items():
        if not readable.get(table):
            continue  # the reader cannot see this table at all
        meta = layer.tables.get(table)
        info = TableInfo(
            name=table,
            columns=columns,
            row_count=int(counts.get(table, 0)),
            description=meta.description if meta else "",
            synonyms=list(meta.synonyms) if meta else [],
            notes=list(meta.notes) if meta else [],
        )
        if info.row_count < 1_000_000:
            exact = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table))).fetchone()
            info.row_count = int(exact[0]) if exact else 0
        if sample_values:
            _add_samples(conn, schema, info, layer)
        tables[table] = info

    views: dict[str, TableInfo] = {}
    view_samples = view_sample_values or {}
    for name, view in layer.semantic_views.items():
        typed = dict(view_columns.get(name, [])) if view_columns else {}
        names = list(typed) or list(view.columns)
        views[name] = TableInfo(
            name=name,
            columns=[
                ColumnInfo(
                    name=c,
                    type=typed.get(c, ""),
                    description=view.columns.get(c, ""),
                    samples=view_samples.get(name, {}).get(c, []),
                )
                for c in names
            ],
            description=view.description,
            synonyms=list(view.synonyms),
            notes=list(view.notes),
            is_view=True,
            sql=view.sql.strip(),
        )
    joins = [(f"{t}.{c}", ref) for (t, c), ref in foreign.items() if t in tables and table_of(ref) in tables]
    return Catalog(tables=tables, views=views, layer=layer, joins=sorted(set(joins)))


def _add_samples(conn: psycopg.Connection, schema: str, info: TableInfo, layer: SemanticLayer) -> None:
    meta = layer.tables.get(info.name)
    for column in info.columns:
        col_meta = meta.columns.get(column.name) if meta else None
        if column.pii or column.primary_key or column.references or (col_meta and not col_meta.sample):
            continue
        if column.type not in SAMPLE_TYPES:
            continue
        query = sql.SQL(
            "SELECT {col}::text, count(*) FROM {table} WHERE {col} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {n}"
        ).format(col=sql.Identifier(column.name), table=sql.Identifier(schema, info.name), n=MAX_SAMPLE_DISTINCT + 1)
        values = conn.execute(query).fetchall()
        if 0 < len(values) <= MAX_SAMPLE_DISTINCT:
            column.samples = [str(v[0]) for v in values]


def view_column_types(conn: psycopg.Connection, layer: SemanticLayer) -> dict[str, list[tuple[str, str]]]:
    """Read the output columns and types of the semantic views.

    Output column names and types of each semantic view, from a LIMIT 0 run (as the reader, in a read-only
    transaction, so a broken view definition fails here rather than in front of a user).
    """
    result: dict[str, list[tuple[str, str]]] = {}
    for name, view in layer.semantic_views.items():
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SELECT set_config('tally.region_scope', '*', true)")
            cur.execute(sql.SQL("SELECT * FROM ({}) AS v LIMIT 0").format(sql.SQL(view.sql)))
            columns: list[tuple[str, str]] = []
            for desc in cur.description or []:
                type_info = conn.adapters.types.get(desc.type_code)
                columns.append((desc.name, _pretty_type(type_info.name if type_info else "unknown")))
            result[name] = columns
    return result


def _pretty_type(name: str) -> str:
    return {
        "int4": "integer",
        "int8": "bigint",
        "int2": "smallint",
        "numeric": "numeric",
        "timestamptz": "timestamp with time zone",
        "bool": "boolean",
        "bpchar": "character",
        "varchar": "character varying",
    }.get(name, name)


def view_samples(
    conn: psycopg.Connection, layer: SemanticLayer, view_columns: dict[str, list[tuple[str, str]]]
) -> dict[str, dict[str, list[str]]]:
    """Distinct values of the low-cardinality text columns of each semantic view (run as the reader, read-only)."""
    result: dict[str, dict[str, list[str]]] = {}
    for name, view in layer.semantic_views.items():
        for column, type_ in view_columns.get(name, []):
            if type_ not in SAMPLE_TYPES or column.endswith("_id"):
                continue
            query = sql.SQL(
                "SELECT v.{col}::text, count(*) FROM ({body}) AS v WHERE v.{col} IS NOT NULL GROUP BY 1 "
                "ORDER BY 2 DESC, 1 LIMIT {n}"
            ).format(col=sql.Identifier(column), body=sql.SQL(view.sql), n=MAX_SAMPLE_DISTINCT + 1)
            with conn.transaction(), conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute("SELECT set_config('tally.region_scope', '*', true)")
                cur.execute(query)
                values = cur.fetchall()
            if 0 < len(values) <= MAX_SAMPLE_DISTINCT:
                result.setdefault(name, {})[column] = [str(v[0]) for v in values]
    return result


def table_of(reference: str) -> str:
    """The table of a "table.column" or "schema.table.column" reference."""
    return reference.rsplit(".", 1)[0]


def schema_layer(layer: SemanticLayer, schema: str) -> SemanticLayer:
    """Return the part of the layer about one extra schema.

    The part of `layer` about one extra schema, with its "schema." prefix removed, to introspect that schema
    with the single-schema functions. Semantic views, metrics and rules stay with the primary schema.
    """
    prefix = f"{schema}."
    tables = {name[len(prefix) :]: meta for name, meta in layer.tables.items() if name.startswith(prefix)}
    joins = [
        (left[len(prefix) :], right[len(prefix) :])
        for left, right in layer.joins
        if left.startswith(prefix) and right.startswith(prefix) and left.count(".") == right.count(".") == 2
    ]
    return SemanticLayer(dialect=layer.dialect, reporting=layer.reporting, tables=tables, joins=joins)


def merge_schemas(primary: Catalog, extras: dict[str, Catalog], layer: SemanticLayer) -> Catalog:
    """Merge the catalogs of several schemas into one.

    One catalog for several schemas: the primary schema's tables keep their bare name, the others become
    "schema.table" (what the SQL must write). Joins of the layer between schemas are added once both sides exist.
    """
    tables = dict(primary.tables)
    joins = set(primary.joins)
    for schema, catalog in extras.items():

        def key(reference: str, schema: str = schema) -> str:
            return f"{schema}.{reference}"

        for name, info in catalog.tables.items():
            info.name = key(name)
            for column in info.columns:
                if column.references and column.references.count(".") == 1:
                    column.references = key(column.references)
            tables[info.name] = info
        joins.update((key(a), key(b)) for a, b in catalog.joins)
    for left, right in layer.joins:
        if table_of(left) in tables and table_of(right) in tables:
            joins.add((left, right))
            target = tables[table_of(left)].column(left.rsplit(".", 1)[1])
            if target is not None and target.references is None:
                target.references = right
    return Catalog(tables=tables, views=primary.views, layer=layer, joins=sorted(joins))
