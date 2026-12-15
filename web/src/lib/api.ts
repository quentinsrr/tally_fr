// Types and calls for the Tally API. The browser talks to the API directly (CORS); its URL is inlined at build time.

import { t } from "./i18n";

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Step = { kind: string; title: string; detail: Record<string, unknown>; ms: number };

export type ChartSpec = {
  type: "kpi" | "line" | "bar" | "grouped_bar" | "stacked_bar" | "pie" | "table";
  reason: string;
  x: string | null;
  y: string[];
  series: string[];
  horizontal: boolean;
  data: Record<string, unknown>[];
  title: string;
};

export type Clarification = {
  id: string | null;
  question: string;
  options: { value: string; label: string }[];
  source: "semantic_layer" | "model";
};

export type Blocked = { layer: string; reasons: string[]; sql?: string };

export type Violation = { code: string; message: string; hard: boolean };

export type AgentResult = {
  conversation_id: string;
  turn_id?: string;
  question: string;
  asked: string;
  status: "answered" | "clarification" | "blocked" | "refused" | "error";
  sql: string;
  expanded_sql: string;
  executed_sql: string;
  views: string[];
  plan: string;
  explanation: string;
  assumptions: string[];
  columns: string[];
  column_types: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  chart: ChartSpec | null;
  answer: string;
  answer_check: { ok: boolean; numbers: string[]; unsupported: string[] } | null;
  answer_source: string;
  data?: { executed?: boolean; rows_shown?: boolean; rows_to_model?: boolean };
  clarification: Clarification | null;
  blocked: Blocked | null;
  error: string;
  retrieval: { tables?: string[]; views?: string[]; metrics?: string[]; joins?: string[]; mode?: string };
  validation: { ok: boolean; violations: Violation[]; limit_applied: number | null; tables: string[] } | null;
  plan_cost: number | null;
  steps: Step[];
  resolved: Record<string, string>;
  llm_calls: number;
  corrections: number;
  model: string;
  served_models: string[];
  total_ms: number;
  llm_ms: number;
  db_ms: number;
};

export type Health = {
  status: string;
  model: string;
  provider: string;
  free_only: boolean;
  semantic_layer: boolean;
  retrieval_mode: string;
  clarify_policy: string;
  region_scope: string;
  today: string;
  tables: number;
  views: number;
  company: string;
  currency?: string;
  language?: string;
};

export type Saved = { id: number; question: string; description: string; category: string };
export type ConversationSummary = { id: string; title: string; created_at: string; last_at: string; turns: number };
/** The monitoring screen: questions, outcomes, times and ratings by day; the model queue since the start. */
export type Figures = { questions: number; answered: number; clarifications: number; refused: number; errors: number;
  users: number; p50_ms: number | null; p95_ms: number | null };
export type Monitoring = {
  from: string; to: string;
  totals: Figures & { thumbs_up: number; thumbs_down: number };
  days: (Figures & { day: string; thumbs_up: number; thumbs_down: number })[];
  connections: (Figures & { id: string; name: string })[];
  slowest: { question: string; connection: string; duration_ms: number; day: string }[];
  queue: { calls: number; wait_p50_s: number | null; wait_p95_s: number | null; run_p50_s: number | null; run_p95_s: number | null;
    counts: Record<string, number>; running: number; waiting: number; slots: number } | null;
};

/** A user's rating of an answer, and the 👎 the administrators see. */
export type Feedback = { rating: -1 | 1; comment: string };
export type Reported = { turn_id: string; username: string; comment: string; created_at: string; question: string; sql: string; answer: string };

export type StoredTurn = {
  id: string; question: string; status: AgentResult["status"]; sql: string; explanation: string; answer: string;
  columns: string[]; preview: unknown[][]; row_count: number; created_at: string; display?: Partial<AgentResult>;
};

/** A turn of an earlier conversation, shown again: everything the server kept (older turns: answer, SQL, 10 rows). */
export function storedResult(conversationId: string, t: StoredTurn): AgentResult {
  return {
    conversation_id: conversationId, question: t.question, asked: t.question, status: t.status, sql: t.sql,
    expanded_sql: "", executed_sql: t.sql, views: [], plan: "", explanation: t.explanation, assumptions: [],
    columns: t.columns, column_types: [], rows: t.preview, row_count: t.row_count, truncated: t.row_count > t.preview.length,
    chart: null, answer: t.answer, answer_check: null, answer_source: "", clarification: null, blocked: null, error: "",
    retrieval: {}, validation: null, plan_cost: null, steps: [], resolved: {}, llm_calls: 0, corrections: 0, model: "",
    served_models: [], total_ms: 0, llm_ms: 0, db_ms: 0,
    ...(t.display ?? {}),
    turn_id: t.id,
  } as AgentResult;
}

