"""Descriptions of a table proposed by the model, for an administrator to review before saving.

The model sees the schema only (table and column names, types, keys, the database's own comments, the names of the
other tables): no data. It proposes a description of the table, a few synonyms and a short description per column.
Nothing is saved here: the Tables screen fills its form with the proposal, the administrator corrects it and saves.
"""

from __future__ import annotations

import json
import re
from typing import Any

from tally.llm.base import ChatModel
from tally.schema.catalog import TableInfo

DESCRIBE_SYSTEM = """You document a database for business users who ask questions in plain language.
From the schema of one table (no data), write in {language}:
- "description": one or two sentences: what one row is, and what the table is used for;
- "synonyms": up to 6 words users may say for this table (business words, not the table name itself);
- "columns": for each column whose meaning is not obvious from its name, a short description (unit, codes,
  what NULL means when you can tell). Skip obvious columns such as id or created_at.
Only state what the names, types, keys and comments support; when unsure, write a cautious description
("probablement …"). Reply with one JSON object and nothing else:
{{"description": "...", "synonyms": ["..."], "columns": {{"column_name": "..."}}}}"""
"""Marker the offline demo model recognises (it proposes a canned description)."""

LANGUAGES = {"fr": "French", "en": "English"}


class ProposalError(ValueError):
    """The model's reply could not be read as a proposal."""


def describe_prompt(table: TableInfo, others: list[str]) -> str:
    """The schema of the table as the model sees it.

    Args:
        table: The table, with its columns.
        others: Names of the other tables of the database (context).

    Returns:
        The user message.
    """
    lines = [f"Table: {table.name} ({table.row_count} rows)"]
    if table.description:
        lines.append(f"Database comment: {table.description}")
    lines.append("Columns:")
    for column in table.columns:
        parts = [column.name, column.type]
        if column.primary_key:
            parts.append("primary key")
        if column.references:
            parts.append(f"references {column.references}")
        if not column.nullable:
            parts.append("not null")
        line = "- " + ", ".join(parts)
        if column.description:
            line += f" -- {column.description}"
        lines.append(line)
    if others:
        lines.append("Other tables: " + ", ".join(sorted(others)[:80]))
    return "\n".join(lines)


def propose_description(llm: ChatModel, table: TableInfo, others: list[str], language: str = "fr") -> dict[str, Any]:
    """Ask the model for a description of the table.

    Args:
        llm: The model.
        table: The table.
        others: Names of the other tables.
        language: Language of the descriptions (``fr`` or ``en``).

    Returns:
        ``description``, ``synonyms`` and ``column_descriptions`` (existing columns only).

    Raises:
        ProposalError: The reply was not a usable proposal.
    """
    system = DESCRIBE_SYSTEM.format(language=LANGUAGES.get(language, "French"))
    reply = llm.complete(
        [{"role": "system", "content": system}, {"role": "user", "content": describe_prompt(table, others)}],
        max_tokens=1500,
        temperature=0,
    ).text
    return read_proposal(reply, table)


def read_proposal(reply: str, table: TableInfo) -> dict[str, Any]:
    """Read the model's JSON, keeping only what fits the table.

    Args:
        reply: The model's reply.
        table: The table described.

    Returns:
        The cleaned proposal.

    Raises:
        ProposalError: No JSON object, or no description in it.
    """
    match = re.search(r"\{.*\}", reply, re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("description"), str) or not data["description"].strip():
        raise ProposalError("the model's reply is not a usable description")
    names = {c.name.lower(): c.name for c in table.columns}
    raw_columns, raw_synonyms = data.get("columns"), data.get("synonyms")
    columns: dict[Any, Any] = raw_columns if isinstance(raw_columns, dict) else {}
    synonyms: list[Any] = raw_synonyms if isinstance(raw_synonyms, list) else []
    clean = [" ".join(str(s).split())[:120] for s in synonyms if str(s).strip()]
    return {
        "description": " ".join(data["description"].split())[:2000],
        "synonyms": [s for s in dict.fromkeys(clean) if s.lower() != table.name.lower()][:6],
        "column_descriptions": {
            names[str(k).lower()]: " ".join(str(v).split())[:1000]
            for k, v in columns.items()
            if str(k).lower() in names and str(v).strip()
        },
    }
