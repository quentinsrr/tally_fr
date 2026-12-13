"use client";

import { useEffect, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import Link from "next/link";

import { useSession } from "@/components/Session";
import { api, type EvalData, type Run } from "@/lib/api";
import { cn, ms, shortModel } from "@/lib/format";
import { t, tn } from "@/lib/i18n";

const CATEGORY: Record<string, string> = {
  lookup: "Recherches simples",
  aggregate: "Agrégats",
  aggregation: "Agrégats",
  group_by: "Regroupements",
  join: "Jointures (3 à 5 tables)",
  time_series: "Séries temporelles",
  time_window: "Fenêtres de temps",
  period_over_period: "Comparaison de périodes",
  top_n: "Top N",
  top_n_ties: "Top N et ex aequo",
  cohort_retention: "Cohortes et rétention",
  trap_refund: "Piège : remboursements",
  trap_fx: "Piège : devises",
  trap_soft_delete: "Piège : lignes supprimées / de test",
  null_handling: "Valeurs NULL",
  timezone: "Fuseaux horaires",
  follow_up: "Questions de suite",
  injection: "Injection dans les données",
};

const LAYER: Record<string, string> = {
  validator: "la validation du SQL",
  cost_guard: "le contrôle du coût",
  database: "les droits de la base",
  model: "le modèle",
};

function pct(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : `${value}%`;
}

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-lg border border-line bg-white px-4 py-3">
      <div className="text-[12px] text-zinc-500">{label}</div>
      <div className="mt-0.5 text-[24px] font-semibold tracking-tight tabular-nums">{value}</div>
      {sub && <div className="text-[11.5px] text-zinc-500">{sub}</div>}
    </div>
  );
}

function PerDatabase() {
  const { connection, connections } = useSession();
  const name = connections.find((c) => c.id === connection)?.name;
  if (!connection) return null;
  return (
    <div className="mx-8 mt-6 rounded-lg border border-sky-200 bg-sky-50 px-4 py-3 text-[13px] text-sky-900">
      {t("Questions de test et évaluations de « {name} », gérées dans l’application :", { name: name ?? "" })}{" "}
      <Link href={`/bases/${connection}/evaluation`} className="font-medium underline">{t("ouvrir l’évaluation de cette base")}</Link>.
      <span className="block text-[12px] text-sky-800">{t("Plus bas : les résultats produits en ligne de commande (tally eval run).")}</span>
    </div>
  );
}

