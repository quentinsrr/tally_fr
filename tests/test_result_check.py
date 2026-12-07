"""Question / result / answer consistency checks (no database)."""

from __future__ import annotations

import pytest

from tally.agent.result_check import answer_issues, expectations, has_time_column, result_issues

DIMENSIONS = {"region", "region_code", "customer", "product", "category", "channel"}


@pytest.mark.parametrize(
    ("question", "grains"),
    [
        ("What was the paid revenue per month in the third quarter of 2026, by region?", ("month",)),
        ("Show monthly net revenue for the last 12 months", ("month",)),
        ("Chiffre d'affaires par mois en 2026", ("month",)),
        ("Évolution mensuelle des ventes", ("month",)),
        ("Nombre de commandes par trimestre et par an", ("quarter", "year")),
        ("Average revenue per month in 2025", ()),  # one number, not a series
        ("Chiffre d'affaires moyen par mois", ()),
        ("What was revenue last quarter?", ()),
        ("Daily orders in September", ("day",)),
    ],
)
def test_time_grains(question: str, grains: tuple[str, ...]) -> None:
    assert expectations(question).grains == grains


def test_dimensions_only_when_known() -> None:
    assert expectations("Revenue by region and by channel", DIMENSIONS).dimensions == ("region", "channel")
    assert expectations("Ventes par région", DIMENSIONS).dimensions == ("region",)
    assert expectations("Revenue by the way of a miracle", DIMENSIONS).dimensions == ()
    assert expectations("Revenue by month", DIMENSIONS).dimensions == ()


def test_top_n() -> None:
    assert expectations("Top 10 products by units").top_n == 10
    assert expectations("Les 5 meilleurs clients").top_n == 5
    assert expectations("Which product sold most?").top_n is None


def test_regression_quarter_total_returned_for_a_monthly_question() -> None:
    """Seen with qwen2.5-coder:14b on Oracle: per-region totals for a "per month ... by region" question."""
    question = "What was the paid revenue per month in the third quarter of 2026, by region?"
    issues = result_issues(question, ["region_code", "revenue"], ["character varying", "numeric"], 2, DIMENSIONS)
    assert len(issues) == 1 and "month" in issues[0]
    fixed = result_issues(
        question, ["month", "region_code", "revenue"], ["date", "character varying", "numeric"], 6, DIMENSIONS
    )
    assert fixed == []


def test_time_column_by_name_or_type() -> None:
    assert has_time_column(["mois", "ca"], ["character varying", "numeric"], "month")
    assert has_time_column(["order_month", "n"], ["text", "integer"], "month")
    assert has_time_column(["d", "n"], ["date (with time of day)", "integer"], "month")
    assert not has_time_column(["region_code", "revenue"], ["text", "numeric"], "month")
    assert not has_time_column(["amount_eur"], ["numeric"], "year")  # "an" is not a prefix match


def test_missing_dimension_and_too_many_rows() -> None:
    issues = result_issues("Revenue by region", ["revenue"], ["numeric"], 1, DIMENSIONS)
    assert issues and "region" in issues[0]
    assert result_issues("Top 3 products", ["product", "units"], ["text", "integer"], 10, DIMENSIONS)
    assert result_issues("Top 3 products", ["product", "units"], ["text", "integer"], 3, DIMENSIONS) == []


def test_answer_claims_a_grain_the_result_lacks() -> None:
    columns, types = ["region_code", "revenue"], ["text", "numeric"]
    claim = "The EU region generated 1,812 in paid revenue per month."
    assert answer_issues(claim, columns, types)
    assert answer_issues("Le CA mensuel de l'EU est de 1 812.", columns, types)
    assert answer_issues("The EU region generated 1,812 in Q3.", columns, types) == []


def test_answer_currency() -> None:
    columns, types = ["region_code", "revenue"], ["text", "numeric"]
    assert answer_issues("EU made $1,812.", columns, types, "EUR") == ["the answer uses USD, but amounts are in EUR"]
    assert answer_issues("EU made 1,812 dollars.", columns, types, "EUR")
    assert answer_issues("EU made 1 812 €.", columns, types, "EUR") == []
    assert answer_issues("EU made 1,812 euros.", columns, types, "EUR") == []
    assert answer_issues("EU made $1,812.", columns, types, "") == []  # no currency declared: not checked


def test_template_answer_uses_the_declared_currency() -> None:
    from tally.agent.answer_check import template_answer

    columns, rows = ["region_code", "month", "revenue"], [["EU", 7, 575.0]]
    eur = template_answer(columns, rows, 1, False, "EUR")
    assert "€575.00" in eur and "$" not in eur
    assert answer_issues(eur, columns, ["text", "integer", "numeric"], "EUR") == []
    assert "$575.00" in template_answer(columns, rows, 1, False)  # no currency declared: the old behaviour


def test_extreme_claims_must_match_the_column_extreme() -> None:
    columns, types = ["month", "revenue"], ["date", "numeric"]
    rows = [("2026-01-01", 1952), ("2026-03-01", 1887), ("2026-07-01", 1741)]
    wrong = (
        "Revenue was 1,952 EUR in January, with the highest in March at 1,887 EUR and the lowest in July at 1,741 EUR."
    )
    issues = answer_issues(wrong, columns, types, "EUR", rows)
    assert len(issues) == 1 and "highest" in issues[0] and "1952" in issues[0]
    right = "Revenue peaked in January at 1,952 EUR; the lowest month was July at 1,741 EUR."
    assert answer_issues(right, columns, types, "EUR", rows) == []
    assert answer_issues("Le mois le plus élevé est mars avec 1 887 €.", columns, types, "EUR", rows, "fr")
    assert answer_issues("Le plus faible : juillet, 1 741 €.", columns, types, "EUR", rows, "fr") == []
    # A number that is not in the result, or no rows: left to the number check.
    assert answer_issues("The highest was 5,000.", columns, types, "", rows) == []
    assert answer_issues(wrong, columns, types, "EUR") == []