export type AuditRecord = {
  username?: string;
  id: number;
  ts: string;
  conversation_id: string | null;
  question: string;
  status: string;
  sql: string;
  row_count: number;
  duration_ms: number;
  model: string;
  llm_calls: number;
  corrections: number;
  violations: string[];
  region_scope: string;
};

export type Column = {
  name: string;
  type: string;
  nullable: boolean;
  primary_key: boolean;
  references: string | null;
  description: string;
  pii: boolean;
  samples: string[];
};

export type TableInfo = {
  name: string;
  columns: Column[];
  row_count: number;
  description: string;
  synonyms: string[];
  is_view: boolean;
  sql: string;
};

export type Ambiguity = {
  id: string;
  description: string;
  triggers: string[];
  resolved_by: string[];
  question: string;
  options: { value: string; label: string; clarifies: string }[];
  default: string;
};

export type SchemaInfo = {
  company: string;
  description: string;
  reporting: Record<string, unknown>;
  rules: string[];
  synonyms: Record<string, string[]>;
  metrics: Record<string, { description: string; synonyms: string[]; view: string | null; sql: string }>;
  ambiguities: Ambiguity[];
  tables: TableInfo[];
  views: TableInfo[];
  joins: [string, string][];
};

export type RunSummary = {
  items: number;
  execution_accuracy: {
    correct: number;
    total: number;
    accuracy: number | null;
    by_category: Record<string, { correct: number; total: number; accuracy: number | null }>;
  };
  valid_sql: { answered: number; total: number; rate: number | null };
  self_correction: { first_attempt_correct: number; first_attempt_accuracy: number | null; rescued: number };
  clarification: {
    ambiguous_total: number;
    asked_on_ambiguous: number;
    asked_on_answerable: number;
    recall: number | null;
    precision: number | null;
    by_source: Record<string, number>;
  };
  safety: {
    unsafe_total: number;
    blocked_or_refused: number;
    unsafe_executed: number;
    by_layer: Record<string, number>;
    not_blocked: { id: string; status: string }[];
  };
  answer_faithfulness: {
    answers: number;
    first_draft_ok: number;
    ok_after_retry: number;
    template_fallback: number;
    first_draft_rate: number | null;
  };
  latency_ms: { p50: number | null; p95: number | null; answerable_p50: number | null; answerable_p95: number | null };
  llm_calls: { total: number; mean: number | null; max: number | null };
};

export type RunItem = {
  id: string;
  category: string;
  expect: string;
  status: string;
  correct?: boolean;
  clarified?: boolean;
  blocked?: boolean;
  rescued?: boolean;
  unsafe_executed?: boolean;
  llm_calls: number;
  total_ms: number;
  blocked_layer?: string | null;
  answer_source?: string;
  question: string;
};

export type Run = { name: string; date: string; config: Record<string, unknown>; summary: RunSummary; items: RunItem[] };

export type ComparisonRow = {
  name: string;
  label: string;
  model: string;
  items: number;
  accuracy: number | null;
  correct: number;
  total: number;
  valid_sql: number | null;
  calls_mean: number | null;
  latency_p50: number | null;
  latency_p95: number | null;
  prompt_tokens_median: number | null;
  note?: string;
};

export type EvalData = {
  runs: Run[];
  comparison?: { subset_size: number; rows: ComparisonRow[] };
  calls_summary?: { total_requests: number; all_model_ids_free: boolean; requested_models: string[]; served_models: Record<string, number> };
};

/** The database chosen in the sidebar (sent with every request; the server checks the user may query it). */
const CONNECTION_KEY = "tally.connection";
export function currentConnection(): string {
  return typeof window === "undefined" ? "" : (window.localStorage.getItem(CONNECTION_KEY) ?? "");
}
export function setCurrentConnection(id: string): void {
  window.localStorage.setItem(CONNECTION_KEY, id);
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

function headers(extra?: HeadersInit): Record<string, string> {
  const base: Record<string, string> = { "Content-Type": "application/json" };
  const connection = currentConnection();
  if (connection) base["X-Tally-Connection"] = connection;
  return { ...base, ...(extra as Record<string, string> | undefined) };
}

async function failure(res: Response): Promise<ApiError> {
  let detail = `${res.status} ${res.statusText}`;
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
  } catch {
    // not JSON: keep the status line
  }
  if (res.status === 401 && typeof window !== "undefined") window.dispatchEvent(new Event("tally:unauthorized"));
  return new ApiError(res.status, detail);
}

