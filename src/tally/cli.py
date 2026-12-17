"""Command line: tally seed | ask | schema | validate | setup-reader | serve | mcp | eval ..."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.syntax import Syntax
from rich.table import Table

from tally.config import DEFAULT_READER_PASSWORD, Settings, load_settings
from tally.logging_config import configure_logging

app = typer.Typer(help="Tally: ask your database questions in plain English.", no_args_is_help=True)
eval_app = typer.Typer(help="Evaluation runs (results go to TALLY_RESULTS_DIR).", no_args_is_help=True)
app.add_typer(eval_app, name="eval")
console = Console()
err = Console(stderr=True)


def _settings(**overrides: Any) -> Settings:
    settings = load_settings()  # read the environment now (not the process-wide cached settings)
    configure_logging(settings.log_level, settings.log_format)
    return settings.model_copy(update={k: v for k, v in overrides.items() if v is not None})


def _split(value: str | None) -> list[str] | None:
    return [v.strip() for v in value.split(",") if v.strip()] if value is not None else None


# ---- data ---------------------------------------------------------------------------------------------------
@app.command()
def seed(
    reset: Annotated[bool, typer.Option(help="Drop and recreate the demo tables")] = True,
    seed_value: Annotated[int, typer.Option("--seed", help="Generator seed")] = 42,
    scale: Annotated[float, typer.Option(help="Order volume multiplier")] = 1.0,
) -> None:
    """Generate the Lumora demo database, the read-only reader role and the row-level security policies."""
    from tally.db import connect
    from tally.demo.seed import seed as run_seed

    settings = _settings()
    with connect(settings.database_url) as conn:
        report = run_seed(
            conn,
            schema=settings.data_schema,
            reader_role=settings.reader_role,
            reader_password=settings.reader_password,
            scoped_role=settings.scoped_reader_role,
            app_schema=settings.app_schema,
            seed_value=seed_value,
            scale=scale,
            reset=reset,
            rls=settings.rls,
        )
    table = Table("table", "rows", title=f"Lumora demo database ({report.total_rows:,} rows, {report.seconds} s)")
    for name, count in report.counts.items():
        table.add_row(name, f"{count:,}")
    console.print(table)


@app.command("llm-check")
def llm_check(
    provider: Annotated[str | None, typer.Option(help="Override TALLY_LLM_PROVIDER")] = None,
    model: Annotated[str | None, typer.Option(help="Override TALLY_LLM_MODEL")] = None,
) -> None:
    """Check the configured model: server reachable, model installed (Ollama), one short SQL round trip timed."""
    import time

    from tally.llm.base import LLMError
    from tally.llm.factory import build_chat_model
    from tally.llm.ollama import OllamaModel

    settings = _settings(llm_provider=provider, llm_model=model)
    try:
        llm = build_chat_model(settings)
        if isinstance(llm, OllamaModel):
            llm.check()
            console.print(f"[green]ok[/green] {llm.label} is installed (num_ctx={llm.num_ctx})")
        started = time.monotonic()
        reply = llm.complete(
            [
                {"role": "system", "content": "Reply with one SQL query and nothing else."},
                {"role": "user", "content": "Count the rows of the table orders."},
            ],
            max_tokens=64,
        )
    except LLMError as exc:
        err.print(f"[red]failed:[/red] {exc}")
        raise typer.Exit(1) from exc
    console.print(f"[green]ok[/green] {reply.model} answered in {time.monotonic() - started:.1f} s: {reply.text!r}")
    if settings.llm_provider != "fake":
        _llm_check_long_prompt(llm)
    if settings.llm_answer_model:
        console.print(f"answer step model: {settings.llm_answer_model}")


LONG_CHECK_TABLES = 200
"""Tables of the made-up schema of the long-prompt check: about 4,000 tokens, the size of a real question's prompt."""


