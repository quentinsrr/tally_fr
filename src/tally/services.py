"""Wires settings into the database, catalog, retriever, validator, executor, model, store and agent."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

import sqlglot
from sqlglot import exp

from tally.agent.loop import Agent, AgentConfig
from tally.agent.store import InMemoryStore, PostgresStore, SavedQuestion, Store
from tally.backends.oracle import OracleDatabase, OracleExecutor, introspect_oracle
from tally.config import Settings
from tally.db import Database
from tally.eval.benchmark import build_playbook, load_benchmark
from tally.llm.base import ChatModel
from tally.llm.budget import CallLedger, Throttle
from tally.llm.factory import budgeted, build_chat_model
from tally.logging_config import get_logger
from tally.schema.catalog import (
    Catalog,
    introspect,
    merge_schemas,
    schema_layer,
    table_of,
    view_column_types,
    view_samples,
)
from tally.schema.retrieval import EmbedFn, SchemaRetriever
from tally.schema.semantic import EMPTY_LAYER, SemanticLayer, load_semantic_layer
from tally.security import region_scope_enabled
from tally.sql.executor import Executor, ReadOnlyExecutor
from tally.sql.validator import SQLValidator

log = get_logger(__name__)


@dataclass
class Services:
    """Everything a request needs for one database: settings, database, catalog, validator, store, agent."""

    settings: Settings
    db: Database | OracleDatabase
    layer: SemanticLayer
    catalog: Catalog
    retriever: SchemaRetriever
    validator: SQLValidator
    executor: Executor
    llm: ChatModel
    store: Store
    agent: Agent

    def close(self) -> None:
        """Close the database connections."""
        self.db.close()


def load_layer(settings: Settings) -> SemanticLayer:
    """Load the semantic layer of the settings (an empty layer when there is no file).

    Args:
        settings: The settings.

    Returns:
        The layer.
    """
    if settings.semantic_layer_file.exists():
        return load_semantic_layer(settings.semantic_layer_file)
    log.warning("semantic_layer.missing", path=str(settings.semantic_layer_file))
    return EMPTY_LAYER


def build_catalog(db: Database, settings: Settings, layer: SemanticLayer) -> Catalog:
    """Introspect the database and merge it with the semantic layer.

    Args:
        db: The database.
        settings: The settings.
        layer: The semantic layer.

    Returns:
        The catalog.
    """
    with db.reader() as reader:
        view_types = view_column_types(reader, layer)
        samples = view_samples(reader, layer, view_types)
    with db.owner() as owner:
        catalog = introspect(
            owner,
            schema=settings.data_schema,
            reader_role=settings.reader_role,
            layer=layer,
            view_columns=view_types,
            view_sample_values=samples,
        )
        extras = {
            schema: introspect(
                owner, schema=schema, reader_role=settings.reader_role, layer=schema_layer(layer, schema)
            )
            for schema in _extra_schemas(settings)
        }
    return merge_schemas(catalog, extras, layer) if extras else catalog


def _extra_schemas(settings: Settings) -> list[str]:
    """The extra schemas, in the case the catalog uses (Oracle names are upper-case in the dictionary, lower here)."""
    primary = settings.data_schema.lower()
    return list(dict.fromkeys(s.lower() for s in settings.extra_schemas if s.lower() != primary))


def _introspect_oracle_all(conn: Any, settings: Settings, layer: SemanticLayer) -> Catalog:
    catalog = introspect_oracle(conn, schema=settings.data_schema, layer=layer)
    extras = {
        schema: introspect_oracle(conn, schema=schema, layer=schema_layer(layer, schema))
        for schema in _extra_schemas(settings)
    }
    return merge_schemas(catalog, extras, layer) if extras else catalog


def playbook_loader(settings: Settings) -> Any:
    """Return a function that loads the offline model's playbook from the benchmark file, when it exists.

    Args:
        settings: The settings.

    Returns:
        The loader.
    """

    def load() -> dict[str, dict[str, Any]]:
        if settings.benchmark_file.exists():
            return build_playbook(load_benchmark(settings.benchmark_file))
        return {}

    return load


def agent_config(settings: Settings) -> AgentConfig:
    """Build the agent's configuration from the settings.

    Args:
        settings: The settings.

    Returns:
        The configuration.
    """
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
        trace_dir=settings.trace_dir,
        allow_explain=settings.allow_explain,
        allow_execute=settings.allow_execute,
        show_rows=settings.show_rows,
        send_rows_to_model=settings.send_rows_to_model,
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
    """Build the embedding function for retrieval, if embeddings are on.

    Args:
        settings: The settings.

    Returns:
        The function, or None.
    """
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
    layer: SemanticLayer | None = None,
) -> Services:
    """`layer`: the semantic layer itself (from the application database); None = TALLY_SEMANTIC_LAYER_FILE."""
    db: Database | OracleDatabase
    if settings.db_dialect == "oracle":
        db, layer, catalog, executor = _oracle_backend(settings, layer)
    else:
        db, layer, catalog, executor = _postgres_backend(settings, seed_demo, layer)
    return _assemble(settings, db, layer, catalog, executor, llm=llm, store=store, memory_store=memory_store, tag=tag)


def introspect_schema(settings: Settings, layer: SemanticLayer = EMPTY_LAYER) -> Catalog:
    """The catalog of the configured database merged with `layer`, without building the model or the agent."""
    if settings.db_dialect == "oracle":
        oracle = OracleDatabase(
            settings.reader_database_url, schema=settings.data_schema, timezone=layer.reporting.timezone or "UTC"
        )
        try:
            with oracle.reader() as conn:
                return _introspect_oracle_all(conn, settings, layer)
        finally:
            oracle.close()
    db = Database(settings.database_url, settings.resolved_reader_url)
    try:
        return build_catalog(db, settings, layer)
    finally:
        db.close()


def pii_exposure(catalog: Catalog, layer: SemanticLayer) -> list[str]:
    """Personal-data columns the reader account can still read: only the validator stands in the way.

    Not a blocking problem (marking a column is how an administrator hides it first), but the database should
    refuse it too: revoke the column grant on PostgreSQL (`tally setup-reader`), grant a view without it on Oracle.
    """
    return [
        f"tables.{table}.columns.{column}: personal data still readable by the reader account "
        "(only Tally's checks hide it: revoke the column on PostgreSQL, grant a view without it on Oracle)"
        for table, meta in layer.tables.items()
        if meta.allowed and (info := catalog.tables.get(table)) is not None
        for column, column_meta in meta.columns.items()
        if column_meta.pii and info.column(column) is not None
    ]


def layer_problems(catalog: Catalog, layer: SemanticLayer) -> list[str]:
    """References in the semantic layer that the database does not have (typos, renamed or ungranted tables)."""
    problems: list[str] = []
    for table, meta in layer.tables.items():
        info = catalog.tables.get(table)
        if info is None:
            if meta.allowed:
                problems.append(f"tables.{table}: no such table visible to the reader (typo, or no SELECT grant?)")
            continue
        known = {c.name for c in info.columns}
        # A personal-data column the reader cannot see is the intended setup (no SELECT grant), not a typo.
        problems.extend(
            f"tables.{table}.columns.{column}: no such column"
            for column, column_meta in meta.columns.items()
            if column not in known and not column_meta.pii
        )
    hidden = {name for name, meta in layer.tables.items() if not meta.allowed}
    for left, right in layer.joins:
        if {table_of(left), table_of(right)} & hidden:
            continue  # a join to a hidden table is simply unused
        for side in (left, right):
            table, column = side.rsplit(".", 1)
            info = catalog.tables.get(table)
            if info is None or info.column(column) is None:
                problems.append(f"joins: {side} does not exist")
    for name, view in layer.semantic_views.items():
        try:
            used = {
                ".".join(p for p in (t.db, t.name) if p).lower()
                for t in sqlglot.parse_one(view.sql, dialect=layer.dialect).find_all(exp.Table)
            }
        except sqlglot.errors.ParseError as exc:
            problems.append(f"semantic_views.{name}: SQL does not parse ({str(exc).splitlines()[0][:120]})")
            continue
        problems.extend(
            f"semantic_views.{name} reads the hidden table {table}: expose it again or drop the view"
            for table in sorted(used & hidden)
        )
    return problems


def _oracle_backend(
    settings: Settings, layer: SemanticLayer | None = None
) -> tuple[OracleDatabase, SemanticLayer, Catalog, Executor]:
    if settings.region_scope != "*":
        raise RuntimeError("TALLY_REGION_SCOPE (row-level security) is only implemented for PostgreSQL")
    if not settings.reader_database_url:
        raise RuntimeError("TALLY_DB_DIALECT=oracle needs TALLY_READER_DATABASE_URL=oracle://user:pw@host:1521/SERVICE")
    layer = layer if layer is not None else load_layer(settings)
    db = OracleDatabase(settings.reader_database_url, schema=settings.data_schema, timezone=layer.reporting.timezone)
    with db.reader() as conn:
        catalog = _introspect_oracle_all(conn, settings, layer)
    if not catalog.tables:
        log.warning("oracle.no_tables", schema=settings.data_schema, hint="check TALLY_DATA_SCHEMA and the grants")
    executor = OracleExecutor(db, statement_timeout_ms=settings.statement_timeout_ms, max_rows=settings.max_rows)
    return db, layer, catalog, executor


def _postgres_backend(
    settings: Settings, seed_demo: bool | None, layer: SemanticLayer | None = None
) -> tuple[Database, SemanticLayer, Catalog, Executor]:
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
    layer = layer if layer is not None else load_layer(settings)
    catalog = build_catalog(db, settings, layer)
    executor = ReadOnlyExecutor(
        db,
        statement_timeout_ms=settings.statement_timeout_ms,
        max_rows=settings.max_rows,
        region_scope=settings.region_scope,
        data_schema=settings.data_schema,
        timezone=layer.reporting.timezone,
        scoped_role=settings.scoped_reader_role,
    )
    return db, layer, catalog, executor


def _assemble(
    settings: Settings,
    db: Database | OracleDatabase,
    layer: SemanticLayer,
    catalog: Catalog,
    executor: Executor,
    *,
    llm: ChatModel | None,
    store: Store | None,
    memory_store: bool,
    tag: str,
) -> Services:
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
        extra_schemas=_extra_schemas(settings),
        extra_functions=layer.functions.allow,
        today=settings.today,
        dialect=settings.db_dialect,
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
        if memory_store or isinstance(db, OracleDatabase):
            # Tally never writes to the target Oracle database: history and audit stay in memory there.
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
