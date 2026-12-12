"use client";

import { useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { api, type Monitoring } from "@/lib/api";
import { cn, ms } from "@/lib/format";

/** How Tally serves its users: from the audit log, the ratings and the model queue (administrators). */

const BLUE = "#2a78d6"; // questions; median time
const ORANGE = "#d9822b"; // slow answers (95th percentile)
const AXIS = { fontSize: 11, fill: "#6b6f76" };
const PERIODS = [7, 14, 30, 90];

function pct(part: number, whole: number): string {
  return whole ? `${Math.round((100 * part) / whole)} %` : "—";
}
function shortDay(day: string): string {
  return new Date(`${day}T12:00:00Z`).toLocaleDateString("fr-FR", { day: "numeric", month: "short" });
}
function seconds(value: number | null): string {
  return value === null ? "—" : `${value.toLocaleString("fr-FR")} s`;
}

function Tile({ label, value, sub, alert }: { label: string; value: string; sub?: string; alert?: boolean }) {
  return (
    <div className={cn("rounded-lg border bg-white px-4 py-3", alert ? "border-amber-300" : "border-line")}>
      <div className="text-[12px] text-zinc-500">{label}</div>
      <div className="mt-0.5 text-[24px] font-semibold tracking-tight tabular-nums">{value}</div>
      {sub && <div className="text-[11.5px] text-zinc-500">{sub}</div>}
    </div>
  );
}

export default function MonitoringPage() {
  const [days, setDays] = useState(14);
  const [data, setData] = useState<Monitoring | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api.monitoring(days).then(setData, (e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, [days]);

  if (error) return <div className="px-8 py-6 text-[13px] text-red-700">{error}</div>;
  if (!data) return <div className="px-8 py-6 text-[13px] text-zinc-500">Chargement…</div>;
  const t = data.totals;
  const q = data.queue;
  const chartDays = data.days.map((d) => ({ ...d, label: shortDay(d.day), p50_s: d.p50_ms && d.p50_ms / 1000, p95_s: d.p95_ms && d.p95_ms / 1000 }));
  const failed = q ? (q.counts.error ?? 0) + (q.counts.memory ?? 0) + (q.counts.timeout ?? 0) + (q.counts.refused ?? 0) : 0;

  return (
    <div className="space-y-8 px-8 py-6">
      <header className="flex flex-wrap items-end gap-4">
        <div className="mr-auto">
          <h1 className="text-[17px] font-semibold tracking-tight">Suivi</h1>
          <p className="max-w-3xl text-[12.5px] text-zinc-500">
            Toutes les bases, du {shortDay(data.from)} au {shortDay(data.to)}, d’après le journal d’audit et les avis des utilisateurs. Le temps de
            réponse comprend l’attente du modèle. Aucune donnée des résultats n’est lue ici.
          </p>
        </div>
        <div className="flex rounded-md border border-zinc-300 bg-white text-[12.5px]" role="group" aria-label="Période">
          {PERIODS.map((n) => (
            <button key={n} type="button" aria-pressed={days === n} onClick={() => setDays(n)}
              className={cn("px-3 py-1.5", days === n ? "bg-ink text-white" : "text-zinc-600 hover:bg-zinc-50")}>{n} jours</button>
          ))}
        </div>
      </header>

      <section className="grid grid-cols-2 gap-3 lg:grid-cols-3 xl:grid-cols-6">
        <Tile label="Questions" value={t.questions.toLocaleString("fr-FR")} sub={`${t.users} utilisateur${t.users > 1 ? "s" : ""}`} />
        <Tile label="Répondues" value={pct(t.answered, t.questions)} sub={`${t.clarifications} précisions demandées`} />
        <Tile label="Temps de réponse médian" value={ms(t.p50_ms)} sub={`95 % en moins de ${ms(t.p95_ms)}`} alert={(t.p95_ms ?? 0) > 120_000} />
        <Tile label="Erreurs" value={pct(t.errors, t.questions)} sub={`${t.errors} question${t.errors > 1 ? "s" : ""}`} alert={t.questions > 0 && t.errors / t.questions > 0.05} />
        <Tile label="Refusées" value={t.refused.toLocaleString("fr-FR")} sub="modification, données personnelles…" />
        <Tile label="Avis des utilisateurs" value={`👍 ${t.thumbs_up} · 👎 ${t.thumbs_down}`} sub="👎 : écran Évaluation de chaque base" alert={t.thumbs_down > 0} />
      </section>

      {q && (
        <section className="rounded-lg border border-line bg-white px-4 py-4 text-[13px]">
          <h2 className="mb-1 text-[13px] font-semibold">File du modèle, depuis le dernier démarrage ({q.calls} appels)</h2>
          <p className="mb-3 text-[12px] text-zinc-500">
            Si l’attente devient longue aux heures chargées, le modèle est saturé : une carte graphique de plus, ou vLLM, qui traite plusieurs
            questions à la fois.
          </p>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Tile label="Attente médiane" value={seconds(q.wait_p50_s)} sub={`95 % en moins de ${seconds(q.wait_p95_s)}`} alert={(q.wait_p95_s ?? 0) > 60} />
            <Tile label="Appel au modèle médian" value={seconds(q.run_p50_s)} sub={`95 % en moins de ${seconds(q.run_p95_s)}`} />
            <Tile label="Maintenant" value={`${q.running} en cours · ${q.waiting} en attente`} sub={q.slots ? `${q.slots} à la fois au plus` : "sans limite (vLLM)"} />
            <Tile label="Appels en échec" value={failed.toLocaleString("fr-FR")} sub={`mémoire : ${q.counts.memory ?? 0}, attente trop longue : ${q.counts.timeout ?? 0}`} alert={failed > 0} />
          </div>
        </section>
      )}

      {t.questions === 0 ? (
        <p className="rounded-lg border border-dashed border-zinc-300 bg-white px-4 py-6 text-center text-[13px] text-zinc-500">Aucune question sur la période.</p>
      ) : (
        <>
          <section className="grid gap-6 xl:grid-cols-2">
            <div className="rounded-lg border border-line bg-white px-4 py-4">
              <h2 className="mb-3 text-[13px] font-semibold">Questions par jour</h2>
              <ResponsiveContainer width="100%" height={220}>
                <BarChart data={chartDays} margin={{ left: -16, right: 8 }}>
                  <CartesianGrid stroke="#ebe7df" vertical={false} />
                  <XAxis dataKey="label" tick={AXIS} axisLine={false} tickLine={false} interval="preserveStartEnd" />
                  <YAxis allowDecimals={false} tick={AXIS} axisLine={false} tickLine={false} />
                  <Tooltip cursor={{ fill: "rgba(20,24,33,0.04)" }} formatter={(v: unknown) => [String(v), "questions"]} />
                  <Bar dataKey="questions" fill={BLUE} radius={[4, 4, 0, 0]} maxBarSize={22} isAnimationActive={false} />
                </BarChart>
              </ResponsiveContainer>
            </div>
            <div className="rounded-lg border border-line bg-white px-4 py-4">
              <h2 className="mb-3 text-[13px] font-semibold">Temps de réponse par jour (secondes, questions répondues)</h2>
              <ResponsiveContainer width="100%" height={220}>
                <LineChart data={chartDays} margin={{ left: -16, right: 8 }}>
                  <CartesianGrid stroke="#ebe7df" vertical={false} />
                  <XAxis dataKey="label" tick={AXIS} axisLine={false} tickLine={false} interval="preserveStartEnd" />
                  <YAxis tick={AXIS} axisLine={false} tickLine={false} />
                  <Tooltip formatter={(v: unknown, name) => [`${Number(v).toLocaleString("fr-FR", { maximumFractionDigits: 1 })} s`, name]} />
                  <Legend iconType="plainline" wrapperStyle={{ fontSize: 12 }} formatter={(name) => <span className="text-zinc-600">{name}</span>} />
                  {/* the slow line first: the median, drawn over it, stays visible where they meet */}
                  <Line dataKey="p95_s" name="les plus lentes (95 % en dessous)" stroke={ORANGE} strokeWidth={2} strokeDasharray="5 3" dot={{ r: 4 }} connectNulls isAnimationActive={false} />
                  <Line dataKey="p50_s" name="médiane" stroke={BLUE} strokeWidth={2} dot={{ r: 4, stroke: "#fff", strokeWidth: 2, fill: BLUE }} connectNulls isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </section>

          <section className="grid gap-6 xl:grid-cols-2">
            <div>
              <h2 className="mb-2 text-[13px] font-semibold">Par base</h2>
              <table className="w-full rounded-lg border border-line bg-white text-[12.5px]">
                <thead className="text-left text-zinc-500">
                  <tr><th className="px-3 py-2 font-medium">Base</th><th className="px-3 py-2 text-right font-medium">Questions</th><th className="px-3 py-2 text-right font-medium">Répondues</th><th className="px-3 py-2 text-right font-medium">Erreurs</th><th className="px-3 py-2 text-right font-medium">Médiane</th></tr>
                </thead>
                <tbody className="tabular-nums">
                  {data.connections.map((c) => (
                    <tr key={c.id} className="border-t border-line">
                      <td className="px-3 py-1.5">{c.name}</td><td className="px-3 py-1.5 text-right">{c.questions}</td>
                      <td className="px-3 py-1.5 text-right">{pct(c.answered, c.questions)}</td><td className="px-3 py-1.5 text-right">{c.errors}</td>
                      <td className="px-3 py-1.5 text-right">{ms(c.p50_ms)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div>
              <h2 className="mb-2 text-[13px] font-semibold">Réponses les plus lentes</h2>
              <ul className="divide-y divide-line rounded-lg border border-line bg-white text-[12.5px]">
                {data.slowest.map((s, i) => (
                  <li key={i} className="flex gap-3 px-3 py-1.5">
                    <span className="flex-1 truncate" title={s.question}>{s.question}</span>
                    <span className="text-zinc-500">{s.connection}, {shortDay(s.day)}</span>
                    <span className="w-14 text-right tabular-nums">{ms(s.duration_ms)}</span>
                  </li>
                ))}
              </ul>
            </div>
          </section>

          <details className="text-[12.5px]">
            <summary className="cursor-pointer text-zinc-600">Tableau jour par jour</summary>
            <table className="mt-2 w-full rounded-lg border border-line bg-white tabular-nums">
              <thead className="text-left text-zinc-500">
                <tr>{["Jour", "Questions", "Répondues", "Précisions", "Refusées", "Erreurs", "Médiane", "95 %", "👍", "👎"].map((h) => <th key={h} className="px-3 py-2 font-medium">{h}</th>)}</tr>
              </thead>
              <tbody>
                {data.days.filter((d) => d.questions || d.thumbs_up || d.thumbs_down).map((d) => (
                  <tr key={d.day} className="border-t border-line">
                    <td className="px-3 py-1.5">{shortDay(d.day)}</td><td className="px-3 py-1.5">{d.questions}</td><td className="px-3 py-1.5">{d.answered}</td>
                    <td className="px-3 py-1.5">{d.clarifications}</td><td className="px-3 py-1.5">{d.refused}</td><td className="px-3 py-1.5">{d.errors}</td>
                    <td className="px-3 py-1.5">{ms(d.p50_ms)}</td><td className="px-3 py-1.5">{ms(d.p95_ms)}</td><td className="px-3 py-1.5">{d.thumbs_up}</td><td className="px-3 py-1.5">{d.thumbs_down}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        </>
      )}
    </div>
  );
}
