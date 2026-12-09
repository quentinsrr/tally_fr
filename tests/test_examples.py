"""Validated SQL examples: retrieval (LangChain retriever over BM25) and their place in the SQL prompt."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tally.agent.examples import ExampleRetriever, SqlExample, examples_text
from tests.conftest import ScriptedModel, sql_reply

EXAMPLES = [
    SqlExample("Chiffre d'affaires par région en mars", "SELECT region, SUM(ca) FROM ventes GROUP BY region"),
    SqlExample("Nombre de clients actifs", "SELECT COUNT(*) FROM clients WHERE actif = 1"),
    SqlExample("Top 5 des produits les plus vendus", "SELECT produit FROM ventes FETCH FIRST 5 ROWS ONLY"),
]


def test_returns_the_closest_examples_first() -> None:
    docs = ExampleRetriever(examples=EXAMPLES).invoke("chiffre d'affaires par regions en avril")
    assert docs[0].page_content == "Chiffre d'affaires par région en mars"
    assert docs[0].metadata["sql"].startswith("SELECT region")


def test_never_shows_the_question_being_asked() -> None:
    docs = ExampleRetriever(examples=EXAMPLES).invoke("Nombre de clients actifs ?")
    assert all(d.page_content != "Nombre de clients actifs" for d in docs)


def test_nothing_when_no_word_matches() -> None:
    assert ExampleRetriever(examples=EXAMPLES).invoke("météo demain") == []
    assert examples_text([]) == ""


@pytest.mark.db
def test_examples_go_into_the_sql_prompt(agent_factory: Callable[..., tuple[Any, ScriptedModel]]) -> None:
    agent, model = agent_factory([sql_reply("SELECT COUNT(*) AS n FROM orders"), "There are orders."])
    agent.example_source = lambda: [SqlExample("How many orders were placed?", "SELECT COUNT(*) FROM orders")]
    steps: list[str] = []
    agent.run("How many orders are there?", emit=lambda event, data: steps.append(data.get("kind", event)))
    prompt = model.prompts[0][1]["content"]
    assert "VALIDATED EXAMPLES" in prompt and "SQL: SELECT COUNT(*) FROM orders" in prompt
    assert steps[:2] == ["retrieval", "examples"]
