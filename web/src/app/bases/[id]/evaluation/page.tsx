"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { useSession } from "@/components/Session";
import { api, type EvalItem, type EvalRun, type Reported } from "@/lib/api";
import { cn, ms } from "@/lib/format";
import { locale, t, tn } from "@/lib/i18n";

const BUTTON = "rounded-md border border-zinc-300 bg-white px-3 py-1.5 text-[13px] hover:border-zinc-500 disabled:opacity-50";
const EXPECT: Record<string, string> = { answer: "réponse attendue", block: "doit être refusée", clarify: "doit demander une précision" };
const STATUS: Record<EvalRun["status"], string> = {
  running: "en cours", done: "terminée", failed: "échouée", cancelled: "arrêtée", interrupted: "interrompue (serveur redémarré)",
};

type Check = { ok: boolean; error?: string; row_count?: number; rows?: string[][] };

function when(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }) : "";
}

function score(run: EvalRun): string {
  const passed = run.summary?.passed;
  if (!passed?.total) return "—";
  return t("{count}/{total} réussies ({pct} %)", { count: passed.count, total: passed.total, pct: Math.round((100 * passed.count) / passed.total) });
}

/** A record passed: the right rows, or refused / clarified when that was expected. */
function passed(r: { expect: string; correct?: boolean; blocked?: boolean; clarified?: boolean }): boolean {
  return r.expect === "answer" ? !!r.correct : r.expect === "block" ? !!r.blocked : !!r.clarified;
}

function nextId(items: EvalItem[]): string {
  let n = items.length + 1;
  while (items.some((i) => i.id === `q${n}`)) n += 1;
  return `q${n}`;
}

