"""Edit a connection's semantic layer from the web UI.

Changes made from the web UI to a connection's semantic layer: which tables are exposed, which columns hold
personal data, the descriptions, synonyms and notes the model reads, and the rules, vocabulary, metrics, views and
joins of the whole layer. The layer stays a YAML document (exportable,
importable); editing it here rewrites it without comments.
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
    (also refused); suggested: the name looks like personal data. No sample values: this is the admin screen.
    """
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
                    "description": column_meta.description if column_meta else "",
                    "comment": column.description if not (column_meta and column_meta.description) else "",
                }
            )
        items.append(
            {
                "name": name,
                "row_count": info.row_count,
                "description": meta.description,
                "comment": "" if meta.description else info.description,
                "synonyms": list(meta.synonyms),
                "notes": list(meta.notes),
                "allowed": meta.allowed,
                "columns": columns,
            }
        )
    return items


def apply_exposure(layer_yaml: str, changes: dict[str, dict[str, Any]]) -> str:
    """Write table exposure and descriptions into the layer.

    Write {table: {"allowed": bool, "pii": [columns], "description": str, "synonyms": [str],
    "notes": [str], "column_descriptions": {column: str}}} into the layer, keeping everything else. A missing or None
    key leaves that part unchanged; an empty description or list removes it.

    A table back to the defaults (allowed, no PII, nothing else described) disappears from `tables:`.
    """
    data: dict[str, Any] = (yaml.safe_load(layer_yaml) if layer_yaml.strip() else None) or {"version": 1}
    tables: dict[str, Any] = data.get("tables") or {}
    for table, change in changes.items():
        entry: dict[str, Any] = dict(tables.get(table) or {})
        columns: dict[str, Any] = {
            name: ({"description": value} if isinstance(value, str) else dict(value or {}))
            for name, value in (entry.get("columns") or {}).items()
        }
        pii = set(change.get("pii", []))
        described: dict[str, str] = change.get("column_descriptions") or {}
        for name in set(columns) | pii | set(described):
            column = columns.setdefault(name, {})
            if name in pii:
                column["pii"] = True
            else:
                column.pop("pii", None)
            if name in described:
                _set_text(column, "description", described[name])
            if not column:
                columns.pop(name)
            elif set(column) == {"description"}:
                columns[name] = column["description"]  # the shorthand the files use
        if change.get("description") is not None:
            _set_text(entry, "description", change["description"])
        for key in ("synonyms", "notes"):
            if change.get(key) is not None:
                items = list(dict.fromkeys(" ".join(s.split()) for s in change[key] if s.strip()))
                if items:
                    entry[key] = items
                else:
                    entry.pop(key, None)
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
    text = _dump(data)
    parse_semantic_layer(text)  # still a valid layer
    return text


def _set_text(entry: dict[str, Any], key: str, value: str) -> None:
    value = " ".join(value.split())
    if value:
        entry[key] = value
    else:
        entry.pop(key, None)


# ---- rules and vocabulary (the "Règles et vocabulaire" screen) ----------------------------------------------------
VOCABULARY_KEYS = ("description", "rules", "synonyms", "metrics", "semantic_views", "joins")


def vocabulary(layer: SemanticLayer) -> dict[str, Any]:
    """The parts of the layer that are not about one table, as plain lists for forms."""
    return {
        "description": layer.description,
        "rules": list(layer.rules),
        "synonyms": [{"term": term, "words": list(words)} for term, words in layer.synonyms.items()],
        "metrics": [
            {
                "name": name,
                "description": m.description,
                "synonyms": list(m.synonyms),
                "view": m.view or "",
                "sql": m.sql,
            }
            for name, m in layer.metrics.items()
        ],
        "semantic_views": [
            {
                "name": name,
                "description": v.description,
                "synonyms": list(v.synonyms),
                "notes": list(v.notes),
                "columns": dict(v.columns),
                "sql": v.sql,
            }
            for name, v in layer.semantic_views.items()
        ],
        "joins": [list(pair) for pair in layer.joins],
    }


def apply_vocabulary(layer_yaml: str, change: dict[str, Any]) -> str:
    """Write rules, vocabulary, metrics, views and joins into the layer.

    Replace the parts given in `change` (same shape as `vocabulary`; a missing or None key is left alone; an empty
    value removes the part), keeping everything else in the layer.
    """
    data: dict[str, Any] = (yaml.safe_load(layer_yaml) if layer_yaml.strip() else None) or {"version": 1}
    values: dict[str, Any] = {}
    if change.get("description") is not None:
        values["description"] = " ".join(change["description"].split())
    if change.get("rules") is not None:
        values["rules"] = _clean(change["rules"])
    if change.get("synonyms") is not None:
        values["synonyms"] = {
            s["term"].strip(): _clean(s["words"])
            for s in change["synonyms"]
            if s["term"].strip() and _clean(s["words"])
        }
    if change.get("metrics") is not None:
        values["metrics"] = {
            _name(m["name"]): _drop_empty({"description": " ".join(m["description"].split()),
                                           "synonyms": _clean(m["synonyms"]), "view": m.get("view") or None,
                                           "sql": m["sql"].strip()})
            for m in change["metrics"]
        }  # fmt: skip
    if change.get("semantic_views") is not None:
        values["semantic_views"] = {
            _name(v["name"]): _drop_empty({"description": " ".join(v["description"].split()),
                                           "synonyms": _clean(v["synonyms"]), "notes": _clean(v["notes"]),
                                           "columns": {k.strip(): " ".join(d.split())
                                                       for k, d in v["columns"].items() if k.strip()},
                                           "sql": v["sql"].strip() + "\n"})
            for v in change["semantic_views"]
        }  # fmt: skip
    if change.get("joins") is not None:
        values["joins"] = [[a.strip(), b.strip()] for a, b in change["joins"] if a.strip() and b.strip()]
    for key, value in values.items():
        if value:
            data[key] = value
        else:
            data.pop(key, None)
    text = _dump(data)
    parse_semantic_layer(text)  # still a valid layer (unknown view of a metric, bad names... raise here)
    return text


def _clean(items: list[str]) -> list[str]:
    return list(dict.fromkeys(" ".join(s.split()) for s in items if s.strip()))


def _name(name: str) -> str:
    name = name.strip()
    if not name.replace("_", "").isalnum():
        raise ValueError(f"name {name!r}: letters, digits and _ only")
    return name


def _drop_empty(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if v or k in ("description", "sql")}


class _Dumper(yaml.SafeDumper):
    pass


def _str(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    style = "|" if "\n" in value.strip("\n") else None  # SQL stays readable in the YAML editor
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _str)


def _dump(data: dict[str, Any]) -> str:
    return yaml.dump(data, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=110)
