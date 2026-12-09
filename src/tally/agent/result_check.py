"""Consistency checks between the question, the result and the answer (beyond "the numbers exist in the result").

A query can run, return plausible numbers and still answer another question: "revenue per month in Q3" answered with
one total per region, or an answer that calls a quarterly total "per month" or quotes dollars for euro amounts. The
number check cannot see that, because every number is in the result. These checks look at the *shape* instead:

- result_issues: the grouping the question asks for (per month / par mois, by region / par région, top 10) must
  show up as a column, or as a row count. A miss goes back to the model once, as a correction.
- answer_issues: the answer must not claim a time grain the result does not have, nor use another currency than the
  semantic layer's, nor call a value the highest/lowest when the column holds a larger/smaller one.

They are deliberately conservative (English and French phrasings, known dimensions only): a false alarm costs one
model call, which is slow with a local model.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

# Time grains: how a question asks for them, and the column name fragments that satisfy them.
_GRAINS: dict[str, tuple[str, tuple[str, ...]]] = {
    "day": (
        r"\b(?:per|by|each|every) day\b|\bdaily\b|\bday by day\b|\bpar jour\b|\bjour par jour\b|\bquotidien",
        ("day", "date", "jour"),
    ),
    "week": (
        r"\b(?:per|by|each|every) week\b|\bweekly\b|\bpar semaine\b|\bhebdomadaire",
        ("week", "semaine", "wk"),
    ),
    "month": (
        r"\b(?:per|by|each|every) month\b|\bmonthly\b|\bmonth by month\b|\bpar mois\b|\bmois par mois\b"
        r"|\bchaque mois\b|\bmensuel",
        ("month", "mois", "mon", "period", "periode", "ym"),
    ),
    "quarter": (
        r"\b(?:per|by|each|every) quarter\b|\bquarterly\b|\bpar trimestre\b|\btrimestriel",
        ("quarter", "trimestre", "qtr", "q"),
    ),
    "year": (
        r"\b(?:per|by|each|every) year\b|\byearly\b|\bannual(?:ly)?\b|\bpar an(?:nee)?\b|\bannuel",
        ("year", "annee", "an", "yr", "fy"),
    ),
}
_AVERAGE = re.compile(r"\b(?:average|avg|mean|moyen(?:ne)?s?)\b[^.?!]{0,40}$")
_DIMENSION = re.compile(r"\b(?:by|per|for each|par|pour chaque)\s+([a-z][a-z_]{2,})")
_TOP_N = re.compile(
    r"\btop[\s-]?(\d{1,3})\b|\b(?:first|best|worst|largest|biggest|highest|lowest)\s+(\d{1,3})\b"
    r"|\b(\d{1,3})\s+(?:premier|premiere|meilleur|meilleure|plus grand|plus gros|derniers?|dernieres?)s?\b"
)
_STOPWORDS = frozenset(
    {"the", "a", "an", "each", "every", "le", "la", "les", "l", "un", "une", "des", "du", "de", "chaque", "rapport"}
)
_TIME_WORDS = frozenset(
    {"day", "week", "month", "quarter", "year", "jour", "semaine", "mois", "trimestre", "an", "annee", "date"}
)

# Currencies an answer may name, and how.
_CURRENCY_MARKS: dict[str, tuple[str, ...]] = {
    "USD": ("$", "usd", "dollar"),
    "EUR": ("€", "eur", "euro"),
    "GBP": ("£", "gbp", "pound", "livre sterling"),
    "CHF": ("chf", "swiss franc", "franc suisse"),
    "JPY": ("¥", "jpy", "yen"),
}


def normalize(text: str) -> str:
    """Lower case without accents ("période" -> "periode")."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", normalize(name)) if t]


@dataclass(frozen=True)
class Expectations:
    """What the question implies about the result: time grains and dimensions expected."""

    grains: tuple[str, ...] = ()
    dimensions: tuple[str, ...] = ()
    top_n: int | None = None


def expectations(question: str, known_dimensions: Iterable[str] = ()) -> Expectations:
    """What the result should look like.

    `known_dimensions`: column, table and synonym names of the catalog; a "by <word>" is only checked when the word is
    one of them, so free text ("by the way") is ignored.
    """
    text = normalize(question)
    grains = []
    for grain, (pattern, _) in _GRAINS.items():
        match = re.search(pattern, text)
        if match and not _AVERAGE.search(text[: match.start()]):
            grains.append(grain)
    known = {normalize(d) for d in known_dimensions}
    stems = {k[:5] for k in known if len(k) >= 4}
    dimensions = []
    for match in _DIMENSION.finditer(text):
        word = match.group(1).rstrip("s")
        if word in _STOPWORDS or word in _TIME_WORDS or any(word.startswith(t) for t in ("mon", "quart", "year")):
            continue
        if word in known or word[:5] in stems:
            dimensions.append(word)
    top = _TOP_N.search(text)
    top_n = int(next(g for g in top.groups() if g)) if top else None
    return Expectations(tuple(grains), tuple(dict.fromkeys(dimensions)), top_n)


