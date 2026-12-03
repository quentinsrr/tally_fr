"""Wires settings into the database, catalog, retriever, validator, executor, model, store and agent."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from tally.agent.loop import Agent, AgentConfig
from tally.agent.store import InMemoryStore, PostgresStore, SavedQuestion, Store
from tally.config import Settings
from tally.db import Database
from tally.eval.benchmark import build_playbook, load_benchmark
from tally.llm.base import ChatModel
from tally.llm.budget import CallLedger, Throttle
from tally.llm.factory import budgeted, build_chat_model
from tally.logging_config import get_logger
from tally.schema.catalog import Catalog, introspect, view_column_types, view_samples
from tally.schema.retrieval import EmbedFn, SchemaRetriever
from tally.schema.semantic import EMPTY_LAYER, SemanticLayer, load_semantic_layer
from tally.security import region_scope_enabled
from tally.sql.executor import ReadOnlyExecutor
from tally.sql.validator import SQLValidator

log = get_logger(__name__)


@dataclass
class Services:
    settings: Settings
    db: Database
    layer: SemanticLayer
    catalog: Catalog
    retriever: SchemaRetriever
    validator: SQLValidator
    executor: ReadOnlyExecutor
    llm: ChatModel
    store: Store
    agent: Agent

    def close(self) -> None:
        self.db.close()


def load_layer(settings: Settings) -> SemanticLayer:
    if settings.semantic_layer_file.exists():
        return load_semantic_layer(settings.semantic_layer_file)
    log.warning("semantic_layer.missing", path=str(settings.semantic_layer_file))
    return EMPTY_LAYER


def build_catalog(db: Database, settings: Settings, layer: SemanticLayer) -> Catalog:
    with db.reader() as reader:
        view_types = view_column_types(reader, layer)
        samples = view_samples(reader, layer, view_types)
    with db.owner() as owner:
        return introspect(
            owner,
            schema=settings.data_schema,
            reader_role=settings.reader_role,
            layer=layer,
            view_columns=view_types,
            view_sample_values=samples,
        )


def playbook_loader(settings: Settings) -> Any:
    def load() -> dict[str, dict[str, Any]]:
        if settings.benchmark_file.exists():
            return build_playbook(load_benchmark(settings.benchmark_file))
        return {}

    return load


def agent_config(settings: Settings) -> AgentConfig:
    return AgentConfig(
        clarify_policy=settings.clarify_policy,
        max_corrections=settings.max_corrections,
        retrieval_mode=settings.retrieval_mode,
        semantic_layer=settings.semantic_layer,
        history_turns=settings.history_turns,
        answer_retries=settings.answer_retries,
        max_plan_cost=settings.max_plan_cost,
        max_plan_rows=settings.max_plan_rows,
        max_tokens=settings.llm_max_tokens,
        temperature=settings.llm_temperature,
        today=settings.effective_today,
        region_scope=settings.region_scope,
    )


def make_agent(
    services_or_parts: Services, *, llm: ChatModel | None = None, store: Store | None = None, **overrides: Any
) -> Agent:
    """Another agent over the same catalog with different settings (used by the ablations and model comparison)."""
    s = services_or_parts
    config = replace(agent_config(s.settings), **overrides)
    catalog = s.catalog if config.semantic_layer else s.catalog.without_semantic_layer()
    retriever = (
        s.retriever
        if config.semantic_layer
        else SchemaRetriever(
            catalog, top_tables=s.settings.retrieval_top_tables, top_metrics=s.settings.retrieval_top_metrics
        )
    )
    return Agent(
        catalog=catalog,
        retriever=retriever,
        validator=s.validator,
        executor=s.executor,
        llm=llm or s.llm,
        answer_llm=None if llm else s.agent.answer_llm,
        store=store or s.store,
        config=config,
    )


def build_embedder(settings: Settings) -> EmbedFn | None:
    if settings.embeddings == "off":
        return None
    if settings.embeddings == "ollama":
        from tally.llm.ollama import OllamaEmbedder

        return OllamaEmbedder(model=settings.resolved_embedding_model, base_url=settings.ollama_base_url)
    from tally.llm.embeddings import OpenRouterEmbedder

    return OpenRouterEmbedder(
        model=settings.resolved_embedding_model,
        api_key=settings.openrouter_api_key,
        base_url=settings.openrouter_base_url,
        cache_dir=settings.llm_cache_dir,
        ledger=CallLedger(settings.llm_ledger, settings.llm_max_calls),
        throttle=Throttle(settings.llm_min_seconds_between_requests),
        require_free=settings.require_free_models,
    )


def build_services(
    settings: Settings,
    *,
    llm: ChatModel | None = None,
    store: Store | None = None,
    seed_demo: bool | None = None,
    memory_store: bool = False,
    tag: str = "app",
) -> Services:
    db = Database(settings.database_url, settings.resolved_reader_url)
    if seed_demo if seed_demo is not None else settings.seed_demo:
        from tally.demo.seed import is_seeded, seed  # the demo is optional: never imported for a real database

        with db.owner() as conn:
            if not is_seeded(conn, settings.data_schema):
                report = seed(
                    conn,
                    schema=settings.data_schema,
                    reader_role=settings.reader_role,
                    reader_password=settings.reader_password,
                    scoped_role=settings.scoped_reader_role,
                    app_schema=settings.app_schema,
                    seed_value=settings.demo_seed,
                    scale=settings.demo_scale,
                    rls=settings.rls,
                )
                log.info("seed.created", total_rows=report.total_rows, seconds=report.seconds)
    if settings.region_scope != "*":
        with db.owner() as conn:
            if not region_scope_enabled(conn, schema=settings.data_schema):
                raise RuntimeError(
                    f"TALLY_REGION_SCOPE={settings.region_scope!r} needs the row-level security policies; "
                    "re-run `tally seed` (or `tally setup-reader`) with TALLY_RLS=true"
                )
    layer = load_layer(settings)
    catalog = build_catalog(db, settings, layer)
    if not settings.semantic_layer:
        catalog = catalog.without_semantic_layer()
    retriever = SchemaRetriever(
        catalog,
        top_tables=settings.retrieval_top_tables,
        top_metrics=settings.retrieval_top_metrics,
        embed=build_embedder(settings),
        embedding_weight=settings.embedding_weight,
    )
    validator = SQLValidator(
        schema=catalog.sqlglot_schema(),
        pii=catalog.pii,
        max_rows=settings.max_rows,
        data_schema=settings.data_schema,
        extra_functions=layer.functions.allow,
        today=settings.today,
    )
    executor = ReadOnlyExecutor(
        db,
        statement_timeout_ms=settings.statement_timeout_ms,
        max_rows=settings.max_rows,
        region_scope=settings.region_scope,
        data_schema=settings.data_schema,
        timezone=layer.reporting.timezone,
        scoped_role=settings.scoped_reader_role,
    )
    model = llm or budgeted(build_chat_model(settings, playbook=playbook_loader(settings)), settings, tag=tag)
    answer_model: ChatModel | None = None
    if llm is None and settings.llm_answer_model and settings.llm_answer_model != settings.resolved_llm_model:
        answer_model = budgeted(
            build_chat_model(settings, model=settings.llm_answer_model, playbook=playbook_loader(settings)),
            settings,
            tag=f"{tag}:answer",
        )
    if store is None:
        if memory_store:
            store = InMemoryStore()
        else:
            pg_store = PostgresStore(db, settings.app_schema)
            pg_store.ensure_schema()
            store = pg_store
    if settings.seed_demo and not store.saved():
        from tally.demo.saved import DEMO_SAVED_QUESTIONS

        for question, description, category in DEMO_SAVED_QUESTIONS:
            store.add_saved(SavedQuestion(question=question, description=description, category=category))
    agent = Agent(
        catalog=catalog,
        retriever=retriever,
        validator=validator,
        executor=executor,
        llm=model,
        answer_llm=answer_model,
        store=store,
        config=agent_config(settings),
    )
    return Services(settings, db, layer, catalog, retriever, validator, executor, model, store, agent)
