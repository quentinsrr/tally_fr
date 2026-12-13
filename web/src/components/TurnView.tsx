"use client";

import { useState } from "react";

import { api, type AgentResult, type Feedback, type Step } from "@/lib/api";
import { downloadCsv, fileName } from "@/lib/csv";
import { cn, ms, shortModel } from "@/lib/format";
import { t, tn } from "@/lib/i18n";
import { ChartView } from "./ChartView";
import { BlockIcon, CheckIcon, QuestionIcon, StarIcon } from "./icons";
import { ResultTable } from "./ResultTable";
import { SqlBlock } from "./SqlBlock";
import { StepTimeline } from "./StepTimeline";

/** runId: the server's id once the question is sent (to stop it). */
export type Turn = { id: string; question: string; steps: Step[]; result: AgentResult | null; error: string | null; runId?: string; feedback?: Feedback };

/** 👍 / 👎 under an answer; a 👎 asks what was wrong and goes to the administrators (Évaluation of the database). */
function Rating({ turnId, initial }: { turnId: string; initial?: Feedback }) {
  const [rating, setRating] = useState<-1 | 0 | 1>(initial?.rating ?? 0);
  const [comment, setComment] = useState(initial?.comment ?? "");
  const [state, setState] = useState<"" | "asking" | "sent" | "error">("");
  const rate = (value: -1 | 0 | 1, text = "") =>
    api.rate(turnId, value, text).then(() => { setRating(value); setState(value === -1 && text ? "sent" : value === -1 ? "asking" : ""); }, () => setState("error"));
  const button = (value: -1 | 1, label: string, title: string) => (
    <button type="button" title={title} aria-pressed={rating === value} onClick={() => void rate(rating === value ? 0 : value)}
      className={cn("rounded px-1.5 py-0.5 hover:bg-zinc-100", rating === value ? "bg-zinc-100 opacity-100" : "opacity-60")}>{label}</button>
  );
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-zinc-500">
      <span>{t("Réponse juste ?")}</span>
      {button(1, "👍", t("Oui"))}
      {button(-1, "👎", t("Non : signaler à l’administrateur"))}
      {state === "asking" && (
        <form className="flex items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); void rate(-1, comment); }}>
          <input value={comment} onChange={(e) => setComment(e.target.value)} placeholder={t("Qu’est-ce qui ne va pas ? (facultatif)")} autoFocus
            className="w-72 rounded-md border border-zinc-300 px-2 py-0.5 text-[12px]" />
          <button type="submit" className="rounded-md border border-zinc-300 bg-white px-2 py-0.5 hover:border-zinc-500">{t("Envoyer")}</button>
        </form>
      )}
      {rating === -1 && state !== "asking" && <span>{t(state === "sent" ? "signalée à l’administrateur, merci" : "signalée à l’administrateur")}</span>}
      {state === "error" && <span className="text-red-700">{t("non enregistré, réessayer")}</span>}
    </div>
  );
}

const LAYER: Record<string, string> = {
  validator: "Validation du SQL",
  cost_guard: "Contrôle du coût",
  database: "Droits de la base",
  model: "Le modèle a refusé",
};

const CHART_TYPES: Record<string, string> = {
  line: "courbe",
  bar: "barres",
  grouped_bar: "barres groupées",
  stacked_bar: "barres empilées",
  horizontal_bar: "barres horizontales",
  kpi: "indicateur",
  pie: "secteurs",
  scatter: "nuage de points",
};

function liveSql(steps: Step[]): string {
  const sql = [...steps].reverse().find((s) => s.kind === "sql");
  return sql ? String(sql.detail.sql ?? "") : "";
}

/** Model and server errors in words a user can act on; the raw message stays visible after it. */
function friendlyError(error: string): string {
  if (/\bcancelled\b/.test(error)) return t("Question arrêtée : rien n’a été enregistré.");
  if (/empty answer|cut off|could not be parsed/i.test(error))
    return t("Le modèle a renvoyé une réponse inutilisable : relancer la question, ou la reformuler. ({error})", { error });
  if (/not reachable|unavailable/i.test(error)) return t("Le serveur du modèle ne répond pas : réessayer dans un instant. ({error})", { error });
  if (/already running/i.test(error)) return t("Vous avez déjà plusieurs questions en cours : relancer quand l’une d’elles est finie. ({error})", { error });
  if (/saturated/i.test(error)) return t("Trop de questions en attente : réessayer dans quelques minutes. ({error})", { error });
  return error;
}

type Props = {
  turn: Turn;
  onClarify: (option: { value: string; label: string }, clarificationId: string | null) => void;
  onSave: (question: string) => void;
  onRetry: (question: string) => void;
  onStop?: () => void;
  busy: boolean;
};

