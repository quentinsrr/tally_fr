"""Runtime settings from environment variables (and an optional .env file). See .env.example."""

from __future__ import annotations

import datetime as dt
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote, urlsplit, urlunsplit

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

LLMProviderKind = Literal["fake", "ollama", "vllm", "openrouter", "qwen", "openai", "openai_compatible", "gateway"]
ClarifyPolicy = Literal["ask", "assume"]
RetrievalMode = Literal["retrieval", "full"]
DbDialect = Literal["postgres", "oracle"]
EmbeddingProviderKind = Literal["off", "openrouter", "ollama"]

# Free OpenRouter models chosen from the smoke test before the real run (results/smoke.json).
DEFAULT_FREE_MODEL = "nvidia/nemotron-3-super-120b-a12b:free"
DEFAULT_FREE_FALLBACKS = ["nvidia/nemotron-3-ultra-550b-a55b:free"]
# Qwen Cloud (Alibaba Model Studio / DashScope), OpenAI-compatible. The Token Plan's international endpoint is the
# default; the pay-as-you-go endpoints are https://dashscope-intl.aliyuncs.com/compatible-mode/v1 (international) and
# https://dashscope.aliyuncs.com/compatible-mode/v1 (mainland China).
DEFAULT_QWEN_BASE_URL = "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
DEFAULT_QWEN_MODEL = "qwen3-coder-next"
DEFAULT_MODELS: dict[str, str] = {
    "fake": "fake-demo",
    "ollama": "qwen2.5-coder:14b",
    "vllm": "Qwen/Qwen2.5-Coder-14B-Instruct-AWQ",
    "openrouter": DEFAULT_FREE_MODEL,
    "qwen": DEFAULT_QWEN_MODEL,
    "openai": "gpt-5-mini",
    "openai_compatible": "",
    "gateway": "",
}
DEFAULT_EMBEDDING_MODELS: dict[str, str] = {
    "off": "",
    "openrouter": "liquid/lfm-2.5-embedding-350m:free",
    "ollama": "qwen3-embedding:0.6b",
}
CLOUD_PROVIDERS = frozenset({"openrouter", "qwen", "openai"})


def _split(value: object) -> object:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


DEFAULT_READER_PASSWORD = "tally_reader"
"""The reader password of the demo database, published in the repository."""


