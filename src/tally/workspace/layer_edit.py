"""Changes made from the web UI to a connection's semantic layer: which tables are exposed, which columns hold
personal data. The layer stays a YAML document (exportable, importable); editing it here rewrites it without comments.
"""

from __future__ import annotations

from typing import Any

import yaml

from tally.schema.catalog import Catalog
from tally.schema.semantic import SemanticLayer, TableMeta, parse_semantic_layer
from tally.schema.skeleton import likely_pii


def all_tables_layer(layer: SemanticLayer) -> SemanticLayer:
    """The same layer with every table allowed, to list what an administrator could expose."""
    tables = {name: meta.model_copy(update={"allowed": True}) for name, meta in layer.tables.items()}
    return layer.model_copy(update={"tables": tables})


def exposure(catalog: Catalog, layer: SemanticLayer) -> list[dict[str, Any]]:
    """Every table the account can read, with its exposure and the personal-data status of each column.

    pii: marked in the layer (refused in queries); granted: false when the account has no SELECT on the column
    (also refused); suggested: the name looks like personal data. No sample values: this is the admin screen."""
    items = []
    for name in sorted(catalog.tables):
        info = catalog.tables[name]
        meta = layer.tables.get(name, TableMeta())
        columns = []
        for column in info.columns:
            column_meta = meta.columns.get(column.name)
            marked = bool(column_meta and column_meta.pii)
            columns.append(
                {
                    "name": column.name,
                    "type": column.type,
                    "primary_key": column.primary_key,
                    "pii": marked,
                    "granted": not (column.pii and not marked),
                    "suggested": likely_pii(name, column.name),
                }
            )
        items.append(
            {
                "name": name,
                "row_count": info.row_count,
                "description": meta.description or info.description,
                "allowed": meta.allowed,
                "columns": columns,
            }
        )
    return items


def apply_exposure(layer_yaml: str, changes: dict[str, dict[str, Any]]) -> str:
    """Write {table: {"allowed": bool, "pii": [columns]}} into the layer, keeping everything else.

    A table back to the defaults (allowed, no PII, nothing else described) disappears from `tables:`."""
    data: dict[str, Any] = (yaml.safe_load(layer_yaml) if layer_yaml.strip() else None) or {"version": 1}
    tables: dict[str, Any] = data.get("tables") or {}
    for table, change in changes.items():
        entry: dict[str, Any] = dict(tables.get(table) or {})
        columns: dict[str, Any] = {
            name: ({"description": value} if isinstance(value, str) else dict(value or {}))
            for name, value in (entry.get("columns") or {}).items()
        }
        pii = set(change.get("pii", []))
        for name in set(columns) | pii:
            column = columns.setdefault(name, {})
            if name in pii:
                column["pii"] = True
            else:
                column.pop("pii", None)
            if not column:
                columns.pop(name)
            elif set(column) == {"description"}:
                columns[name] = column["description"]  # the shorthand the files use
        if columns:
            entry["columns"] = columns
        else:
            entry.pop("columns", None)
        if change.get("allowed", True):
            entry.pop("allowed", None)
        else:
            entry["allowed"] = False
        if entry:
            tables[table] = entry
        else:
            tables.pop(table, None)
    if tables:
        data["tables"] = tables
    else:
        data.pop("tables", None)
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=110)
    parse_semantic_layer(text)  # still a valid layer
    return text