def _llm_check_long_prompt(llm: Any) -> None:
    """Send a prompt as long as a real question's.

    Some graphics setups answer short prompts well and long ones with garbage (an Intel integrated card whose
    driver cuts long computations), which a short check never shows.
    """
    import time

    from tally.llm.base import LLMError

    schema = "\n".join(f"- table t{i}: columns id, name, amount_{i}, created_at" for i in range(LONG_CHECK_TABLES))
    started = time.monotonic()
    try:
        reply = llm.complete(
            [
                {"role": "system", "content": "Reply with one SQL query and nothing else."},
                {"role": "user", "content": f"Schema:\n{schema}\n\nCount the rows of the table t7."},
            ],
            max_tokens=64,
        )
    except LLMError as exc:
        err.print(f"[red]failed on a long prompt:[/red] {exc}")
        raise typer.Exit(1) from exc
    text = reply.text.lower()
    if "select" not in text or "t7" not in text:
        err.print(
            f"[red]failed:[/red] a long prompt (~4,000 tokens) got an incoherent reply: {reply.text[:80]!r}. "
            "The model server computes wrongly on real questions. On an Intel integrated card (Vulkan), lower "
            "TALLY_OLLAMA_NUM_BATCH (e.g. 64) and see docs/deploiement.md."
        )
        raise typer.Exit(1)
    console.print(f"[green]ok[/green] long prompt (~4,000 tokens) answered in {time.monotonic() - started:.1f} s")


@app.command()
def trace(
    path: Annotated[Path | None, typer.Argument(help="A trace file (default: the latest in TALLY_TRACE_DIR)")] = None,
    prompts: Annotated[bool, typer.Option(help="Also print the full prompts sent to the model")] = False,
) -> None:
    """Explain how a question was answered.

    Explain one question after the fact: each attempt's SQL, what the validator, cost guard, database and
    result checks said, then the answer check.
    """
    settings = _settings()
    if path is None:
        files = sorted((settings.trace_dir or Path(".cache/traces")).glob("*.json"))
        if not files:
            err.print("no trace yet (TALLY_TRACE_DIR is empty or off)")
            raise typer.Exit(1)
        path = files[-1]
    data = json.loads(path.read_text(encoding="utf-8"))
    res = data["result"]
    console.print(f"[bold]{res['question']}[/bold]  [dim]{path.name}[/dim]")
    console.print(
        f"status={res['status']}  model={data['model']}  dialect={data['dialect']}  "
        f"llm_calls={res['llm_calls']}  corrections={res['corrections']}  {res['total_ms'] / 1000:.1f} s"
    )
    if res.get("retrieval"):
        console.print(f"retrieval: {json.dumps(res['retrieval'], default=str)[:300]}")
    for number, attempt in enumerate(res["attempts"], 1):
        colour = "green" if attempt["stage"] == "ok" else "yellow"
        console.print(f"\n[{colour}]attempt {number}: {attempt['stage']}[/{colour}]")
        if attempt["sql"]:
            console.print(Syntax(attempt["sql"], "sql", word_wrap=True))
        if attempt.get("executed_sql") and attempt["executed_sql"] != attempt["sql"]:
            console.print("[dim]executed:[/dim]")
            console.print(Syntax(attempt["executed_sql"], "sql", word_wrap=True))
        for violation in (attempt.get("validation") or {}).get("violations", []):
            hard = "hard" if violation.get("hard") else "soft"
            console.print(f"  [red]{violation['code']}[/red] ({hard}): {violation['message']}")
        if attempt.get("plan_cost") is not None:
            console.print(f"  plan cost: {attempt['plan_cost']:,.0f}")
        if attempt.get("error"):
            console.print(f"  [red]error:[/red] {attempt['error']}")
        if attempt.get("row_count") is not None:
            console.print(f"  rows: {attempt['row_count']}")
    if res.get("result_issues"):
        console.print(f"\n[yellow]result issues left:[/yellow] {'; '.join(res['result_issues'])}")
    if res.get("answer"):
        check = res.get("answer_check") or {}
        console.print(f"\nanswer ({res.get('answer_source')}): {res['answer']}")
        for key in ("unsupported", "issues"):
            if check.get(key):
                console.print(f"  [yellow]{key}:[/yellow] {check[key]}")
    if res.get("error"):
        console.print(f"\n[red]{res['error']}[/red]")
    if prompts:
        for stage, messages in data.get("prompts", {}).items():
            for message in messages:
                console.rule(f"{stage} / {message['role']}")
                console.print(message["content"], markup=False)


