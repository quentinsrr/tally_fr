"""Semantic layer tooling (skeleton, template, validation against the catalog) and the French pass (no database)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from tally.agent.answer_check import check_answer, extract_numbers, template_answer
from tally.agent.prompts import GENERATE_SYSTEM, answer_user_message
from tally.agent.result_check import answer_issues
from tally.schema.catalog import Catalog
from tally.schema.retrieval import tokenize
from tally.schema.semantic import SemanticLayer, load_semantic_layer
from tally.schema.skeleton import likely_pii, skeleton_yaml
from tally.services import layer_problems

ROOT = Path(__file__).resolve().parents[1]
CATALOG = Catalog.from_json(json.loads((ROOT / "tests" / "fixtures" / "catalog.json").read_text()))
TEMPLATE = ROOT / "configs" / "semantic_layer.template.yaml"


# ---- skeleton and template ---------------------------------------------------------------------------------------
def test_skeleton_is_a_valid_layer_with_pii_guessed_and_never_sampled(tmp_path: Path) -> None:
    text = skeleton_yaml(CATALOG, schema="public", dialect="postgres")
    path = tmp_path / "layer.yaml"
    path.write_text(text, encoding="utf-8")
    layer = load_semantic_layer(path)
    assert set(layer.tables) == set(CATALOG.tables)
    assert layer.tables["customers"].columns["email"].pii
    assert not layer.tables["orders"].columns["status"].pii
    assert layer.reporting.language == "fr" and layer.reporting.currency == "EUR"
    email_line = next(line for line in text.splitlines() if line.strip().startswith("email:"))
    assert "À VÉRIFIER" in email_line and "@" not in email_line and "valeurs" not in email_line
    assert layer_problems(CATALOG, layer) == []


@pytest.mark.parametrize(
    ("table", "column", "expected"),
    [
        ("patients", "ipp", True),
        ("patients", "nom", True),
        ("patients", "date_naissance", True),
        ("customers", "name", True),
        ("products", "name", False),
        ("sejours", "nir", True),
        ("contacts", "telephone", True),
        ("orders", "status", False),
        ("unites", "libelle", False),
        ("orders", "shipping_address", True),
    ],
)
def test_likely_pii(table: str, column: str, expected: bool) -> None:
    assert likely_pii(table, column) is expected


def test_template_loads_and_its_ambiguity_ignores_accents() -> None:
    layer = load_semantic_layer(TEMPLATE)
    assert layer.dialect == "oracle" and layer.reporting.language == "fr"
    ambiguity = layer.ambiguities[0]
    assert ambiguity.triggered_by("Combien de séjours en mars ?")
    assert ambiguity.triggered_by("combien de sejours en mars")
    assert ambiguity.resolved_in("les entrées de mars") and ambiguity.resolved_in("les entrees de mars")
    assert not ambiguity.resolved_in("combien de séjours en mars")


def test_layer_problems_name_what_the_database_lacks() -> None:
    layer = SemanticLayer.model_validate(
        {
            "tables": {
                "custmers": {"description": "typo"},
                "orders": {"columns": {"statuss": "typo"}},
                "old_stuff": {"allowed": False},
            },
            "joins": [["orders.nope", "customers.id"]],
        }
    )
    problems = layer_problems(CATALOG, layer)
    assert any(p.startswith("tables.custmers") for p in problems)
    assert any("orders.columns.statuss" in p for p in problems)
    assert any("orders.nope" in p for p in problems)
    assert not any("old_stuff" in p for p in problems)


def test_generic_prompt_has_no_demo_business_rules() -> None:
    for word in ("USD", "test-account", "soft-deleted", "refunds", "street address"):
        assert word not in GENERATE_SYSTEM


# ---- French --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "value", "percent"),
    [
        ("1 812,50 €", 1812.5, False),
        ("1 812 €", 1812.0, False),
        ("12,5 %", 12.5, True),
        ("1,2 M€", 1_200_000.0, False),
        ("3 millions", 3_000_000.0, False),
        ("1,812", 1.812, False),
    ],
)
def test_french_numbers(text: str, value: float, percent: bool) -> None:
    (number,) = extract_numbers(text, "fr")
    assert number.value == pytest.approx(value) and number.percent is percent


def test_english_numbers_unchanged() -> None:
    assert [n.value for n in extract_numbers("1,812 and 12.5%")] == [1812.0, 12.5]


def test_french_answer_is_checked_in_french() -> None:
    rows = [["EU", 1812.5, 0.125]]
    columns = ["region_code", "revenue", "taux_annulation"]
    ok = check_answer("L'Europe a réalisé 1 812,50 € avec un taux d'annulation de 12,5 %.", rows, columns=columns,
                      language="fr")  # fmt: skip
    assert ok.ok, ok.unsupported
    wrong = check_answer("L'Europe a réalisé 2 000 €.", rows, columns=columns, language="fr")
    assert not wrong.ok and wrong.unsupported == ["2 000"]


def test_french_template_answer_passes_its_own_checks() -> None:
    columns, rows = ["unite_code", "mois", "chiffre_affaires", "taux_ambulatoire"], [["CARDIO", 7, 1812.5, 0.125]]
    answer = template_answer(columns, rows, 1, False, "EUR", "fr")
    assert answer.startswith("Résultat :") and "1 812,50 €" in answer and "12,5 %" in answer
    assert check_answer(answer, rows, columns=columns, language="fr").ok
    assert answer_issues(answer, columns, ["text", "integer", "numeric", "numeric"], "EUR") == []
    many = template_answer(columns, rows * 5, 5, True, "EUR", "fr")
    assert "5 lignes, tronqué ; 3 premières affichées" in many
    assert template_answer(columns, [], 0, False, language="fr") == "Aucune ligne ne correspond à la question."


def test_answer_prompt_asks_for_french() -> None:
    message = answer_user_message(
        question="q", explanation="e", columns=["n"], rows=[[1]], row_count=1, truncated=False, language="fr"
    )
    assert "French" in message
    assert "LANGUAGE" not in answer_user_message(
        question="q", explanation="e", columns=["n"], rows=[[1]], row_count=1, truncated=False
    )


def test_tokenize_french_questions() -> None:
    assert tokenize("Nombre de séjours par unité médicale en 2026") == ["nombre", "sejour", "unite", "medicale", "2026"]
    assert tokenize("Quelle est la durée moyenne des séjours ?") == ["duree", "moyenne", "sejour"]


def test_skeleton_round_trips_through_yaml_safely() -> None:
    data = yaml.safe_load(skeleton_yaml(CATALOG, schema="public", dialect="postgres"))
    assert data["rules"] == [] and data["functions"] == {"allow": []}


def test_benchmark_template_loads() -> None:
    from tally.eval.benchmark import load_benchmark

    items = load_benchmark(ROOT / "configs" / "benchmark.template.yaml")
    assert {i.expect for i in items} == {"answer", "clarify", "block"}
    assert any(i.follow_up_of for i in items) and any(i.order_matters for i in items)


def test_step_titles_are_translated_for_a_french_layer() -> None:
    from tally.agent.i18n import translate_title

    assert translate_title("SQL corrected (attempt 2)", "fr") == "SQL corrigé (essai 2)"
    assert translate_title("12 rows in 35 ms", "fr") == "12 lignes en 35 ms"
    assert translate_title("1 rows in 3 ms", "fr") == "1 ligne en 3 ms"
    assert translate_title("Blocked by the cost guard", "fr") == "Bloqué par le contrôle du coût"
    assert translate_title("Found paid_orders, orders", "fr") == "Trouvé : paid_orders, orders"
    assert translate_title("Chart: bar", "fr") == "Graphique : barres"
    assert translate_title("Validation passed", "en") == "Validation passed"
    assert translate_title("Something new", "fr") == "Something new"
