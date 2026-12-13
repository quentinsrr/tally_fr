from dataclasses import dataclass

import pytest

from tally.llm.base import Completion
from tally.llm.fake import FakeModel
from tally.schema.catalog import ColumnInfo, TableInfo
from tally.schema.describe import ProposalError, describe_prompt, propose_description, read_proposal

TABLE = TableInfo(
    "ord_lines",
    [
        ColumnInfo("id", "integer", nullable=False, primary_key=True),
        ColumnInfo("order_id", "integer", references="orders.id"),
        ColumnInfo("qty_cs", "numeric", description="cases"),
    ],
    row_count=1200,
)


def test_the_prompt_holds_the_schema_and_no_data() -> None:
    prompt = describe_prompt(TABLE, ["orders", "customers"])
    assert "Table: ord_lines (1200 rows)" in prompt
    assert "- order_id, integer, references orders.id" in prompt and "- qty_cs, numeric -- cases" in prompt
    assert "Other tables: customers, orders" in prompt


def test_the_proposal_keeps_only_what_fits_the_table() -> None:
    reply = """Voici :
```json
{"description": "Une ligne par article  commandé.",
 "synonyms": ["lignes de commande", "ord_lines", "lignes de commande", "articles"],
 "columns": {"QTY_CS": "Quantité en cartons", "ghost": "n'existe pas", "id": " "}}
```"""
    proposal = read_proposal(reply, TABLE)
    assert proposal == {
        "description": "Une ligne par article commandé.",
        "synonyms": ["lignes de commande", "articles"],
        "column_descriptions": {"qty_cs": "Quantité en cartons"},
    }


@pytest.mark.parametrize("reply", ["pas de JSON", '{"synonyms": []}', '{"description": "  "}', "{not json}"])
def test_an_unusable_reply_is_refused(reply: str) -> None:
    with pytest.raises(ProposalError):
        read_proposal(reply, TABLE)


def test_the_model_is_asked_in_french_with_the_schema() -> None:
    @dataclass
    class Recorder:
        messages: list = None  # type: ignore[assignment]

        def complete(self, messages, *, max_tokens, temperature=0.0):
            self.messages = list(messages)
            return Completion(text='{"description": "ok"}', model="m")

    recorder = Recorder()
    assert propose_description(recorder, TABLE, [])["description"] == "ok"  # type: ignore[arg-type]
    assert "in French" in recorder.messages[0]["content"] and "ord_lines" in recorder.messages[1]["content"]


def test_the_offline_demo_model_proposes_a_description() -> None:
    proposal = propose_description(FakeModel({}), TABLE, [])
    assert "ord_lines" in proposal["description"]