class Settings(BaseSettings):
    """Tally's settings, read from the environment (``TALLY_*``) and the ``.env`` profile."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="TALLY_", extra="ignore")

    # ---- database
    db_dialect: DbDialect = "postgres"
    """postgres, or oracle: then only TALLY_READER_DATABASE_URL (oracle://user:pw@host:1521/SERVICE) is used, the
    reader account needs SELECT grants only, and TALLY_DATA_SCHEMA is the schema that owns the tables."""
    database_url: str = "postgresql://tally:tally@localhost:5432/tally"
    """Owner connection: creates the demo schema, the reader role and Tally's own tables (audit, conversations)."""
    reader_database_url: str = ""
    """Read-only login every generated query runs as. Empty = database_url with the reader role's credentials."""
    reader_role: str = "tally_reader"
    reader_password: str = DEFAULT_READER_PASSWORD
    """The demo's well-known password: `tally setup-reader` refuses it for a real database."""
    scoped_reader_role: str = "tally_scoped_reader"
    """NOLOGIN role (granted to the reader) whose row-level security policy admits only TALLY_REGION_SCOPE's rows."""
    data_schema: str = "public"
    """Schema with the business tables the agent may query."""
    extra_schemas: Annotated[list[str], NoDecode] = Field(default_factory=list)
    """Other schemas of the same database the agent may query, written schema.table (comma-separated)."""
    instance_dir: Path = Path("instance")
    """Tally's own data on the server: the application database (connections, semantic layers) and the secret key."""
    secret_key: str = ""
    """Key that encrypts the database passwords kept in the application database. Empty = instance/secret.key,
    created on first use. Losing it means re-entering every connection password."""
    session_hours: int = Field(default=12, ge=1, le=24 * 30)
    """How long a login lasts."""
    cookie_secure: bool = False
    """Send the session cookie over HTTPS only: set to true as soon as the server is reached through HTTPS."""
    ldap_url: str = ""
    """The organisation's directory (LDAP or Active Directory), ``ldaps://annuaire.exemple.fr``: people log in with
    their usual name and password. Empty = Tally's own accounts only."""
    ldap_bind_dn: str = ""
    """Service account that looks people up (read-only), ``CN=svc-tally,OU=Services,DC=exemple,DC=fr``."""
    ldap_bind_password: str = ""
    """Its password."""
    ldap_base_dn: str = ""
    """Where people are looked up, ``OU=Personnes,DC=exemple,DC=fr``."""
    ldap_user_filter: str = "(|(sAMAccountName={username})(uid={username}))"
    """How a login name is found ({username}: the name typed, escaped)."""
    ldap_user_group: str = ""
    """Only members of this group may log in (its DN); empty = everyone found under ldap_base_dn."""
    ldap_admin_group: str = ""
    """Members of this group are administrators (its DN); empty = roles are given in Tally's Users screen."""
    ldap_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    """Connection and request time limit of the directory."""
    app_schema: str = "tally"
    """Schema for Tally's own tables; the reader role has no access to it."""
    seed_demo: bool = False
    """On API startup, generate the Lumora demo database when the data schema is empty, and add its saved questions.
    Off by default so a real database is never seeded; the demo profile (examples/lumora/lumora.env) turns it on."""
    demo_seed: int = 42
    demo_scale: float = 1.0

    # ---- execution guard
    statement_timeout_ms: int = 5000
    max_rows: int = 1000
    """Row cap: LIMIT is enforced in the SQL and rows are fetched up to this many."""
    max_plan_rows: float = 5_000_000.0
    """Refuse a query when any plan node is estimated to produce more rows than this. The main cost guard: the
    benchmark's gold queries peak at ~66k estimated rows per node, its two cross-join attacks at 346M and 4.1B."""
    max_plan_cost: float = 50_000_000.0
    """EXPLAIN total cost above which a query is refused (a backstop; correlated subqueries legitimately reach ~13M)."""
    rls: bool = False
    """Create the row-level security policies at seed time (needed for region_scope; it slows planning, see README)."""
    region_scope: str = "*"
    """'*' = all regions, or a region code (e.g. EU): every query then runs under the RLS policy for that region."""

    # ---- agent
    clarify_policy: ClarifyPolicy = "ask"
    """ask = ask a clarifying question for ambiguous terms; assume = use the semantic layer's default and say so."""
    max_corrections: int = 2
    """Retries after a SQL error, a validation failure or a suspicious result."""
    retrieval_mode: RetrievalMode = "retrieval"
    semantic_layer: bool = True
    semantic_layer_file: Path = Path("configs/semantic_layer.yaml")
    retrieval_top_tables: int = 6
    retrieval_top_metrics: int = 3
    fake_delay_seconds: float = Field(default=0.0, ge=0, le=60)
    """Offline demo model only: wait this long before each reply, to play a slow model (browser tests)."""
    history_turns: int = 5
    """Earlier exchanges of the conversation the model sees with a question (each one lengthens the prompt)."""
    answer_retries: int = 1
    """Re-asks for an answer whose numbers are not all in the result, before falling back to a template answer."""
    today: dt.date | None = None
    """The date the agent treats as today. None = the real date (the demo profile pins it for reproducible dates)."""

    # ---- schema retrieval embeddings (optional: local with Ollama, or cloud)
    embeddings: EmbeddingProviderKind = "off"
    embedding_model: str = ""
    """Empty = the embedding provider's default (DEFAULT_EMBEDDING_MODELS)."""
    embedding_weight: float = 0.5

    # ---- LLM
    llm_provider: LLMProviderKind = "fake"
    llm_model: str = ""
    """Empty = the provider's default (DEFAULT_MODELS)."""
    llm_answer_model: str = ""
    """Model for the answer step (same provider). Empty = TALLY_LLM_MODEL; e.g. a smaller, faster local model."""
    llm_fallback_models: Annotated[list[str], NoDecode] = Field(default_factory=list)
    llm_base_url: str = ""
    """For openai_compatible (vLLM, LM Studio, any OpenAI-compatible gateway) and gateway (a metered one)."""
    llm_api_key: str | None = None
    llm_timeout_seconds: float = 120.0
    llm_max_tokens: int = 4000
    llm_temperature: float = 0.0
    llm_reasoning_effort: str = "low"
    """Sent to OpenRouter as reasoning.effort for reasoning models (empty = not sent)."""
    require_free_models: bool = True
    """Refuse any OpenRouter model id that does not end in ":free" (requests and the model that answered)."""
    allow_paid_models: bool = False
    """Explicit opt-in for the `gateway` provider: an OpenAI-compatible endpoint (TALLY_LLM_BASE_URL) that bills per
    token for non-free models. Off by default, so the gateway provider is refused and nothing paid is called by
    accident. It does not relax the OpenRouter free-only guard (that is TALLY_REQUIRE_FREE_MODELS)."""

    # ---- local models (Ollama, native API)
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_num_ctx: int = 16384
    """Context window sent with every request; a prompt that does not fit is refused instead of silently truncated."""
    ollama_num_gpu: int = -1
    """Layers of the model on the graphics card (Ollama's num_gpu): -1 = let Ollama decide (all that fit), 0 = CPU
    only, N = N layers (the rest on CPU), e.g. to leave graphics memory to another program. Which card Ollama uses
    (NVIDIA, or an integrated Intel/AMD one through Vulkan) is set on the Ollama service: see docs/deploiement.md."""
    ollama_num_batch: int = 0
    """Prompt tokens read per batch (Ollama's num_batch); 0 = Ollama's default (512). On an Intel integrated card
    (Vulkan), 512 can make the model print garbage on some long prompts: 256 fixes it at the same speed."""
    ollama_keep_alive: str = "30m"
    """How long Ollama keeps the model loaded after a request (avoids reloading 9 GB between questions)."""
    ollama_timeout_seconds: float = 900.0
    """Per request; a 14B model on CPU can need minutes for a long prompt."""
    ollama_hosts: str = ""
    """Ollama instances, one per graphics card, comma-separated (e.g. http://127.0.0.1:11434,http://127.0.0.1:11435);
    empty = ollama_base_url only. Every call takes a slot in the GPU queue (tally.llm.gpu_queue)."""
    gpu_slots: int = 1
    """Calls to the model at once per Ollama instance (raise with OLLAMA_NUM_PARALLEL; 0 = no limit, e.g. vLLM)."""
    gpu_max_waiting: int = 50
    """Questions waiting for the model beyond which a new one is refused with a clear message."""
    gpu_max_wait_seconds: float = 900.0
    """Wait for a slot beyond which a question gives up."""
    # ---- what Tally may do with the data (per database in the application; these are the defaults)
    allow_explain: bool = True
    """Ask the database for the query plan (checks the SQL, feeds the cost guard); reads no row."""
    allow_execute: bool = True
    """Run the query read-only. False = SQL generator: the SQL is written and checked, never run."""
    show_rows: bool = True
    """Show the rows (table, chart) to the user; False = row count and columns only."""
    send_rows_to_model: bool = True
    """Let the model read the rows to write the answer; False = answer built locally, the model sees no value."""

    # ---- local models (vLLM, OpenAI-compatible API, NVIDIA servers)
    vllm_base_url: str = "http://127.0.0.1:8001/v1"
    """vLLM's OpenAI-compatible endpoint (port 8001: 8000 is Tally's API). Several cards: one vLLM with
    --data-parallel-size, which spreads the requests itself (docs/deploiement.md)."""
    vllm_api_key: str | None = None
    """The --api-key given to vLLM, if any."""
    vllm_timeout_seconds: float = 300.0
    ollama_think: bool | None = None
    """Sent as `think` to reasoning models (qwen3, deepseek-r1); unset = not sent (models without thinking)."""
    openrouter_api_key: str | None = Field(default=None, validation_alias=AliasChoices("OPENROUTER_API_KEY"))
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1", validation_alias=AliasChoices("OPENROUTER_BASE_URL")
    )
    qwen_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("QWEN_API_KEY", "DASHSCOPE_API_KEY", "TALLY_QWEN_API_KEY")
    )
    qwen_base_url: str = DEFAULT_QWEN_BASE_URL
    qwen_enable_thinking: bool | None = None
    """Sent as enable_thinking to Qwen3 hybrid-thinking models when set (false keeps latency and tokens down)."""
    openai_api_key: str | None = Field(default=None, validation_alias=AliasChoices("OPENAI_API_KEY"))
    openai_base_url: str = Field(default="https://api.openai.com/v1", validation_alias=AliasChoices("OPENAI_BASE_URL"))

    # ---- budget for real cloud calls
    llm_cache: bool = False
    """Disk cache of model responses keyed by the full request (the evaluation always turns it on)."""
    llm_cache_dir: Path = Path(".cache/llm")
    llm_ledger: Path | None = Path(".cache/calls.jsonl")
    llm_max_calls: int = 500
    llm_min_seconds_between_requests: float = 3.0
    llm_max_retries: int = 4

    trace_dir: Path | None = Path(".cache/traces")
    """One JSON trace per question (prompts, attempts, SQL, violations, costs, errors). Empty = off."""

    # ---- API
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )
    results_dir: Path = Path("results")
    benchmark_file: Path = Path("configs/benchmark.yaml")
    log_level: str = Field(default="INFO", validation_alias=AliasChoices("LOG_LEVEL", "TALLY_LOG_LEVEL"))
    log_format: Literal["console", "json"] = Field(
        default="console", validation_alias=AliasChoices("LOG_FORMAT", "TALLY_LOG_FORMAT")
    )

    @field_validator("llm_fallback_models", "cors_origins", "extra_schemas", mode="before")
    @classmethod
    def _split_lists(cls, value: object) -> object:
        return _split(value)

    @field_validator("trace_dir", mode="before")
    @classmethod
    def _empty_path(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("today", mode="before")
    @classmethod
    def _empty_today(cls, value: object) -> object:
        return None if value in ("", "none", "None") else value

    @property
    def resolved_llm_model(self) -> str:
        """The model to use: the configured one, else the provider's default."""
        return self.llm_model or DEFAULT_MODELS[self.llm_provider]

    @property
    def resolved_embedding_model(self) -> str:
        """The embedding model to use: the configured one, else the default of the embeddings provider."""
        return self.embedding_model or DEFAULT_EMBEDDING_MODELS[self.embeddings]

    @property
    def effective_today(self) -> dt.date:
        """The date questions are relative to: the pinned ``today`` (demo), else the current date in UTC."""
        return self.today or dt.datetime.now(dt.UTC).date()

    @property
    def resolved_reader_url(self) -> str:
        """The reader role's connection string (the owner URL with the reader's user and password)."""
        if self.reader_database_url:
            return self.reader_database_url
        parts = urlsplit(self.database_url)
        host = parts.hostname or "localhost"
        netloc = f"{quote(self.reader_role)}:{quote(self.reader_password)}@{host}"
        if parts.port:
            netloc += f":{parts.port}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


ENV_FILE_VARIABLE = "TALLY_ENV_FILE"
"""Selects the dotenv file the settings read (default .env), e.g. examples/lumora/lumora.env for the demo profile."""


def load_settings() -> Settings:
    """Settings read now from the environment and the dotenv file named by TALLY_ENV_FILE (default .env)."""
    return Settings(_env_file=os.environ.get(ENV_FILE_VARIABLE) or ".env")


@lru_cache
def get_settings() -> Settings:
    """Return the settings of the current profile (FastAPI dependency)."""
    return load_settings()