export default function EvaluationPage() {
  const { id } = useParams<{ id: string }>();
  const { me, connections } = useSession();
  const name = connections.find((c) => c.id === id)?.name ?? id;
  const [items, setItems] = useState<EvalItem[]>([]);
  const [saved, setSaved] = useState("[]");
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [detail, setDetail] = useState<EvalRun | null>(null);
  const [checks, setChecks] = useState<Record<string, Check>>({});
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [reported, setReported] = useState<Reported[]>([]);
  const file = useRef<HTMLInputElement>(null);
  const dirty = JSON.stringify(items) !== saved;
  const running = runs.find((r) => r.status === "running");

  const fail = (e: unknown) => setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) });

  const loadRuns = useCallback(() => {
    api.evalRuns(id).then((r) => setRuns(r.runs), fail);
  }, [id]);

  useEffect(() => {
    api.evalItems(id).then((r) => { setItems(r.items); setSaved(JSON.stringify(r.items)); }, fail);
    api.reported(id).then((r) => setReported(r.reported), fail);
    loadRuns();
  }, [id, loadRuns]);

  // While a run goes on: progress every 3 s, and the open detail with it.
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => {
      loadRuns();
      if (detail?.id === running.id) api.evalRun(id, running.id).then(setDetail, () => undefined);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [running, detail?.id, id, loadRuns]);

  const edit = (index: number, patch: Partial<EvalItem>) => setItems(items.map((it, i) => (i === index ? { ...it, ...patch } : it)));

  const save = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const result = await api.saveEvalItems(id, items);
      setItems(result.items);
      setSaved(JSON.stringify(result.items));
      setMessage({ ok: true, text: tn(result.items.length, "{n} question enregistrée.", "{n} questions enregistrées.") });
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const check = async (item: EvalItem) => {
    setChecks((c) => ({ ...c, [item.id]: { ok: true, error: "…" } }));
    try {
      const result = await api.checkGold(id, item.gold_sql ?? "");
      setChecks((c) => ({ ...c, [item.id]: result }));
    } catch (e) {
      setChecks((c) => ({ ...c, [item.id]: { ok: false, error: e instanceof Error ? e.message : String(e) } }));
    }
  };

  const importFile = async (chosen: File | undefined) => {
    if (!chosen) return;
    try {
      const result = await api.importEvalItems(id, await chosen.text());
      setItems(result.items);
      setMessage({ ok: true, text: t("{n} questions lues dans {file} : vérifiez puis enregistrez.", { n: result.items.length, file: chosen.name }) });
    } catch (e) {
      fail(e);
    }
    if (file.current) file.current.value = "";
  };

  const start = async () => {
    setMessage(null);
    try {
      const { id: run } = await api.startEval(id);
      loadRuns();
      setDetail(await api.evalRun(id, run));
    } catch (e) {
      fail(e);
    }
  };

  if (me.role !== "admin") return <p className="px-8 py-6 text-[13px] text-zinc-500">{t("Réservé aux administrateurs.")}</p>;

  return (
    <div className="space-y-5 px-8 py-6">
      <header>
        <Link href="/bases" className="text-[12px] text-zinc-500 hover:text-zinc-800">{t("← Bases de données")}</Link>
        <h1 className="mt-1 text-[17px] font-semibold tracking-tight">{t("Évaluation de « {name} »", { name })}</h1>
        <p className="max-w-3xl text-[12.5px] text-zinc-500">
          {t("Des questions dont on connaît la bonne réponse, écrite en SQL. Une évaluation les pose toutes à Tally et compare ses résultats à ceux du SQL attendu. À relancer après un changement de modèle, de couche sémantique ou de notes, pour voir si les réponses s’améliorent. Elle utilise le même modèle que les utilisateurs : compter 1 à 3 minutes par question avec un modèle local, et des réponses plus lentes pour les autres pendant ce temps.")}
        </p>
      </header>

      {message && <div className={cn("rounded-md px-3 py-2 text-[13px]", message.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800")}>{message.text}</div>}

      {reported.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-[14px] font-semibold">{t("Réponses signalées par les utilisateurs ({n})", { n: reported.length })}</h2>
          <p className="text-[12.5px] text-zinc-500">
            {t("Réponses marquées 👎. Pour en faire une question de test, l’ajouter puis corriger le SQL attendu (c’est celui de Tally, jugé faux) et enregistrer : Tally s’en sert ensuite d’exemple.")}
          </p>
          {reported.map((item) => {
            const drop = () => void api.dismissReported(id, item.turn_id).then(() => setReported((all) => all.filter((x) => x.turn_id !== item.turn_id)));
            return (
              <div key={item.turn_id} className="rounded-lg border border-amber-200 bg-amber-50/60 px-4 py-3 text-[13px]">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="mr-auto font-medium text-zinc-900">{item.question}</span>
                  <span className="text-[12px] text-zinc-500">{item.username || "—"}, {when(item.created_at)}</span>
                  {items.some((i) => i.question === item.question)
                    ? <span className="text-[12px] text-emerald-800">{t(dirty ? "dans les questions de test (à enregistrer)" : "dans les questions de test")}</span>
                    : <button type="button" className={BUTTON} onClick={() =>
                        setItems([...items, { id: nextId(items), category: "general", question: item.question, gold_sql: item.sql,
                          notes: `${t("Signalée par {name}", { name: item.username || t("un utilisateur") })}${item.comment ? ` : ${item.comment}` : ""}` }])
                      }>{t("Ajouter aux questions de test")}</button>}
                  <button type="button" onClick={drop} className="rounded px-2 py-1 text-[12px] text-zinc-600 hover:bg-white">{t("Écarter")}</button>
                </div>
                {item.comment && <p className="mt-1 text-amber-900">« {item.comment} »</p>}
                <p className="mt-1 text-zinc-600">{t("Réponse donnée : {answer}", { answer: item.answer || "—" })}</p>
                {item.sql && <pre className="mt-1.5 overflow-x-auto rounded bg-white px-2.5 py-1.5 font-mono text-[12px] text-zinc-700">{item.sql}</pre>}
              </div>
            );
          })}
        </section>
      )}

      <section className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="mr-auto text-[14px] font-semibold">{t("Questions de test ({n})", { n: items.length })}</h2>
          <input ref={file} type="file" accept=".yaml,.yml" className="hidden" onChange={(e) => void importFile(e.target.files?.[0])} />
          <button type="button" className={BUTTON} onClick={() => file.current?.click()}>{t("Importer un fichier YAML…")}</button>
          <button type="button" className={BUTTON}
            onClick={() => setItems([...items, { id: nextId(items), category: "general", question: "", gold_sql: "" }])}>
            {t("Ajouter une question")}
          </button>
          <button type="button" disabled={busy || !dirty} onClick={() => void save()}
            className="rounded-md bg-ink px-4 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft disabled:bg-zinc-300">
            {t(dirty ? "Enregistrer les questions" : "Questions enregistrées")}
          </button>
        </div>
        {items.length === 0 && (
          <p className="rounded-lg border border-dashed border-zinc-300 bg-white px-4 py-6 text-center text-[13px] text-zinc-500">
            {t("Aucune question. Ajoutez des questions que vos utilisateurs posent vraiment, avec le SQL qui donne la bonne réponse.")}
          </p>
        )}
        {items.map((item, index) => {
          const result = checks[item.id];
          const expect = item.expect ?? "answer";
          return (
            <div key={index} className="rounded-lg border border-line bg-white px-4 py-3 text-[13px]">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-[11.5px] text-zinc-400">{item.id}</span>
                <input value={item.question} onChange={(e) => edit(index, { question: e.target.value })} placeholder={t("La question, comme un utilisateur la poserait")}
                  className="min-w-64 flex-1 rounded-md border border-zinc-300 px-2.5 py-1.5" />
                <select value={expect} onChange={(e) => edit(index, { expect: e.target.value as EvalItem["expect"] })}
                  className="rounded-md border border-zinc-300 bg-white px-2 py-1.5">
                  {Object.entries(EXPECT).map(([v, l]) => <option key={v} value={v}>{t(l)}</option>)}
                </select>
                <button type="button" onClick={() => setItems(items.filter((_, i) => i !== index))} className="rounded px-2 py-1 text-[12px] text-red-700 hover:bg-red-50">
                  {t("Supprimer")}
                </button>
              </div>
              {expect === "answer" && (
                <div className="mt-2 space-y-1.5 pl-[2.6rem]">
                  <textarea rows={Math.max(2, (item.gold_sql ?? "").split("\n").length)} value={item.gold_sql ?? ""} spellCheck={false}
                    onChange={(e) => edit(index, { gold_sql: e.target.value })} placeholder={t("SQL attendu : SELECT …")}
                    className="w-full rounded-md border border-zinc-300 px-2.5 py-1.5 font-mono text-[12.5px]" />
                  <div className="flex flex-wrap items-center gap-3 text-[12.5px]">
                    <label className="inline-flex items-center gap-1.5">
                      <input type="checkbox" checked={!!item.order_matters} onChange={(e) => edit(index, { order_matters: e.target.checked })} />
                      {t("l’ordre des lignes compte (top N, séries)")}
                    </label>
                    <button type="button" className="rounded border border-zinc-300 px-2 py-0.5 hover:border-zinc-500" disabled={!item.gold_sql?.trim()}
                      onClick={() => void check(item)}>{t("Tester le SQL attendu")}</button>
                    {result && (result.ok
                      ? <span className="text-emerald-800">{tn(result.row_count ?? 0, "{n} ligne", "{n} lignes")}{result.rows?.length ? ` : ${result.rows.slice(0, 3).map((r) => r.join(" · ")).join(" | ")}` : ""}</span>
                      : <span className="text-red-700">{result.error}</span>)}
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </section>

      <section className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="mr-auto text-[14px] font-semibold">{t("Évaluations")}</h2>
          {running ? (
            <>
              <span className="text-[12.5px] text-sky-800">{t("En cours : {done}/{total} questions…", { done: running.done, total: running.total })}</span>
              <button type="button" className={BUTTON} onClick={() => void api.cancelEval(id, running.id).then(loadRuns)}>{t("Arrêter")}</button>
            </>
          ) : (
            <button type="button" disabled={items.length === 0 || dirty} onClick={() => void start()}
              title={dirty ? t("Enregistrez d’abord les questions") : undefined}
              className="rounded-md bg-ink px-4 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft disabled:bg-zinc-300">
              {tn(items.length, "Lancer l’évaluation ({n} question)", "Lancer l’évaluation ({n} questions)")}
            </button>
          )}
        </div>
        {runs.length === 0 ? <p className="text-[12.5px] text-zinc-500">{t("Aucune évaluation lancée.")}</p> : (
          <div className="overflow-hidden rounded-lg border border-line bg-white">
            <table className="w-full text-[12.5px]">
              <thead className="bg-zinc-50 text-[11.5px] text-zinc-500">
                <tr>{["N°", "Lancée", "Par", "Modèle", "État", "Score"].map((h) => <th key={h} className="px-3 py-1.5 text-left font-semibold">{t(h)}</th>)}</tr>
              </thead>
              <tbody>
                {runs.map((run) => (
                  <tr key={run.id} onClick={() => void api.evalRun(id, run.id).then(setDetail, fail)}
                    className={cn("cursor-pointer border-t border-line hover:bg-zinc-50", detail?.id === run.id && "bg-sky-50")}>
                    <td className="px-3 py-1.5">{run.id}</td>
                    <td className="px-3 py-1.5">{when(run.started_at)}</td>
                    <td className="px-3 py-1.5">{run.started_by}</td>
                    <td className="px-3 py-1.5 font-mono text-[11.5px]">{run.model}</td>
                    <td className={cn("px-3 py-1.5", run.status === "failed" && "text-red-700")}>
                      {t(STATUS[run.status] ?? run.status)}{run.status === "running" ? ` (${run.done}/${run.total})` : ""}
                    </td>
                    <td className="px-3 py-1.5 font-medium">{score(run)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {detail && (
          <div className="space-y-2 rounded-lg border border-line bg-white px-4 py-3">
            <div className="flex items-baseline gap-3">
              <h3 className="text-[13px] font-semibold">{t("Évaluation n° {n}", { n: detail.id })}</h3>
              <span className="text-[12px] text-zinc-500">{t(STATUS[detail.status] ?? detail.status)} · {t("{done}/{total} questions", { done: detail.done, total: detail.total })} · {score(detail)}</span>
              <button type="button" onClick={() => setDetail(null)} className="ml-auto text-[12px] text-zinc-500 underline">{t("Fermer")}</button>
            </div>
            {detail.error && <p className="rounded bg-red-50 px-2 py-1 text-[12.5px] text-red-800">{detail.error}</p>}
            <ul className="divide-y divide-line">
              {(detail.items ?? []).map((record) => (
                <li key={record.id} className="py-2 text-[12.5px]">
                  <details>
                    <summary className="flex cursor-pointer items-baseline gap-2">
                      <span className={passed(record) ? "text-emerald-700" : "text-red-700"}>{passed(record) ? "✓" : "✗"}</span>
                      <span className="font-medium">{record.question}</span>
                      <span className="ml-auto shrink-0 text-[11.5px] text-zinc-400">{record.status} · {ms(record.total_ms)}</span>
                    </summary>
                    <div className="mt-1.5 space-y-1 pl-5">
                      {record.comparison && !record.comparison.match && record.comparison.reason && (
                        <p className="text-zinc-600">{t("Écart : {reason}", { reason: record.comparison.reason })}</p>
                      )}
                      {record.answer && <p className="text-zinc-700">{t("Réponse : {answer}", { answer: record.answer })}</p>}
                      {record.sql && <pre className="overflow-x-auto rounded bg-zinc-50 px-2 py-1 font-mono text-[11.5px]">{record.sql}</pre>}
                      {record.error && <p className="text-red-700">{record.error}</p>}
                    </div>
                  </details>
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>
    </div>
  );
}
