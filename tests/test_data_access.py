"""What Tally may do with the data: SQL generator mode, rows hidden from the user, rows kept from the model."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.conftest import ScriptedModel, sql_reply
from tests.test_agent import NET_BY_REGION as COUNT_BY_REGION

pytestmark = pytest.mark.db

Factory = Callable[..., tuple[Any, ScriptedModel]]


def run(agent: Any, question: str, **kwargs: Any) -> tuple[Any, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []
    result = agent.run(question, emit=lambda event, data: events.append({"event": event, **data}), **kwargs)
    return result, events


def test_sql_only_writes_and_checks_but_never_runs(agent_factory: Factory, monkeypatch: pytest.MonkeyPatch) -> None:
    agent, model = agent_factory([sql_reply(COUNT_BY_REGION, explanation="Commandes par région.")])
    monkeypatch.setattr(agent.executor, "execute", lambda sql: pytest.fail("the query must not run"))
    result, _ = run(agent, "What was net revenue by region last calendar quarter?", sql_only=True)
    assert result.status == "answered" and result.sql == COUNT_BY_REGION and result.rows == []
    assert result.answer == "Commandes par région." and result.answer_source == "sql_only"
    assert result.data == {"executed": False, "rows_shown": False, "rows_to_model": False}
    assert len(model.prompts) == 1 and result.chart is None


def test_pure_generator_does_not_touch_the_database(agent_factory: Factory, monkeypatch: pytest.MonkeyPatch) -> None:
    agent, _ = agent_factory([sql_reply(COUNT_BY_REGION)], allow_explain=False, allow_execute=False)
    monkeypatch.setattr(agent.executor, "explain", lambda sql: pytest.fail("no EXPLAIN either"))
    monkeypatch.setattr(agent.executor, "execute", lambda sql: pytest.fail("the query must not run"))
    result, _ = run(agent, "What was net revenue by region last calendar quarter?")
    assert result.status == "answered" and result.answer_source == "sql_only" and result.db_ms == 0


def test_hidden_rows_reach_neither_the_user_nor_the_model(agent_factory: Factory) -> None:
    agent, model = agent_factory(
        [sql_reply(COUNT_BY_REGION), sql_reply(COUNT_BY_REGION + " LIMIT 2")],
        show_rows=False,
        send_rows_to_model=False,
    )
    result, events = run(agent, "What was net revenue by region last calendar quarter?")
    assert result.status == "answered" and result.row_count == 5 and result.rows == [] and result.chart is None
    assert result.answer.startswith("The query returns 5 row(s)") and result.answer_source == "local"
    assert len(model.prompts) == 1  # no answer call: the model never saw a value
    assert all(not e.get("detail", {}).get("rows") for e in events) and all(e.get("kind") != "chart" for e in events)
    follow, _ = run(agent, "only the top 2", conversation_id=result.conversation_id)
    assert "first rows" not in model.prompts[1][1]["content"] and follow.rows == []


def test_rows_shown_but_kept_from_the_model(agent_factory: Factory) -> None:
    agent, model = agent_factory([sql_reply(COUNT_BY_REGION), sql_reply(COUNT_BY_REGION)], send_rows_to_model=False)
    result, _ = run(agent, "What was net revenue by region last calendar quarter?")
    assert result.rows and result.answer.startswith("Result:") and result.answer_source == "local"
    assert len(model.prompts) == 1
    run(agent, "and again", conversation_id=result.conversation_id)
    prompt = model.prompts[1][1]["content"]
    assert "first rows" not in prompt and "Answer:" not in prompt
