"""The semantic layer, loaded from YAML and validated.

The semantic layer: table and column descriptions, business rules, metrics, synonyms, join paths, ambiguous terms and
semantic views, loaded from YAML and validated (unknown keys fail at load time).
"""

from __future__ import annotations

import re
import unicodedata
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ColumnMeta(_Strict):
    """What the layer says about a column: its meaning and whether it holds personal data."""

    description: str = ""
    pii: bool = False
    sample: bool = True
    """Show distinct sample values of this column to the model (never done for PII)."""


class TableMeta(_Strict):
    """What the layer says about a table: description, synonyms, notes for the model, exposure and columns."""

    description: str = ""
    synonyms: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    """Instructions for the model, sent with the table ("always exclude is_test_account = 1")."""
    allowed: bool = True
    columns: dict[str, ColumnMeta] = Field(default_factory=dict)

    @field_validator("columns", mode="before")
    @classmethod
    def _column_shorthand(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {k: {"description": v} if isinstance(v, str) else v for k, v in value.items()}
        return value


class SemanticView(_Strict):
    """A reviewed SQL building block the model selects from like a table (expanded into a CTE before validation)."""

    description: str
    synonyms: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    columns: dict[str, str] = Field(default_factory=dict)
    sql: str


class Metric(_Strict):
    """A named calculation the model must reuse as written (e.g. revenue = ``SUM(amount)`` over paid orders)."""

    description: str
    synonyms: list[str] = Field(default_factory=list)
    view: str | None = None
    sql: str


class AmbiguityOption(_Strict):
    """One meaning of an ambiguous term, offered as a button."""

    value: str
    label: str
    clarifies: str
    """Text appended to the question when this option is chosen, e.g. "net revenue after refunds"."""


class Ambiguity(_Strict):
    """A term whose meanings give different numbers (gross or net revenue...): asked about before answering.

    Regular expressions decide when it is triggered and when the question already settles it.
    """

    id: str
    description: str
    triggers: list[str]
    resolved_by: list[str] = Field(default_factory=list)
    question: str
    options: list[AmbiguityOption]
    default: str

    @model_validator(mode="after")
    def _check(self) -> Ambiguity:
        for pattern in [*self.triggers, *self.resolved_by]:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"ambiguity {self.id}: invalid pattern {pattern!r}: {exc}") from exc
        if self.default not in {o.value for o in self.options}:
            raise ValueError(f"ambiguity {self.id}: default {self.default!r} is not one of its options")
        return self

    def triggered_by(self, text: str) -> bool:
        """Tell whether the text uses the ambiguous term.

        Args:
            text: The question.

        Returns:
            True if a trigger pattern matches.
        """
        return _matches(self.triggers, text)

    def resolved_in(self, text: str) -> bool:
        """Tell whether the text already settles the ambiguity.

        Args:
            text: The question.

        Returns:
            True if a resolving pattern matches.
        """
        return _matches(self.resolved_by, text)

    def option(self, value: str) -> AmbiguityOption | None:
        """Return an option by value.

        Args:
            value: The option's value.

        Returns:
            The option, or None.
        """
        return next((o for o in self.options if o.value == value), None)


def strip_accents(text: str) -> str:
    """Remove accents (``période`` -> ``periode``).

    Args:
        text: Any text.

    Returns:
        The text without combining marks.
    """
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def _matches(patterns: list[str], text: str) -> bool:
    """Tell whether a pattern matches the text, with or without accents.

    Patterns are searched in the lower-cased text, with and without its accents, so "periode" in a pattern
    matches "période" in a question, and "séjour" still matches "séjour".
    """
    lowered = text.lower()
    variants = {lowered, strip_accents(lowered)}
    return any(re.search(p, v) for p in patterns for v in variants)


class Reporting(_Strict):
    """How answers are written: time zone, currency, language and the pinned "today"."""

    timezone: str = "UTC"
    currency: str = ""
    """ISO code of the amounts (EUR, USD...). When set, an answer naming another currency is sent back."""
    language: Literal["en", "fr"] = "en"
    """Language of the answers; fr also reads and writes numbers as 1 234,5 and 12,5 %."""
    fiscal_year_start_month: int = 1
    first_data_date: str | None = None
    last_data_date: str | None = None


class FunctionPolicy(_Strict):
    """Functions allowed in the SQL on top of the validator's built-in list."""

    allow: list[str] = Field(default_factory=list)


class SemanticLayer(_Strict):
    """The semantic layer of a database: everything the model reads besides the introspected schema."""

    version: int = 1
    company: str = ""
    description: str = ""
    dialect: str = "postgres"
    reporting: Reporting = Reporting()
    rules: list[str] = Field(default_factory=list)
    synonyms: dict[str, list[str]] = Field(default_factory=dict)
    ambiguities: list[Ambiguity] = Field(default_factory=list)
    semantic_views: dict[str, SemanticView] = Field(default_factory=dict)
    metrics: dict[str, Metric] = Field(default_factory=dict)
    tables: dict[str, TableMeta] = Field(default_factory=dict)
    joins: list[tuple[str, str]] = Field(default_factory=list)
    functions: FunctionPolicy = FunctionPolicy()

    @model_validator(mode="after")
    def _check_references(self) -> SemanticLayer:
        for name, metric in self.metrics.items():
            if metric.view and metric.view not in self.semantic_views:
                raise ValueError(f"metric {name}: unknown semantic view {metric.view!r}")
        for left, right in self.joins:
            for side in (left, right):
                if side.count(".") not in (1, 2):
                    raise ValueError(f"join {left} = {right}: expected table.column or schema.table.column")
        overlap = set(self.semantic_views) & set(self.tables)
        if overlap:
            raise ValueError(f"semantic views shadow tables: {sorted(overlap)}")
        return self

    @cached_property
    def pii_columns(self) -> dict[str, set[str]]:
        """Return the personal-data columns of each table."""
        return {
            table: {name for name, col in meta.columns.items() if col.pii}
            for table, meta in self.tables.items()
            if any(col.pii for col in meta.columns.values())
        }

    def ambiguity(self, ambiguity_id: str) -> Ambiguity | None:
        """Return an ambiguous term by identifier.

        Args:
            ambiguity_id: Its ``id``.

        Returns:
            The ambiguity, or None.
        """
        return next((a for a in self.ambiguities if a.id == ambiguity_id), None)

    def expand_synonyms(self, text: str) -> list[str]:
        """Canonical terms whose synonyms (or the term itself) appear in the text."""
        lowered = f" {text.lower()} "
        found: list[str] = []
        for canonical, words in self.synonyms.items():
            for word in [canonical, *words]:
                stem = re.escape(word.lower().removesuffix("s"))
                if re.search(rf"(?<![a-z0-9]){stem}s?(?![a-z0-9])", lowered):
                    found.append(canonical)
                    break
        return found


EMPTY_LAYER = SemanticLayer()


def load_semantic_layer(path: Path) -> SemanticLayer:
    """Load and validate a semantic layer file.

    Args:
        path: The YAML file.

    Returns:
        The layer.

    Raises:
        ValueError: The file is not a valid layer (unknown keys, bad patterns, dangling references).
    """
    return parse_semantic_layer(path.read_text(encoding="utf-8"))


def parse_semantic_layer(text: str) -> SemanticLayer:
    """A semantic layer from YAML text (a file, or the copy kept in Tally's application database)."""
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ValueError("a semantic layer is a YAML mapping (version, company, tables...)")
    return SemanticLayer.model_validate(data)