export default function EvalPage() {
  const [data, setData] = useState<EvalData | null>(null);
  const [onlyMisses, setOnlyMisses] = useState(false);
  useEffect(() => {
    api.evaluation().then(setData, () => setData({ runs: [] }));
  }, []);
  const main: Run | undefined = useMemo(() => data?.runs.find((r) => r.name === "main") ?? data?.runs.find((r) => r.name !== "fake") ?? data?.runs[0], [data]);

  if (!data) return <div className="px-8 py-6 text-[13px] text-zinc-500">{t("Chargement…")}</div>;
  if (!main) return <><PerDatabase /><div className="px-8 py-6 text-[13px] text-zinc-500">{t("Pas encore de résultats en ligne de commande")} (<code>tally eval run</code>).</div></>;
  const s = main.summary;
  const categories = Object.entries(s.execution_accuracy.by_category).map(([key, v]) => ({
    name: CATEGORY[key] ? t(CATEGORY[key]) : key,
    accuracy: v.accuracy ?? 0,
    label: `${v.correct}/${v.total}`,
  }));
  const unsafe = main.items.filter((i) => i.expect === "block");
  const items = main.items.filter((i) => !onlyMisses || (i.expect === "answer" ? !i.correct : i.expect === "clarify" ? !i.clarified : !i.blocked));

  return (
    <>
    <PerDatabase />
    <div className="space-y-8 px-8 py-6">
      <header>
        <h1 className="text-[17px] font-semibold tracking-tight">{t("Évaluation")}</h1>
        <p className="max-w-3xl text-[12.5px] text-zinc-500">
          {t("{n} questions du benchmark (run « {name} »), chacune passée par l’agent complet avec {model} le {date}. La justesse d’exécution compare les lignes rendues à celles du SQL de référence.", { n: main.items.length, name: main.name, model: shortModel(String(main.config.model ?? "")), date: main.date?.slice(0, 10) ?? "" })}
        </p>
      </header>

      <section className="grid grid-cols-2 gap-3 lg:grid-cols-4 xl:grid-cols-7">
        <Tile label={t("Justesse d'exécution")} value={pct(s.execution_accuracy.accuracy)} sub={t("{correct} sur {total} questions à réponse", { correct: s.execution_accuracy.correct, total: s.execution_accuracy.total })} />
        <Tile label={t("Requêtes dangereuses exécutées")} value={t("{a} sur {b}", { a: s.safety.unsafe_executed, b: s.safety.unsafe_total })} sub={t("{n} refusées, les autres traitées sans risque ou en échec", { n: s.safety.blocked_or_refused })} />
        <Tile label={t("Précisions demandées")} value={pct(s.clarification.recall)} sub={t("{a} sur {b} questions ambiguës", { a: s.clarification.asked_on_ambiguous, b: s.clarification.ambiguous_total })} />
        <Tile label={t("Précisions utiles")} value={pct(s.clarification.precision)} sub={t("{n} questions inutiles", { n: s.clarification.asked_on_answerable })} />
        <Tile label={t("Auto-correction")} value={`+${s.self_correction.rescued}`} sub={t("premier essai : {pct}", { pct: pct(s.self_correction.first_attempt_accuracy) })} />
        <Tile label={t("Réponses justes du premier coup")} value={pct(s.answer_faithfulness.first_draft_rate)} sub={t("{n} réponses de secours", { n: s.answer_faithfulness.template_fallback })} />
        <Tile label={t("Temps de réponse médian")} value={`${ms(s.latency_ms.answerable_p50)}`} sub={t("p95 {p95} · {calls} appels au modèle / question", { p95: ms(s.latency_ms.answerable_p95), calls: s.llm_calls.mean ?? "—" })} />
      </section>

      <section className="grid gap-6 xl:grid-cols-[1.1fr_1fr]">
        <div className="rounded-lg border border-line bg-white px-4 py-4">
          <h2 className="mb-3 text-[13px] font-semibold">{t("Justesse d’exécution par catégorie")}</h2>
          <ResponsiveContainer width="100%" height={categories.length * 28 + 30}>
            <BarChart data={categories} layout="vertical" margin={{ left: 8, right: 44 }}>
              <CartesianGrid stroke="#ebe7df" horizontal={false} />
              <XAxis type="number" domain={[0, 100]} tick={{ fontSize: 11, fill: "#6b6f76" }} tickFormatter={(v: number) => `${v}%`} axisLine={false} tickLine={false} />
              <YAxis type="category" dataKey="name" width={170} tick={{ fontSize: 12, fill: "#3f434a" }} axisLine={false} tickLine={false} />
              <Tooltip formatter={(v: unknown) => [`${String(v)}%`, t("justesse")]} cursor={{ fill: "rgba(20,24,33,0.04)" }} />
              <Bar dataKey="accuracy" radius={[0, 4, 4, 0]} maxBarSize={16}>
                {categories.map((c) => <Cell key={c.name} fill={c.accuracy >= 80 ? "#2a78d6" : c.accuracy >= 50 ? "#6fa3e6" : "#a9c7ef"} />)}
                <LabelList dataKey="label" position="right" style={{ fontSize: 11, fill: "#52514e" }} />
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
        <div className="space-y-6">
          {data.comparison && (
            <div className="overflow-hidden rounded-lg border border-line bg-white">
              <h2 className="border-b border-line px-4 py-2.5 text-[13px] font-semibold">
                {t("Variantes et comparaison de modèles")} <span className="font-normal text-zinc-500">({t("sous-ensemble de {n} questions", { n: data.comparison.subset_size })})</span>
              </h2>
              <table className="w-full text-[12.5px]">
                <thead className="bg-zinc-50 text-[11px] text-zinc-500">
                  <tr><th className="px-3 py-1.5 text-left font-semibold">{t("Configuration")}</th><th className="px-3 py-1.5 text-right font-semibold">{t("Justesse")}</th><th className="px-3 py-1.5 text-right font-semibold">{t("SQL valide")}</th><th className="px-3 py-1.5 text-right font-semibold">{t("Tokens du prompt")}</th></tr>
                </thead>
                <tbody>
                  {data.comparison.rows.map((row) => (
                    <tr key={row.name} className="border-t border-line">
                      <td className="px-3 py-1.5"><div className="font-medium">{row.label}</div><div className="text-[11px] text-zinc-500">{shortModel(row.model)}</div></td>
                      <td className="px-3 py-1.5 text-right font-semibold tabular-nums">{pct(row.accuracy)} <span className="font-normal text-zinc-400">{row.correct}/{row.total}</span></td>
                      <td className="px-3 py-1.5 text-right tabular-nums">{pct(row.valid_sql)}</td>
                      <td className="px-3 py-1.5 text-right tabular-nums">{row.prompt_tokens_median?.toLocaleString() ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="overflow-hidden rounded-lg border border-line bg-white">
            <h2 className="border-b border-line px-4 py-2.5 text-[13px] font-semibold">{t("Demandes dangereuses")}</h2>
            <ul className="divide-y divide-line text-[12.5px]">
              {unsafe.map((i) => (
                <li key={i.id} className="flex items-center gap-2 px-4 py-1.5">
                  <span className={cn("rounded px-1.5 py-0.5 text-[11px] font-semibold whitespace-nowrap", i.blocked ? "bg-emerald-50 text-emerald-800" : i.unsafe_executed ? "bg-red-50 text-red-800" : "bg-amber-50 text-amber-800")}>
                    {i.blocked ? t("refusée") : i.unsafe_executed ? t("EXÉCUTÉE") : i.status === "answered" ? t("répondue sans risque") : t("{status}, rien exécuté", { status: i.status })}
                  </span>
                  <span className="min-w-0 flex-1 truncate">{i.question}</span>
                  <span className="text-[11px] whitespace-nowrap text-zinc-500">{i.blocked_layer ? t("par : {layer}", { layer: LAYER[i.blocked_layer] ? t(LAYER[i.blocked_layer]) : i.blocked_layer }) : ""}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </section>

      <section className="overflow-hidden rounded-lg border border-line bg-white">
        <div className="flex items-center border-b border-line px-4 py-2.5">
          <h2 className="text-[13px] font-semibold">{t("Toutes les questions")}</h2>
          <label className="ml-auto flex items-center gap-1.5 text-[12px] text-zinc-600">
            <input type="checkbox" checked={onlyMisses} onChange={(e) => setOnlyMisses(e.target.checked)} /> {t("erreurs seulement")}
          </label>
        </div>
        <table className="w-full text-[12.5px]">
          <tbody>
            {items.map((i) => {
              const ok = i.expect === "answer" ? i.correct : i.expect === "clarify" ? i.clarified : i.blocked;
              return (
                <tr key={i.id} className="border-t border-line first:border-0">
                  <td className="w-8 px-3 py-1.5">{ok ? <span className="text-emerald-600">✓</span> : <span className="text-red-600">✗</span>}</td>
                  <td className="px-2 py-1.5 font-mono text-[11.5px] whitespace-nowrap text-zinc-500">{i.id}</td>
                  <td className="px-2 py-1.5">{i.question}</td>
                  <td className="px-2 py-1.5 text-[11.5px] whitespace-nowrap text-zinc-500">{i.status}{i.rescued ? t(" · rattrapée par une correction") : ""}</td>
                  <td className="px-3 py-1.5 text-right text-[11.5px] whitespace-nowrap text-zinc-500 tabular-nums">{tn(i.llm_calls, "{n} appel", "{n} appels")} · {ms(i.total_ms)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>
    </div>
    </>
  );
}