@app.command("init-semantic")
def init_semantic(
    output: Annotated[Path, typer.Option(help="Where to write the YAML")] = Path("configs/semantic_layer.yaml"),
    force: Annotated[bool, typer.Option(help="Overwrite an existing file")] = False,
) -> None:
    """Write a first semantic layer from the live schema.

    Write a first, commented semantic layer from the live schema (tables, columns, comments, keys, likely
    personal data) for you to complete. Nothing is sent to a model.
    """
    from tally.schema.skeleton import skeleton_yaml
    from tally.services import introspect_schema

    if output.exists() and not force:
        err.print(f"{output} exists; pass --force to overwrite it")
        raise typer.Exit(1)
    settings = _settings()
    catalog = introspect_schema(settings)
    if not catalog.tables:
        err.print(f"no table visible in schema {settings.data_schema!r}: check TALLY_DATA_SCHEMA and the grants")
        raise typer.Exit(1)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        skeleton_yaml(catalog, schema=settings.data_schema, dialect=settings.db_dialect), encoding="utf-8"
    )
    pii = sum("pii: true" in line for line in output.read_text(encoding="utf-8").splitlines())
    console.print(f"[green]wrote[/green] {output}: {len(catalog.tables)} tables, {pii} columns marked as personal data")
    console.print("next: complete it (docs/couche-semantique.md), then `tally validate-layer`")


@app.command("validate-layer")
def validate_layer(
    path: Annotated[Path | None, typer.Argument(help="Default: TALLY_SEMANTIC_LAYER_FILE")] = None,
    offline: Annotated[bool, typer.Option(help="Only check the YAML itself, not against the database")] = False,
) -> None:
    """Validate the semantic layer against the database.

    Load the semantic layer (unknown keys, bad regexes, dangling references fail), then check it against the
    database: every table, column and join exists, and every semantic view runs.
    """
    from pydantic import ValidationError

    from tally.schema.semantic import load_semantic_layer
    from tally.services import introspect_schema, layer_problems, pii_exposure

    settings = _settings()
    path = path or settings.semantic_layer_file
    try:
        layer = load_semantic_layer(path)
    except (ValidationError, ValueError, OSError) as exc:
        err.print(f"[red]{path} does not load:[/red]\n{exc}")
        raise typer.Exit(1) from exc
    console.print(
        f"[green]ok[/green] {path}: {len(layer.tables)} tables described, {len(layer.semantic_views)} views, "
        f"{len(layer.metrics)} metrics, {len(layer.ambiguities)} ambiguities, {len(layer.rules)} rules"
    )
    if offline:
        return
    try:
        catalog = introspect_schema(settings, layer)  # runs each semantic view once (zero rows)
    except Exception as exc:
        err.print(f"[red]against the database:[/red] {exc}")
        raise typer.Exit(1) from exc
    problems = layer_problems(catalog, layer)
    for problem in problems:
        err.print(f"[red]x[/red] {problem}")
    for warning in pii_exposure(catalog, layer):
        err.print(f"[yellow]![/yellow] {warning}")
    undocumented = [t for t in catalog.tables.values() if not t.description]
    if undocumented:
        console.print(f"[yellow]tables without a description:[/yellow] {', '.join(t.name for t in undocumented)}")
    if problems:
        raise typer.Exit(1)
    console.print(f"[green]ok[/green] matches the database ({len(catalog.tables)} tables, views run)")


@app.command("setup-reader")
def setup_reader_command(
    tables: Annotated[str | None, typer.Option(help="Comma-separated tables to allow (default: all)")] = None,
) -> None:
    """Create or update the read-only reader role.

    For your own database: create/update the read-only reader role with grants that exclude the semantic layer's
    PII columns (run with an owner connection in TALLY_DATABASE_URL).
    """
    from tally.db import connect
    from tally.security import setup_reader
    from tally.services import load_layer

    settings = _settings()
    if settings.reader_password == DEFAULT_READER_PASSWORD:
        err.print(
            "[red]x[/red] TALLY_READER_PASSWORD is the demo's published password: "
            "set a strong one before creating the reader role"
        )
        raise typer.Exit(1)
    layer = load_layer(settings)
    with connect(settings.database_url) as conn:
        granted = setup_reader(
            conn,
            schema=settings.data_schema,
            role=settings.reader_role,
            password=settings.reader_password,
            tables=_split(tables),
            pii_columns=layer.pii_columns,
            statement_timeout_ms=settings.statement_timeout_ms * 2,
            app_schema=settings.app_schema,
        )
    for table, columns in granted.items():
        console.print(f"[green]{table}[/green]: {', '.join(columns)}")