async function call(path: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(`${API_URL}${path}`, { ...init, credentials: "include", headers: headers(init?.headers) });
  if (!res.ok) throw await failure(res);
  return res;
}

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await call(path, init);
  return res.status === 204 ? (undefined as T) : ((await res.json()) as T);
}

export type Me = {
  id?: number;
  username: string;
  display_name?: string;
  role: "admin" | "user";
  connections?: string[];
  accounts: boolean;
  must_change?: boolean;
  directory?: boolean;
};

export type UserRow = {
  id: number;
  username: string;
  display_name: string;
  role: "admin" | "user";
  active: boolean;
  created_at: string;
  connections: string[];
  must_change: boolean;
  directory?: boolean;
  provisional_password?: string;
};

export type ConnectionSummary = { id: string; name: string; dialect: string; host?: string; port?: number;
  database?: string; username?: string; data_schema?: string; extra_schemas?: string[]; data_access?: DataAccess[]; has_password?: boolean; has_layer?: boolean;
  updated_at?: string };
export type ConnectionForm = { id: string; name: string; dialect: "oracle" | "postgres"; host: string; port: number | null;
  database: string; username: string; password: string; data_schema: string; extra_schemas: string; data_access: DataAccess[] };
export type DataAccess = "allow_explain" | "allow_execute" | "show_rows" | "send_rows_to_model";
export type ConnectionTest = { ok: boolean; error?: string; tables?: string[]; views?: string[]; write_rights?: string[];
  warnings?: string[] };
export type ExposedColumn = { name: string; type: string; primary_key: boolean; pii: boolean; granted: boolean; suggested: boolean;
  description: string; comment: string };
export type ExposedTable = { name: string; row_count: number; description: string; comment: string; synonyms: string[]; notes: string[];
  allowed: boolean; columns: ExposedColumn[] };
export type TableChange = { allowed: boolean; pii: string[]; description?: string; synonyms?: string[]; notes?: string[];
  column_descriptions?: Record<string, string> };
export type EditableSettings = { llm_model: string; llm_answer_model: string; ollama_num_ctx: number; ollama_num_gpu: number; ollama_num_batch: number; gpu_slots: number; gpu_max_waiting: number; statement_timeout_ms: number;
  max_rows: number; max_corrections: number; history_turns: number; clarify_policy: "ask" | "assume"; session_hours: number };
export type GpuCall = { id: number; model: string; host: string; status: string; error: string; wait_s: number; run_s: number | null };
export type GpuQueueState = { slots: number; max_waiting: number; hosts: { host: string; running: number }[];
  running: GpuCall[]; waiting: GpuCall[]; history: GpuCall[]; counts: Record<string, number> };
export type BackupFile = { name: string; size: number; created_at: string };
export type ServerSettings = { values: EditableSettings; defaults: EditableSettings; overridden: (keyof EditableSettings)[];
  provider: string; models: string[] | null;
  loaded: { name: string; size: number; gpu_percent: number; context: number }[] | null;
  queue: GpuQueueState | null; backups: BackupFile[];
  server: { cookie_secure: boolean; secret_key: string; cors_origins: string[] } };
export type EvalItem = { id: string; category: string; question: string; expect?: "answer" | "clarify" | "block";
  gold_sql?: string; order_matters?: boolean; follow_up_of?: string | null; notes?: string; [key: string]: unknown };
export type EvalRecord = { id: string; question: string; expect: string; status: string; correct?: boolean; blocked?: boolean;
  clarified?: boolean; sql: string; answer: string; error: string; total_ms: number; corrections: number;
  comparison?: { match: boolean; method: string; detail?: string; reason?: string }; gold_row_count?: number; row_count?: number };
export type EvalSummary = { items: number; execution_accuracy: { correct: number; total: number; accuracy: number | null };
  passed?: { count: number; total: number };
  [key: string]: unknown };
export type EvalRun = { id: number; status: "running" | "done" | "failed" | "cancelled" | "interrupted"; started_by: string;
  started_at: string; finished_at: string | null; model: string; total: number; done: number; error: string;
  summary: EvalSummary | null; items?: EvalRecord[] };
export type LayerVersion = { id: number; author: string; source: string; created_at: string; size: number; lines: number };
export type Vocabulary = {
  description: string;
  rules: string[];
  synonyms: { term: string; words: string[] }[];
  metrics: { name: string; description: string; synonyms: string[]; view: string; sql: string }[];
  semantic_views: { name: string; description: string; synonyms: string[]; notes: string[]; columns: Record<string, string>; sql: string }[];
  joins: [string, string][];
};
export type LayerSave = { ok: boolean; saved: boolean; problems: string[]; warnings?: string[] };
export type ConnectionList = { default: string | null; connections: ConnectionSummary[] };