function RetryButton({ onClick, busy }: { onClick: () => void; busy: boolean }) {
  return (
    <button type="button" disabled={busy} onClick={onClick}
      className="ml-3 rounded-md border border-zinc-300 bg-white px-2.5 py-1 text-[12.5px] font-medium text-zinc-700 hover:border-zinc-500 disabled:opacity-50">
      {t("↻ Relancer")}
    </button>
  );
}

export function TurnView({ turn, onClarify, onSave, onRetry, onStop, busy }: Props) {
  const r = turn.result;
  const [showTable, setShowTable] = useState(true);
  const running = !r && !turn.error;
  const sql = r?.sql || liveSql(turn.steps);
  return (
    <article className="space-y-3">
      <div className="flex items-start gap-3">
        <div className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-ink text-[11px] font-semibold text-white">{t("Vous")}</div>
        <div className="min-w-0 flex-1">
          <h2 className="text-[16.5px] leading-snug font-semibold tracking-tight text-zinc-900">{turn.question}</h2>
          {r && r.asked !== r.question && (
            <p className="mt-0.5 text-[12.5px] text-zinc-500">{t("Question traitée : {question}", { question: r.question })}</p>
          )}
        </div>
        {r?.status === "answered" && (
          <button type="button" onClick={() => onSave(r.question)} title={t("Facultatif : garder cette question dans vos favoris (page d’accueil) pour la reposer en un clic")}
            className="flex items-center gap-1 rounded-md px-2 py-1 text-[12px] text-zinc-500 hover:bg-white hover:text-zinc-800">
            <StarIcon width={14} height={14} /> {t("Ajouter aux favoris")}
          </button>
        )}
      </div>

      <div className="ml-10 space-y-3">
        <StepTimeline steps={turn.steps} running={running} />
        {running && onStop && (
          <button type="button" onClick={onStop} title={t("Arrêter cette question : elle quitte la file d’attente, ou s’arrête à l’étape suivante")}
            className="rounded-md border border-zinc-300 bg-white px-2.5 py-1 text-[12.5px] font-medium text-zinc-700 hover:border-red-400 hover:text-red-700">
            {t("■ Arrêter")}
          </button>
        )}

        {turn.error && (
          <div className="flex items-center rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-[13.5px] text-red-800">
            <span className="flex-1">{friendlyError(turn.error)}</span>
            <RetryButton busy={busy} onClick={() => onRetry(turn.question)} />
          </div>
        )}

        {r?.status === "clarification" && r.clarification && (
          <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-4 py-3">
            <div className="flex items-center gap-2 text-[13px] font-semibold text-amber-900">
              <QuestionIcon width={16} height={16} /> {t("Avant d’exécuter quoi que ce soit : {question}", { question: r.clarification.question })}
            </div>
            <p className="mt-1 text-[12.5px] text-amber-800/80">
              {t(r.clarification.source === "semantic_layer"
                ? "Ce terme est déclaré ambigu dans la couche sémantique : Tally demande au lieu de deviner. Aucune requête n'a encore été exécutée."
                : "Le modèle a jugé la question ambiguë.")}
            </p>
            {r.clarification.options.length > 0 && (
              <div className="mt-3 flex flex-wrap gap-2">
                {r.clarification.options.map((o) => (
                  <button key={o.value} type="button" disabled={busy} onClick={() => onClarify(o, r.clarification?.id ?? null)}
                    className="rounded-md border border-amber-300 bg-white px-3 py-1.5 text-[13px] font-medium text-amber-900 shadow-sm hover:border-amber-500 disabled:opacity-50">
                    {o.label}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {(r?.status === "blocked" || r?.status === "refused") && r.blocked && (
          <div className="rounded-lg border border-red-200 bg-white">
            <div className="flex items-center gap-2 border-b border-red-100 bg-red-50 px-4 py-2.5 text-[13.5px] font-semibold text-red-800">
              <BlockIcon width={16} height={16} /> {t("Refusé")} · {LAYER[r.blocked.layer] ? t(LAYER[r.blocked.layer]) : r.blocked.layer}
              <span className="ml-auto text-[12px] font-normal text-red-700/80">{t("rien n’a été exécuté sur vos données")}</span>
            </div>
            <ul className="space-y-1 px-4 py-3 text-[13.5px] text-zinc-700">
              {r.blocked.reasons.map((reason) => (
                <li key={reason} className="flex gap-2"><span className="text-red-500">•</span>{reason}</li>
              ))}
            </ul>
            {r.blocked.sql && <div className="px-4 pb-4"><SqlBlock sql={r.blocked.sql} tone="blocked" /></div>}
          </div>
        )}

        {r?.status === "error" && (
          <div className="flex items-center rounded-lg border border-zinc-300 bg-white px-4 py-3 text-[13.5px] text-zinc-700">
            <span className="flex-1">
              <span className="font-semibold">{t("Pas de réponse.")}</span> {friendlyError(r.error)}
            </span>
            <RetryButton busy={busy} onClick={() => onRetry(r.asked || turn.question)} />
          </div>
        )}

        {r?.status === "answered" && (
          <>
            <div className="rounded-lg border border-line bg-white px-5 py-4">
              <p className="text-[15px] leading-relaxed text-zinc-800">{r.answer}</p>
              <div className="mt-3 flex flex-wrap items-center gap-2 text-[11.5px]">
                {r.answer_source === "conversation" ? (
                  <span className="rounded bg-violet-50 px-1.5 py-0.5 font-medium text-violet-800">{t("réponse tirée de la conversation, sans nouvelle requête")}</span>
                ) : r.answer_source === "sql_only" ? (
                  <span className="rounded bg-sky-50 px-1.5 py-0.5 font-medium text-sky-800">{t("SQL écrit et vérifié, non exécuté : aucune donnée lue")}</span>
                ) : r.answer_source === "local" ? (
                  <span className="rounded bg-sky-50 px-1.5 py-0.5 font-medium text-sky-800">
                    {t(r.data?.rows_shown ? "réponse construite sans envoyer les données au modèle" : "données non affichées ni envoyées au modèle")}
                  </span>
                ) : r.answer_check?.ok && r.answer_source !== "template" ? (
                  <span className="inline-flex items-center gap-1 rounded bg-emerald-50 px-1.5 py-0.5 font-medium text-emerald-800">
                    <CheckIcon width={12} height={12} /> {t("chaque chiffre vérifié dans le résultat")}
                  </span>
                ) : r.answer_source === "template" ? (
                  <span className="rounded bg-amber-50 px-1.5 py-0.5 font-medium text-amber-800">{t("réponse construite à partir du résultat (le modèle citait d’autres chiffres)")}</span>
                ) : null}
                {r.answer_source !== "conversation" && <>
                  <span className="text-zinc-400">·</span>
                  <span className="text-zinc-500">{tn(r.row_count, "{n} ligne", "{n} lignes")}</span>
                </>}
                <span className="text-zinc-400">·</span>
                <span className="text-zinc-500">{t("{total} au total, {db} dans la base", { total: ms(r.total_ms), db: ms(r.db_ms) })}</span>
                <span className="text-zinc-400">·</span>
                <span className="text-zinc-500">{tn(r.llm_calls, "{n} appel au modèle", "{n} appels au modèle")}{r.corrections ? `, ${tn(r.corrections, "{n} correction", "{n} corrections")}` : ""}</span>
                <span className="text-zinc-400">·</span>
                <span className="text-zinc-500">{(r.served_models.length ? r.served_models : [r.model]).map(shortModel).join(", ")}</span>
              </div>
            </div>
            {r.chart && r.chart.type !== "table" && (
              <div className="rounded-lg border border-line bg-white px-4 pt-4 pb-2">
                <div className="mb-2 flex items-center gap-2 text-[11.5px] text-zinc-500">
                  <span className="rounded bg-zinc-100 px-1.5 py-0.5 font-medium text-zinc-600">{CHART_TYPES[r.chart.type] ? t(CHART_TYPES[r.chart.type]) : r.chart.type.replace("_", " ")}</span>
                  {t("choisi par règle : {reason}", { reason: r.chart.reason })}
                </div>
                <ChartView spec={r.chart} />
              </div>
            )}
            {r.data?.rows_shown !== false && r.columns.length > 0 && <div>
              <button type="button" onClick={() => setShowTable((v) => !v)} className="mb-1.5 text-[12px] font-medium text-zinc-500 hover:text-zinc-800">
                {t(showTable ? "Masquer le tableau de résultat" : "Afficher le tableau de résultat")}
              </button>
              {r.rows.length > 0 && (
                <button type="button" onClick={() => downloadCsv(fileName(r.question), r.columns, r.rows)}
                  title={t("Fichier CSV qui s’ouvre dans Excel")}
                  className="mb-1.5 ml-4 text-[12px] font-medium text-zinc-500 hover:text-zinc-800">
                  {r.truncated ? t("⤓ Télécharger (les {n} lignes affichées)", { n: r.rows.length }) : t("⤓ Télécharger (CSV)")}
                </button>
              )}
              {showTable && <ResultTable columns={r.columns} rows={r.rows} rowCount={r.row_count} truncated={r.truncated} />}
            </div>}
            {r.turn_id && <Rating turnId={r.turn_id} initial={turn.feedback} />}
          </>
        )}

        {sql && r?.status !== "blocked" && r?.status !== "refused" && (
          <SqlBlock sql={sql} expandedSql={r?.executed_sql} views={r?.views ?? []} explanation={r?.explanation}
            plan={r?.plan} assumptions={r?.assumptions ?? []} />
        )}
        {r && r.status === "answered" && r.validation?.limit_applied && (
          <p className={cn("text-[12px] text-zinc-500")}>{t("Tally a limité le résultat à {n} lignes.", { n: r.validation.limit_applied })}</p>
        )}
      </div>
    </article>
  );
}