def has_time_column(columns: Sequence[str], column_types: Sequence[str], grain: str | None = None) -> bool:
    """Tell whether the result has a time column, of the given grain if any.

    Args:
        columns: Column names.
        column_types: Column types.
        grain: Expected grain (day, month...), or None for any.

    Returns:
        True when one is found.
    """
    fragments = _GRAINS[grain][1] if grain else tuple(f for _, frags in _GRAINS.values() for f in frags)
    for index, name in enumerate(columns):
        tokens = _tokens(name)
        if any(f in tokens or (len(f) > 3 and any(t.startswith(f) for t in tokens)) for f in fragments):
            return True
        type_ = normalize(column_types[index]) if index < len(column_types) else ""
        if "date" in type_ or "timestamp" in type_:
            return True
    return False


def result_issues(
    question: str,
    columns: Sequence[str],
    column_types: Sequence[str],
    row_count: int,
    known_dimensions: Iterable[str] = (),
) -> list[str]:
    """Plain-English problems with the shape of the result, for a correction message (empty = consistent)."""
    expected = expectations(question, known_dimensions)
    issues: list[str] = []
    for grain in expected.grains:
        if not has_time_column(columns, column_types, grain):
            issues.append(
                f"the question asks for one row per {grain}, but the result has no {grain} column "
                f"(columns: {', '.join(columns)}); group by the {grain} and return it as a column"
            )
    column_tokens = {t for c in columns for t in _tokens(c)}
    for dimension in expected.dimensions:
        if not any(t.startswith(dimension[:5]) or dimension.startswith(t[:5]) for t in column_tokens if len(t) >= 3):
            issues.append(
                f"the question asks for a breakdown by {dimension}, but no result column names it "
                f"(columns: {', '.join(columns)}); add the {dimension} as a column"
            )
    if expected.top_n is not None and row_count > expected.top_n:
        issues.append(
            f"the question asks for the top {expected.top_n}, but the result has {row_count} rows; "
            f"order by the measure and keep {expected.top_n} rows (FETCH FIRST / LIMIT)"
        )
    return issues


# "highest in March at 1,887": the number that follows such a word (same clause) must be the column's extreme.
_EXTREMES: dict[str, str] = {
    "max": r"\b(?:highest|largest|biggest|greatest|maximum|peak(?:ed)?|plus (?:eleve|elevee|haut|haute|fort|forte|gros|"
    r"grosse|grand|grande|important|importante)s?|maximum|maximal|maximale|record|pic)\b",
    "min": r"\b(?:lowest|smallest|least|minimum|plus (?:bas|basse|faible|petit|petite)s?|minimal|minimale|creux)\b",
}
_CLAUSE_END = re.compile(
    r"[.;!?\n]|,\s+(?:and|while|whereas|but|et|mais|alors)\b|\b(?:and|et|while)\s+(?:the|le|la|les)\b"
)


def extreme_issues(
    answer: str, columns: Sequence[str], rows: Sequence[Sequence[Any]] | None, language: str = "en"
) -> list[str]:
    """Problems with "the highest/lowest ... is N" claims: N matches a numeric column but is not its max/min."""
    from tally.agent.answer_check import extract_numbers  # local: answer_check is the heavier module

    if not rows:
        return []
    numeric: dict[int, list[float]] = {}
    for index in range(len(columns)):
        values = [_number(row[index]) for row in rows if index < len(row)]
        if values and all(v is not None for v in values):
            numeric[index] = [v for v in values if v is not None]
    if not numeric:
        return []
    text = normalize(answer)
    issues: list[str] = []
    for kind, pattern in _EXTREMES.items():
        for match in re.finditer(pattern, text):
            rest = text[match.end() : match.end() + 80]
            end = _CLAUSE_END.search(rest)
            numbers = extract_numbers(rest[: end.start()] if end else rest, language)
            numbers = [n for n in numbers if not n.percent]
            if not numbers:
                continue
            claimed = numbers[0]
            tolerance = claimed.unit + 1e-9
            matched = [i for i, vals in numeric.items() if any(abs(abs(v) - claimed.value) <= tolerance for v in vals)]
            if not matched:
                continue  # not a value of the result (the number check deals with it)
            extreme = {i: (max(vals) if kind == "max" else min(vals)) for i, vals in numeric.items() if i in matched}
            if all(abs(value - claimed.value) > tolerance for value in extreme.values()):
                index = matched[0]
                word = "highest" if kind == "max" else "lowest"
                issues.append(
                    f"the answer calls {claimed.text} the {word} value, but the {word} {columns[index]} in the result "
                    f"is {extreme[index]:g}"
                )
    return issues


def _number(cell: Any) -> float | None:
    if isinstance(cell, bool) or cell is None:
        return None
    try:
        return float(cell)
    except (TypeError, ValueError):
        return None


def answer_issues(
    answer: str,
    columns: Sequence[str],
    column_types: Sequence[str],
    currency: str = "",
    rows: Sequence[Sequence[Any]] | None = None,
    language: str = "en",
) -> list[str]:
    """Problems with what the answer claims about the result (empty = consistent)."""
    text = normalize(answer)
    issues: list[str] = []
    for grain, (pattern, _) in _GRAINS.items():
        if re.search(pattern, text) and not has_time_column(columns, column_types, grain):
            issues.append(
                f"the answer speaks of values per {grain}, but the result has no {grain} column: these are totals "
                "over the whole period"
            )
    expected = currency.upper()
    if expected:
        for code, marks in _CURRENCY_MARKS.items():
            if code == expected:
                continue
            if any((m in answer) if not m.isalpha() else re.search(rf"\b{re.escape(m)}s?\b", text) for m in marks):
                issues.append(f"the answer uses {code}, but amounts are in {expected}")
    issues.extend(extreme_issues(answer, columns, rows, language))
    return issues