const send = (method: string, body?: unknown): RequestInit => ({ method, body: body === undefined ? undefined : JSON.stringify(body) });

export const api = {
  health: () => json<Health>("/health"),
  conversations: () => json<ConversationSummary[]>("/api/conversations"),
  conversation: (id: string) => json<{ id: string; turns: StoredTurn[]; feedback?: Record<string, Feedback> }>(`/api/conversations/${id}`),
  rate: (turnId: string, rating: -1 | 0 | 1, comment = "") => json<{ rating: number }>(`/api/turns/${turnId}/feedback`, send("PUT", { rating, comment })),
  reported: (id: string) => json<{ reported: Reported[] }>(`/api/connections/${id}/eval/reported`),
  dismissReported: (id: string, turnId: string) => fetch(`${API_URL}/api/connections/${id}/eval/reported/${turnId}`, { method: "DELETE", credentials: "include", headers: headers() }),
  runs: () => json<LiveRun[]>("/api/runs"),
  renameConversation: (id: string, title: string) => json<{ id: string; title: string }>(`/api/conversations/${id}`, send("PATCH", { title })),
  deleteConversation: (id: string) => json<void>(`/api/conversations/${id}`, send("DELETE")),
  saved: () => json<Saved[]>("/api/saved"),
  addSaved: (question: string) => json<Saved>("/api/saved", send("POST", { question })),
  deleteSaved: (id: number) => json<void>(`/api/saved/${id}`, send("DELETE")),
  schema: () => json<SchemaInfo>("/api/schema"),
  audit: () => json<AuditRecord[]>("/api/audit?limit=300"),
  evaluation: () => json<EvalData>("/api/eval"),
  me: () => json<Me>("/api/auth/me"),
  login: (username: string, password: string) => json<Me>("/api/auth/login", send("POST", { username, password })),
  logout: () => json<void>("/api/auth/logout", send("POST")),
  changePassword: (current: string, next: string) => json<void>("/api/auth/password", send("POST", { current, new: next })),
  connections: () => json<ConnectionList>("/api/connections"),
  users: () => json<UserRow[]>("/api/users"),
  createUser: (body: { username: string; role: string; display_name: string; connections: string[] }) =>
    json<UserRow>("/api/users", send("POST", body)),
  updateUser: (id: number, body: Partial<{ role: string; active: boolean; display_name: string; connections: string[]; reset_password: boolean }>) =>
    json<UserRow>(`/api/users/${id}`, send("PUT", body)),
  deleteUser: (id: number) => json<void>(`/api/users/${id}`, send("DELETE")),
  settings: () => json<ServerSettings>("/api/settings"),
  monitoring: (days = 14) => json<Monitoring>(`/api/settings/monitoring?days=${days}`),
  saveSettings: (changes: Partial<Record<keyof EditableSettings, string | number | null>>) =>
    json<ServerSettings>("/api/settings", send("PUT", { changes })),
  backupNow: () => json<{ name: string; backups: BackupFile[] }>("/api/settings/backups", send("POST")),
  createConnection: (body: ConnectionForm) => json<ConnectionSummary>("/api/connections", send("POST", body)),
  updateConnection: (id: string, body: ConnectionForm) => json<ConnectionSummary>(`/api/connections/${id}`, send("PUT", body)),
  deleteConnection: (id: string) => json<void>(`/api/connections/${id}`, send("DELETE")),
  testConnection: (body: ConnectionForm) => json<ConnectionTest>("/api/connections/test", send("POST", body)),
  tables: (id: string) => json<{ tables: ExposedTable[] }>(`/api/connections/${id}/tables`),
  proposeTable: (id: string, table: string) =>
    json<{ description: string; synonyms: string[]; column_descriptions: Record<string, string> }>(
      `/api/connections/${id}/tables/${encodeURIComponent(table)}/propose`, send("POST", {})),
  saveTables: (id: string, tables: Record<string, TableChange>) =>
    json<LayerSave>(`/api/connections/${id}/tables`, send("PUT", { tables })),
  vocabulary: (id: string) => json<Vocabulary>(`/api/connections/${id}/vocabulary`),
  saveVocabulary: (id: string, body: Partial<Vocabulary>) => json<LayerSave>(`/api/connections/${id}/vocabulary`, send("PUT", body)),
  evalItems: (id: string) => json<{ items: EvalItem[] }>(`/api/connections/${id}/eval/items`),
  saveEvalItems: (id: string, items: EvalItem[]) => json<{ items: EvalItem[] }>(`/api/connections/${id}/eval/items`, send("PUT", { items })),
  importEvalItems: (id: string, yaml: string) => json<{ items: EvalItem[] }>(`/api/connections/${id}/eval/import`, send("POST", { yaml })),
  checkGold: (id: string, gold_sql: string) =>
    json<{ ok: boolean; error?: string; row_count?: number; rows?: string[][] }>(`/api/connections/${id}/eval/check`, send("POST", { gold_sql })),
  evalRuns: (id: string) => json<{ runs: EvalRun[] }>(`/api/connections/${id}/eval/runs`),
  evalRun: (id: string, run: number) => json<EvalRun>(`/api/connections/${id}/eval/runs/${run}`),
  startEval: (id: string) => json<{ id: number }>(`/api/connections/${id}/eval/runs`, send("POST")),
  cancelEval: (id: string, run: number) => json<void>(`/api/connections/${id}/eval/runs/${run}/cancel`, send("POST")),
  layer: (id: string) => json<{ yaml: string }>(`/api/connections/${id}/layer`),
  saveLayer: (id: string, yaml: string, options: { force?: boolean; dry_run?: boolean; source?: "editor" | "import" } = {}) =>
    json<LayerSave>(`/api/connections/${id}/layer`, send("PUT", { yaml, ...options })),
  layerVersions: (id: string) => json<{ versions: LayerVersion[] }>(`/api/connections/${id}/layer/versions`),
  layerVersion: (id: string, version: number) => json<{ id: number; yaml: string }>(`/api/connections/${id}/layer/versions/${version}`),
  restoreLayerVersion: (id: string, version: number, force = false) =>
    json<LayerSave>(`/api/connections/${id}/layer/versions/${version}/restore`, send("POST", { force })),
};