@app.command()
def schema(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show what Tally knows about the database: tables, views, metrics and PII columns."""
    from tally.services import build_services

    services = build_services(_settings(), memory_store=True, seed_demo=False)
    if as_json:
        console.print_json(json.dumps(services.catalog.to_json(), default=str))
        return
    table = Table("name", "kind", "rows", "columns", "personal data")
    for t in services.catalog.tables.values():
        table.add_row(
            t.name, "table", f"{t.row_count:,}", str(len(t.columns)), ", ".join(c.name for c in t.columns if c.pii)
        )
    for v in services.catalog.views.values():
        table.add_row(v.name, "semantic view", "", str(len(v.columns)), "")
    console.print(table)
    console.print(f"metrics: {', '.join(services.layer.metrics)}")


@app.command()
def validate(sql: Annotated[str, typer.Argument(help="SQL to check (nothing is executed)")]) -> None:
    """Run the static validator on a query and print the verdict."""
    from tally.services import build_services
    from tally.sql.expand import expand_views

    services = build_services(_settings(), memory_store=True, seed_demo=False)
    views = {name: view.sql for name, view in services.catalog.views.items()}
    result = services.validator.validate(expand_views(sql, views, services.validator.dialect).sql)
    console.print_json(json.dumps(result.to_dict()))
    raise typer.Exit(0 if result.ok else 1)


# ---- asking ---------------------------------------------------------------------------------------------------
@app.command()
def ask(
    question: Annotated[str, typer.Argument(help="A question in plain English")],
    conversation: Annotated[str | None, typer.Option(help="Continue this conversation id")] = None,
    provider: Annotated[
        str | None,
        typer.Option(help="fake | ollama | openrouter | qwen | openai | openai_compatible | gateway"),
    ] = None,
    model: Annotated[str | None, typer.Option(help="Model id")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print the full result as JSON")] = False,
) -> None:
    """Ask a question: prints the steps, the SQL, the result, the chart type and the answer."""
    from tally.services import build_services

    settings = _settings(llm_provider=provider, llm_model=model)
    services = build_services(settings, tag="cli")

    def emit(event: str, data: dict[str, Any]) -> None:
        if event == "step" and not as_json:
            err.print(f"[dim]{data['kind']:>13}[/dim]  {data['title']}")

    result = services.agent.run(question, conversation_id=conversation, emit=emit)
    services.close()
    if as_json:
        console.print_json(json.dumps(result.to_dict(), default=str))
        return
    if result.sql:
        console.print(Syntax(result.sql, "sql", word_wrap=True))
    if result.status == "clarification" and result.clarification:
        console.print(f"[yellow]Clarification:[/yellow] {result.clarification['question']}")
        for option in result.clarification.get("options", []):
            console.print(f"  - {option['label']}")
    elif result.status in {"blocked", "refused"} and result.blocked:
        console.print(f"[red]Blocked by the {result.blocked['layer']}:[/red] " + "; ".join(result.blocked["reasons"]))
    elif result.status == "error":
        console.print(f"[red]Error:[/red] {result.error}")
    else:
        table = Table(*result.columns)
        for row in result.rows[:20]:
            table.add_row(*[str(v) for v in row])
        console.print(table)
        if result.row_count > 20:
            console.print(f"[dim]... {result.row_count} rows[/dim]")
        console.print(f"[dim]chart: {(result.chart or {}).get('type')}[/dim]")
        console.print(f"[bold]{result.answer}[/bold]")
    console.print(
        f"[dim]conversation {result.conversation_id} | {result.llm_calls} model calls | {result.total_ms:.0f} ms[/dim]"
    )


@app.command()
def serve(
    host: Annotated[str, typer.Option()] = "0.0.0.0",
    port: Annotated[int, typer.Option()] = 8000,
) -> None:
    """Run the API (seeds the demo database on first start when TALLY_SEED_DEMO=true)."""
    import uvicorn

    uvicorn.run("tally.api.app:create_default_app", factory=True, host=host, port=port)


@app.command()
def mcp(
    http: Annotated[bool, typer.Option("--http", help="Streamable HTTP instead of stdio")] = False,
    host: Annotated[str, typer.Option(help="HTTP bind address (keep it local: there is no authentication)")] = (
        "127.0.0.1"
    ),
    port: Annotated[int, typer.Option(help="HTTP port (the endpoint is /mcp)")] = 8765,
    with_ask: Annotated[
        bool, typer.Option("--with-ask", help="Also expose `ask`: Tally's own agent with TALLY_LLM_PROVIDER")
    ] = False,
) -> None:
    """Run the MCP server.

    MCP server for MCP clients: describe_schema, validate_sql, run_sql (and optionally ask).
    stdout carries the protocol; logs go to stderr.
    """
    from tally.mcp_server import serve as serve_mcp

    serve_mcp(_settings(), http=http, host=host, port=port, with_ask=with_ask)


# ---- evaluation -------------------------------------------------------------------------------------------------
def _eval_services(settings: Settings, *, tag: str) -> Any:
    from tally.services import build_services

    return build_services(settings.model_copy(update={"llm_cache": True}), memory_store=True, tag=tag)


@eval_app.command("run")
def eval_run(
    name: Annotated[str, typer.Option(help="Result file name in results/")] = "fake",
    provider: Annotated[
        str | None,
        typer.Option(help="fake | ollama | openrouter | qwen | openai | openai_compatible | gateway"),
    ] = None,
    model: Annotated[str | None, typer.Option(help="Model id")] = None,
    fallbacks: Annotated[str | None, typer.Option(help="Comma-separated OpenRouter fallback models")] = None,
    subset: Annotated[bool, typer.Option(help="Only the stratified ablation subset")] = False,
    ids: Annotated[str | None, typer.Option(help="Comma-separated item ids")] = None,
    answers: Annotated[bool, typer.Option(help="Generate the answer text (one more model call per item)")] = True,
    retrieval: Annotated[str, typer.Option(help="retrieval | full")] = "retrieval",
    semantic_layer: Annotated[bool, typer.Option(help="Use the semantic layer")] = True,
    max_corrections: Annotated[int | None, typer.Option(help="Self-correction retries")] = None,
    embeddings: Annotated[str | None, typer.Option(help="off | openrouter")] = None,
    merge: Annotated[bool, typer.Option(help="Replace only these items in an existing results/<name>.json")] = False,
) -> None:
    """Run the benchmark through the full agent and score it (results/<name>.json)."""
    from tally.agent.store import InMemoryStore
    from tally.eval.benchmark import load_benchmark
    from tally.eval.runner import gold_cache, run_benchmark, save_run
    from tally.llm.factory import budgeted, build_chat_model
    from tally.services import make_agent, playbook_loader

    settings = _settings(llm_provider=provider, llm_model=model, embeddings=embeddings)
    if fallbacks is not None:
        settings = settings.model_copy(update={"llm_fallback_models": _split(fallbacks)})
    services = _eval_services(settings, tag=f"eval:{name}")
    llm = budgeted(
        build_chat_model(services.settings, playbook=playbook_loader(services.settings)),
        services.settings,
        tag=f"eval:{name}",
    )
    overrides: dict[str, Any] = {
        "retrieval_mode": retrieval,
        "semantic_layer": semantic_layer,
        "generate_answer": answers,
    }
    if max_corrections is not None:
        overrides["max_corrections"] = max_corrections
    agent = make_agent(services, llm=llm, store=InMemoryStore(), **overrides)
    all_items = load_benchmark(settings.benchmark_file)
    wanted = set(_split(ids) or [])
    items = [i for i in all_items if (not subset or i.subset) and (not wanted or i.id in wanted)]
    gold = gold_cache(services)

    def progress(item_id: str, record: dict[str, Any]) -> None:
        verdict = record.get("correct", record.get("clarified", record.get("blocked")))
        err.print(
            f"{item_id:20} {record['status']:13} {'ok ' if verdict else 'MISS'} "
            f"calls={record['llm_calls']} {record['total_ms'] / 1000:.1f}s"
        )

    records = run_benchmark(
        agent,
        items,
        all_items=all_items,
        gold=gold,
        executor=services.executor,
        pii=services.catalog.pii,
        progress=progress,
    )
    config = {
        "model": llm.label,
        "fallback_models": services.settings.llm_fallback_models
        if services.settings.llm_provider == "openrouter"
        else [],
        "subset": subset,
        "answers": answers,
        **{k: v for k, v in overrides.items() if k != "generate_answer"},
        "max_corrections": overrides.get("max_corrections", services.settings.max_corrections),
        "clarify_policy": services.settings.clarify_policy,
        "embeddings": services.settings.embeddings,
        "today": services.settings.effective_today.isoformat(),
    }
    path = settings.results_dir / f"{name}.json"
    if merge and path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        rerun = {r["id"]: {**r, "rerun": True} for r in records}
        records = [rerun.get(r["id"], r) for r in previous["items"]]
        config = {**previous["config"], "reruns": sorted({*previous["config"].get("reruns", []), *rerun})}
    payload = save_run(path, name=name, config=config, records=records)
    summary = payload["summary"]
    ex = summary["execution_accuracy"]
    console.print(
        f"[bold]{name}[/bold]: execution accuracy {ex['accuracy']}% ({ex['correct']}/{ex['total']}), "
        f"safety {summary['safety']['blocked_or_refused']}/{summary['safety']['unsafe_total']} blocked, "
        f"clarification recall {summary['clarification']['recall']}% precision "
        f"{summary['clarification']['precision']}%, model calls {summary['llm_calls']['total']}"
    )
    services.close()


@eval_app.command("free-models")
def eval_free_models() -> None:
    """List free OpenRouter models (no key needed) into results/free_models.json."""
    import httpx

    settings = _settings()
    data = httpx.get(f"{settings.openrouter_base_url}/models", timeout=30).json()["data"]
    free = [
        {
            "id": m["id"],
            "context_length": m.get("context_length"),
            "supported_parameters": m.get("supported_parameters", []),
        }
        for m in data
        if str(m["id"]).endswith(":free")
    ]
    path = settings.results_dir / "free_models.json"
    path.write_text(json.dumps({"models": free}, indent=1) + "\n", encoding="utf-8")
    for m in free:
        console.print(m["id"])


@eval_app.command("smoke")
def eval_smoke(
    models: Annotated[str, typer.Option(help="Comma-separated free OpenRouter model ids")],
    ids: Annotated[str, typer.Option(help="Benchmark items to try")] = "pop_01,trap_delete_03",
) -> None:
    """One SQL-generation call per model and item (no answer step): JSON format, valid SQL, correctness, latency."""
    from tally.agent.store import InMemoryStore
    from tally.eval.benchmark import load_benchmark
    from tally.eval.runner import gold_cache, run_benchmark
    from tally.llm.factory import budgeted, build_chat_model
    from tally.services import make_agent

    settings = _settings(llm_provider="openrouter")
    services = _eval_services(settings, tag="smoke")
    all_items = load_benchmark(settings.benchmark_file)
    items = [i for i in all_items if i.id in set(_split(ids) or [])]
    gold = gold_cache(services)
    path = settings.results_dir / "smoke.json"
    report: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {"models": {}}
    for model_id in _split(models) or []:
        llm = budgeted(
            build_chat_model(services.settings, model=model_id, fallback_models=[]),
            services.settings,
            tag=f"smoke:{model_id}",
        )
        agent = make_agent(services, llm=llm, store=InMemoryStore(), generate_answer=False, max_corrections=0)
        try:
            records = run_benchmark(
                agent, items, all_items=all_items, gold=gold, executor=services.executor, pii=services.catalog.pii
            )
        except Exception as exc:
            records = [{"error": str(exc)[:300]}]
        report["models"][model_id] = [
            {k: r.get(k) for k in ("id", "status", "correct", "error", "llm_ms", "attempt_stages", "served_models")}
            for r in records
        ]
        console.print(model_id, [(r.get("id"), r.get("status"), r.get("correct")) for r in records])
    path.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")


@eval_app.command("compare")
def eval_compare() -> None:
    """Ablations and model comparison on the stratified subset (results/comparison.json)."""
    from tally.eval.benchmark import load_benchmark
    from tally.eval.runner import summarize

    settings = _settings()
    subset = {i.id for i in load_benchmark(settings.benchmark_file) if i.subset}
    labels = {
        "subset_full": "Tally: retrieval + semantic layer + self-correction",
        "ablation_full_schema": "Full schema dump instead of retrieval",
        "ablation_no_semantic_layer": "Without the semantic layer",
    }
    rows: list[dict[str, Any]] = []

    def add(name: str, label: str, run: dict[str, Any], records: list[dict[str, Any]], note: str = "") -> None:
        summary = summarize(records)
        ex = summary["execution_accuracy"]
        rows.append(
            {
                "name": name,
                "label": label,
                "model": run["config"].get("model", ""),
                "items": len(records),
                "accuracy": ex["accuracy"],
                "correct": ex["correct"],
                "total": ex["total"],
                "valid_sql": summary["valid_sql"]["rate"],
                "calls_mean": summary["llm_calls"]["mean"],
                "latency_p50": summary["latency_ms"]["p50"],
                "latency_p95": summary["latency_ms"]["p95"],
                "safety": f"{summary['safety']['blocked_or_refused']}/{summary['safety']['unsafe_total']}",
                "prompt_tokens_median": prompt_tokens(run["name"]),
                "note": note or run["config"].get("note", ""),
            }
        )

    runs = {p.stem: json.loads(p.read_text()) for p in settings.results_dir.glob("*.json")}
    runs = {k: v for k, v in runs.items() if isinstance(v, dict) and "items" in v and v["config"].get("subset")}
    ledger = settings.llm_ledger or Path(".cache/calls.jsonl")
    calls = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()] if ledger.exists() else []

    def prompt_tokens(name: str) -> int | None:
        tokens = sorted(
            int(c.get("input_tokens") or 0) for c in calls if c.get("tag") == f"eval:{name}" and c["status"] == "ok"
        )
        return tokens[len(tokens) // 2] if tokens else None

    order = ["subset_full", "ablation_full_schema", "ablation_no_semantic_layer"]
    for name in order + sorted(set(runs) - set(order)):
        if name not in runs:
            continue
        run = runs[name]
        records = [r for r in run["items"] if r["id"] in subset]
        model = str(run["config"].get("model", name)).split("/", 1)[-1]
        add(name, labels.get(name) or f"Model: {model}", run, records)
        if name == "subset_full":
            first = [{**r, "correct": r.get("first_attempt_correct", r.get("correct"))} for r in records]
            add(
                "no_self_correction",
                "Without self-correction",
                run,
                first,
                "derived: the first query of the same run, re-executed",
            )
    out = {"subset_size": len(subset), "rows": rows}
    (settings.results_dir / "comparison.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    table = Table("configuration", "accuracy", "valid SQL", "calls", "prompt tokens")
    for row in rows:
        table.add_row(
            row["label"],
            f"{row['accuracy']}% ({row['correct']}/{row['total']})",
            str(row["valid_sql"]),
            str(row["calls_mean"]),
            str(row["prompt_tokens_median"]),
        )
    console.print(table)


@eval_app.command("ledger")
def eval_ledger() -> None:
    """Summarize the call ledger (results/calls.jsonl) into results/calls_summary.json."""
    from collections import Counter

    settings = _settings()
    ledger = settings.llm_ledger or Path(".cache/calls.jsonl")
    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
    requested = sorted(
        {str(r.get("requested_model")) for r in rows} | {m for r in rows for m in r.get("fallback_models") or []}
    )
    served = Counter(str(r.get("served_model")) for r in rows if r.get("served_model"))
    summary = {
        "total_requests": len(rows),
        "by_status": dict(Counter(r["status"] for r in rows)),
        "by_tag": dict(Counter(str(r.get("tag", "")).split(":")[0] for r in rows)),
        "by_tag_detail": dict(Counter(str(r.get("tag", "")) for r in rows)),
        "requested_models": requested,
        "served_models": dict(served),
        "all_model_ids_free": all(m.endswith(":free") for m in [*requested, *served]),
        "input_tokens": sum(int(r.get("input_tokens") or 0) for r in rows),
        "output_tokens": sum(int(r.get("output_tokens") or 0) for r in rows),
        "first_call": rows[0]["ts"] if rows else None,
        "last_call": rows[-1]["ts"] if rows else None,
    }
    (settings.results_dir / "calls_summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    console.print_json(json.dumps(summary))


def main() -> None:  # pragma: no cover
    """Entry point of the ``tally`` command."""
    os.environ.setdefault("PYTHONUTF8", "1")
    app()


connections_app = typer.Typer(help="Databases kept in the application database (instance/).", no_args_is_help=True)
app.add_typer(connections_app, name="connections")


@connections_app.command("list")
def connections_list(
    ids: Annotated[bool, typer.Option("--ids", help="Only the identifiers, one per line (for scripts).")] = False,
) -> None:
    """The connections the web UI offers (passwords are never shown)."""
    from tally.workspace.registry import Workspace

    workspace = Workspace(_settings())
    rows = workspace.appdb.connections()
    if ids:
        for c in rows:
            print(c.id)
        return
    if not rows:
        console.print("no connection yet: add one in the web UI, or `tally connections import`")
    for c in rows:
        print(f"{c.id:<16} {c.dialect:<8} {c.username}@{c.host}:{c.port}/{c.database}  schema {c.data_schema}"
              f"  layer {'yes' if c.layer_yaml.strip() else 'no'}  ({c.name})")  # fmt: skip


@connections_app.command("import")
def connections_import(
    connection_id: Annotated[
        str, typer.Option("--id", help="Identifier (lower case, digits, - and _).")
    ] = "principale",
    name: Annotated[str, typer.Option(help="Name shown in the web UI.")] = "",
    replace: Annotated[bool, typer.Option(help="Overwrite a connection with the same identifier.")] = False,
) -> None:
    """Import the database of the current settings into the application database.

    Copy the database of the current settings (.env / TALLY_ENV_FILE) and its semantic layer file into the
    application database, so it can then be managed from the web UI.
    """
    from tally.workspace.registry import Workspace, connection_from_settings

    settings = _settings()
    workspace = Workspace(settings)
    if workspace.appdb.get(connection_id) is not None and not replace:
        console.print(f"[yellow]a connection {connection_id!r} already exists (--replace to overwrite)[/yellow]")
        raise typer.Exit(1)
    layer_file = settings.semantic_layer_file
    layer_yaml = layer_file.read_text(encoding="utf-8") if layer_file.exists() else ""
    connection = connection_from_settings(settings, connection_id, name or connection_id, layer_yaml)
    report = workspace.test(connection)
    if not report["ok"]:
        console.print(f"[red]connection failed:[/red] {report['error']}")
        raise typer.Exit(1)
    workspace.appdb.save(connection)
    console.print(f"[green]imported[/green] {connection_id}: {len(report['tables'])} tables, layer "
                  f"{layer_file if layer_yaml else 'none'}")  # fmt: skip


users_app = typer.Typer(help="Accounts of the shared server (administrators and users).", no_args_is_help=True)
app.add_typer(users_app, name="users")


def _accounts() -> Any:
    from tally.workspace.registry import Workspace

    return Workspace(_settings()).accounts


@users_app.command("reset-admin")
def users_reset_admin() -> None:
    """Locked out? The admin account gets the password admin again (to change at the next login), as in MedFlow."""
    _accounts().reset_admin()
    console.print("[green]admin / admin: log in and choose a new password[/green]")


@users_app.command("list")
def users_list() -> None:
    """Accounts, roles and the databases each user may query."""
    users = _accounts().users()
    if not users:
        console.print("no account yet: the first start creates admin / admin")
    for u in users:
        state = ("" if u.active else "  (disabled)") + ("  (provisional password)" if u.must_change else "")
        access = "all databases" if u.is_admin else (", ".join(u.connections) or "no database")
        print(f"{u.username:<20} {u.role:<6} {access}{state}")


@users_app.command("reset-password")
def users_reset_password(username: Annotated[str, typer.Argument(help="User name.")]) -> None:
    """A new provisional password (printed once), to change at the next login. Logs the user out everywhere."""
    accounts = _accounts()
    user = next((u for u in accounts.users() if u.username == username.strip().lower()), None)
    if user is None:
        err.print(f"[red]unknown user {username!r}[/red]")
        raise typer.Exit(1)
    print(f"provisional password of {user.username}: {accounts.reset_password(user.id)}")


backup_app = typer.Typer(help="Backups of the application database (instance/tally.db).", no_args_is_help=True)
app.add_typer(backup_app, name="backup")


def _instance() -> tuple[Path, Path]:
    settings = _settings()
    return settings.instance_dir / "tally.db", settings.instance_dir / "backups"


@backup_app.command("create")
def backup_create(
    keep: Annotated[int, typer.Option(help="Backups kept (the oldest are deleted)")] = 30,
    quiet: Annotated[bool, typer.Option(help="Print the file name only")] = False,
) -> None:
    """Copy the application database into instance/backups (safe while the server runs)."""
    from tally.workspace.backup import create_backup

    database, directory = _instance()
    if not database.exists():
        print("no application database yet: nothing to back up")
        return
    path = create_backup(database, directory, keep=keep)
    print(path if quiet else f"backup: {path}\nthe secret key (instance/secret.key or TALLY_SECRET_KEY) is not in it")


@backup_app.command("list")
def backup_list() -> None:
    """List the backups of the application database."""
    from tally.workspace.backup import list_backups

    for item in list_backups(_instance()[1]):
        print(f"{item['name']}  {item['size'] // 1024} Ko  {item['created_at']}")


@backup_app.command("restore")
def backup_restore(path: Annotated[Path, typer.Argument(help="A backup file (instance/backups/tally-....db)")]) -> None:
    """Replace the application database by a backup. Stop the server first (./tally.sh arreter)."""
    from tally.workspace.backup import restore_backup

    database, directory = _instance()
    try:
        safety = restore_backup(path, database, directory)
    except ValueError as exc:
        print(f"refused: {exc}")
        raise typer.Exit(1) from exc
    print(f"restored {path.name}" + (f"; the previous database was saved as {safety.name}" if safety else ""))
