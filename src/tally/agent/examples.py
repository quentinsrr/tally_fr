"""Validated SQL examples: questions whose SQL an administrator checked, shown to the model as worked examples.

The examples are the test questions of the database (screen « Évaluation »): each one has a gold SQL that was run
and checked. For a new question, the closest ones (BM25, the same scoring as the schema retrieval) go into the
prompt, so the model starts from a query known to be right instead of writing it from scratch.

An example whose question is the one being asked is never shown: an evaluation run measures the model, not a lookup.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever

from tally.schema.retrieval import BM25, Doc, tokenize


@dataclass(frozen=True)
class SqlExample:
    """A question and the SQL that answers it."""

    question: str
    sql: str


ExampleSource = Callable[[], Sequence[SqlExample]]
"""Returns the current examples of a database (read on each question, so a new test question counts at once)."""


def _key(text: str) -> str:
    return " ".join(tokenize(text))


class ExampleRetriever(BaseRetriever):
    """LangChain retriever over validated examples, ranked by BM25.

    Attributes:
        examples: The examples to search.
        k: Most examples returned.
        min_score: Lowest BM25 score kept, relative to the best one (weak matches would mislead the model).
    """

    examples: list[SqlExample]
    k: int = 3
    min_score: float = 0.35

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun) -> list[Document]:
        asked = _key(query)
        pool = [e for e in self.examples if e.sql.strip() and _key(e.question) != asked]
        if not pool:
            return []
        scores = BM25([Doc("example", str(i), e.question) for i, e in enumerate(pool)]).scores(tokenize(query))
        best = max(scores)
        if best <= 0:
            return []
        ranked = sorted(zip(scores, pool, strict=True), key=lambda pair: -pair[0])
        return [
            Document(page_content=e.question, metadata={"sql": e.sql, "score": round(s / best, 3)})
            for s, e in ranked[: self.k]
            if s / best >= self.min_score
        ]


def examples_text(documents: Sequence[Document]) -> str:
    """Format retrieved examples for the SQL prompt.

    Args:
        documents: Documents returned by :class:`ExampleRetriever`.

    Returns:
        The prompt section, or an empty string when there is none.
    """
    if not documents:
        return ""
    lines = ["VALIDATED EXAMPLES (questions of this database with a checked SQL; adapt, do not copy blindly):"]
    for doc in documents:
        lines.append(f"Q: {doc.page_content}")
        lines.append(f"SQL: {' '.join(str(doc.metadata['sql']).split())}")
    return "\n".join(lines)