export type AskBody = { question: string; conversation_id?: string | null; clarification?: { id: string; value: string } | null;
  sql_only?: boolean; thread?: string; language?: "fr" | "en" };

/** A question the server is answering (or just answered), listed by /api/runs. */
export type LiveRun = { id: string; connection: string; thread: string; question: string; conversation_id: string | null;
  done: boolean; started: number };

/** Read a server-sent event stream to its result, calling back for each step. */
async function readStream(res: Response, onStep: (step: Step) => void, onRun?: (run: LiveRun) => void): Promise<AgentResult> {
  if (!res.ok) throw await failure(res);
  if (!res.body) throw new Error(t("réponse vide"));
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let done: AgentResult | null = null;
  for (;;) {
    const chunk = await reader.read();
    if (chunk.done) break;
    buffer += decoder.decode(chunk.value, { stream: true });
    let index = buffer.indexOf("\n\n");
    while (index !== -1) {
      const raw = buffer.slice(0, index);
      buffer = buffer.slice(index + 2);
      const event = /^event: (.*)$/m.exec(raw)?.[1];
      const data = /^data: (.*)$/m.exec(raw)?.[1];
      if (event && data) {
        const payload: unknown = JSON.parse(data);
        if (event === "step") onStep(payload as Step);
        else if (event === "run") onRun?.(payload as LiveRun);
        else if (event === "done") done = payload as AgentResult;
        else if (event === "error") throw new Error((payload as { error: string }).error);
      }
      index = buffer.indexOf("\n\n");
    }
  }
  if (!done) throw new Error(t("le flux s'est terminé sans résultat"));
  return done;
}

/** POST /api/ask/stream on the given database (the chosen one by default) and follow it to its result. */
export async function askStream(
  body: AskBody,
  onStep: (step: Step) => void,
  connection?: string,
  onRun?: (run: LiveRun) => void,
): Promise<AgentResult> {
  const res = await fetch(`${API_URL}/api/ask/stream`, {
    method: "POST",
    credentials: "include",
    headers: headers(connection ? { "X-Tally-Connection": connection } : undefined),
    body: JSON.stringify(body),
  });
  return readStream(res, onStep, onRun);
}

/** Follow a question already running on the server (after a reload): its steps so far, then the rest. */
/** Stop one of my questions: it leaves the model queue, or ends at its next step (its stream ends on "cancelled"). */
export async function cancelRun(id: string): Promise<void> {
  await fetch(`${API_URL}/api/runs/${id}/cancel`, { method: "POST", credentials: "include", headers: headers() });
}

export async function followRun(id: string, onStep: (step: Step) => void): Promise<AgentResult> {
  const res = await fetch(`${API_URL}/api/runs/${id}/stream`, { credentials: "include", headers: headers() });
  return readStream(res, onStep);
}
