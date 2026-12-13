"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { useSession } from "@/components/Session";
import { api, type Vocabulary } from "@/lib/api";
import { cn } from "@/lib/format";
import { t } from "@/lib/i18n";

// Lists are edited as text (comma- or line-separated) so typing a separator does not jump.
type Metric = { name: string; description: string; synonyms: string; view: string; sql: string };
type View = { name: string; description: string; synonyms: string; notes: string; columns: string; sql: string };
type Draft = {
  description: string;
  rules: string[];
  synonyms: { term: string; words: string }[];
  metrics: Metric[];
  views: View[];
  joins: [string, string][];
};

const words = (text: string) => text.split(",").map((s) => s.trim()).filter(Boolean);
const lines = (text: string) => text.split("\n").map((s) => s.trim()).filter(Boolean);

function toDraft(v: Vocabulary): Draft {
  return {
    description: v.description,
    rules: v.rules,
    synonyms: v.synonyms.map((s) => ({ term: s.term, words: s.words.join(", ") })),
    metrics: v.metrics.map((m) => ({ ...m, synonyms: m.synonyms.join(", ") })),
    views: v.semantic_views.map((w) => ({
      ...w, synonyms: w.synonyms.join(", "), notes: w.notes.join("\n"),
      columns: Object.entries(w.columns).map(([k, d]) => `${k} : ${d}`).join("\n"),
    })),
    joins: v.joins,
  };
}

function fromDraft(d: Draft): Vocabulary {
  return {
    description: d.description,
    rules: d.rules.map((r) => r.trim()).filter(Boolean),
    synonyms: d.synonyms.map((s) => ({ term: s.term.trim(), words: words(s.words) })).filter((s) => s.term && s.words.length),
    metrics: d.metrics.map((m) => ({ ...m, name: m.name.trim(), synonyms: words(m.synonyms) })),
    semantic_views: d.views.map((w) => ({
      name: w.name.trim(), description: w.description, sql: w.sql, synonyms: words(w.synonyms), notes: lines(w.notes),
      columns: Object.fromEntries(lines(w.columns).map((l) => {
        const at = l.indexOf(":");
        return at < 0 ? [l, ""] : [l.slice(0, at).trim(), l.slice(at + 1).trim()];
      })),
    })),
    joins: d.joins.filter(([a, b]) => a.trim() && b.trim()),
  };
}

const INPUT = "w-full rounded-md border border-zinc-300 bg-white px-2 py-1 text-[13px]";
const MONO = cn(INPUT, "font-mono text-[12.5px]");
const ADD = "rounded-md border border-dashed border-zinc-400 px-3 py-1 text-[12.5px] text-zinc-700 hover:border-zinc-600";
const REMOVE = "shrink-0 rounded px-2 py-1 text-[12px] text-red-700 hover:bg-red-50";

function Section({ title, help, children }: { title: string; help: string; children: React.ReactNode }) {
  return (
    <section className="rounded-lg border border-line bg-white">
      <div className="border-b border-line px-4 py-2">
        <h2 className="text-[13px] font-semibold">{t(title)}</h2>
        <p className="text-[11.5px] text-zinc-500">{t(help)}</p>
      </div>
      <div className="space-y-2 px-4 py-3">{children}</div>
    </section>
  );
}

function Field({ label, children, wide }: { label: string; children: React.ReactNode; wide?: boolean }) {
  return (
    <label className={cn("grid gap-1 text-[12px]", wide && "md:col-span-2")}>
      <span className="text-zinc-500">{t(label)}</span>
      {children}
    </label>
  );
}

export default function RulesPage() {
  const { id } = useParams<{ id: string }>();
  const { me, connections } = useSession();
  const name = connections.find((c) => c.id === id)?.name ?? id;
  const [saved, setSaved] = useState<Draft | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string; problems?: string[] } | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api.vocabulary(id).then(
      (v) => { const d = toDraft(v); setSaved(d); setDraft(d); },
      (e: unknown) => setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) }),
    );
  }, [id]);
  useEffect(load, [load]);

  const dirty = !!draft && JSON.stringify(draft) !== JSON.stringify(saved);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const save = async () => {
    if (!draft) return;
    setBusy(true);
    setMessage(null);
    try {
      const result = await api.saveVocabulary(id, fromDraft(draft));
      if (result.saved) {
        setMessage({ ok: true, text: t("Enregistré (nouvelle version de la couche). Les prochaines questions en tiennent compte.") });
        load();
      } else {
        setMessage({ ok: false, text: t("Rien n’a été enregistré :"), problems: result.problems });
      }
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  if (me.role !== "admin") return <p className="px-8 py-6 text-[13px] text-zinc-500">{t("Réservé aux administrateurs.")}</p>;
  const set = (change: Partial<Draft>) => setDraft((d) => (d ? { ...d, ...change } : d));
  const at = <T,>(list: T[], index: number, value: T) => list.map((x, i) => (i === index ? value : x));
  const without = <T,>(list: T[], index: number) => list.filter((_, i) => i !== index);

  return (
    <div className="max-w-5xl space-y-4 px-8 py-6">
      <header>
        <Link href="/bases" className="text-[12px] text-zinc-500 hover:text-zinc-800">{t("← Bases de données")}</Link>
        <div className="mt-1 flex items-baseline gap-3">
          <h1 className="text-[17px] font-semibold tracking-tight">{t("Règles et vocabulaire de « {name} »", { name })}</h1>
          <Link href={`/bases/${id}`} className="text-[12px] text-zinc-500 underline hover:text-zinc-800">{t("Tables (descriptions, notes, colonnes)")}</Link>
          <Link href={`/bases/${id}/couche`} className="text-[12px] text-zinc-500 underline hover:text-zinc-800">{t("YAML et versions")}</Link>
          <Link href={`/bases/${id}/evaluation`} className="text-[12px] text-zinc-500 underline hover:text-zinc-800">{t("Évaluation")}</Link>
        </div>
        <p className="max-w-3xl text-[12.5px] text-zinc-500">
          {t("Ce que le modèle lit avant d’écrire le SQL, au-delà des tables. Une règle s’applique à toutes les questions ; elle pèse plus qu’une note de table. Chaque enregistrement est contrôlé contre la base puis gardé comme version (restaurable). Après un changement, relancer l’évaluation pour vérifier qu’il améliore les réponses.")}
        </p>
      </header>

      {message && (
        <div className={cn("rounded-md px-3 py-2 text-[13px]", message.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800")}>
          {message.text}
          {message.problems && <ul className="mt-1 list-disc pl-5 font-mono text-[12px]">{message.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
        </div>
      )}

      {!draft ? <p className="text-[13px] text-zinc-500">{t("Chargement…")}</p> : (
        <>
          <div className="sticky top-0 z-10 flex items-center gap-2 bg-zinc-50/90 py-2 backdrop-blur">
            <span className="text-[12px] text-zinc-500">{t(dirty ? "Modifié, non enregistré" : "À jour")}</span>
            {dirty && <button type="button" disabled={busy} onClick={() => setDraft(saved)} className="ml-auto rounded-md border border-zinc-300 bg-white px-3 py-1.5 text-[13px] hover:border-zinc-500">{t("Annuler les modifications")}</button>}
            <button type="button" disabled={busy || !dirty} onClick={() => void save()}
              className={cn("rounded-md bg-ink px-4 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft disabled:bg-zinc-300", !dirty && "ml-auto")}>
              {t(busy ? "Contrôle contre la base…" : "Enregistrer")}
            </button>
          </div>

          <Section title="Description de la base" help="Une ou deux phrases : de quoi parle cette base, pour qui.">
            <textarea rows={2} value={draft.description} onChange={(e) => set({ description: e.target.value })} className={INPUT}
              placeholder={t("Ventes et clients de la boutique en ligne, depuis 2020.")} />
          </Section>

          <Section title="Règles métier" help="Ce qui vaut pour toutes les questions : définitions, filtres à toujours appliquer, statuts à exclure.">
            {draft.rules.map((rule, i) => (
              <div key={i} className="flex gap-2">
                <textarea rows={Math.max(1, Math.ceil(rule.length / 110))} value={rule} onChange={(e) => set({ rules: at(draft.rules, i, e.target.value) })} className={INPUT} />
                <button type="button" className={REMOVE} onClick={() => set({ rules: without(draft.rules, i) })}>{t("Supprimer")}</button>
              </div>
            ))}
            <button type="button" className={ADD} onClick={() => set({ rules: [...draft.rules, ""] })}>{t("+ Ajouter une règle")}</button>
          </Section>

          <Section title="Vocabulaire" help="Les mots des utilisateurs et le nom qu’ils désignent dans la base (table, colonne, indicateur).">
            {draft.synonyms.map((s, i) => (
              <div key={i} className="grid grid-cols-[200px_1fr_auto] gap-2">
                <input value={s.term} placeholder="revenue" onChange={(e) => set({ synonyms: at(draft.synonyms, i, { ...s, term: e.target.value }) })} className={MONO} />
                <input value={s.words} placeholder={t("chiffre d’affaires, CA, ventes")} onChange={(e) => set({ synonyms: at(draft.synonyms, i, { ...s, words: e.target.value }) })} className={INPUT} />
                <button type="button" className={REMOVE} onClick={() => set({ synonyms: without(draft.synonyms, i) })}>{t("Supprimer")}</button>
              </div>
            ))}
            <button type="button" className={ADD} onClick={() => set({ synonyms: [...draft.synonyms, { term: "", words: "" }] })}>{t("+ Ajouter un terme")}</button>
          </Section>

          <Section title="Indicateurs" help="Calculs nommés que le modèle doit réutiliser tels quels (ex. chiffre d’affaires = SUM(amount) sur les commandes payées).">
            {draft.metrics.map((m, i) => {
              const put = (c: Partial<Metric>) => set({ metrics: at(draft.metrics, i, { ...m, ...c }) });
              return (
                <div key={i} className="grid gap-2 rounded-md border border-line p-3 md:grid-cols-2">
                  <Field label="Nom (lettres, chiffres, _)"><input value={m.name} onChange={(e) => put({ name: e.target.value })} className={MONO} /></Field>
                  <Field label="Calculé sur la vue (facultatif)">
                    <select value={m.view} onChange={(e) => put({ view: e.target.value })} className={INPUT}>
                      <option value="">—</option>
                      {draft.views.map((w) => w.name && <option key={w.name} value={w.name}>{w.name}</option>)}
                    </select>
                  </Field>
                  <Field label="Description" wide><input value={m.description} onChange={(e) => put({ description: e.target.value })} className={INPUT} /></Field>
                  <Field label="Synonymes (virgules)"><input value={m.synonyms} onChange={(e) => put({ synonyms: e.target.value })} className={INPUT} /></Field>
                  <Field label="Expression SQL"><input value={m.sql} placeholder="SUM(amount)" onChange={(e) => put({ sql: e.target.value })} className={MONO} /></Field>
                  <div className="md:col-span-2"><button type="button" className={REMOVE} onClick={() => set({ metrics: without(draft.metrics, i) })}>{t("Supprimer l’indicateur")}</button></div>
                </div>
              );
            })}
            <button type="button" className={ADD} onClick={() => set({ metrics: [...draft.metrics, { name: "", description: "", synonyms: "", view: "", sql: "" }] })}>{t("+ Ajouter un indicateur")}</button>
          </Section>

          <Section title="Vues sémantiques" help="Requêtes de référence que le modèle interroge comme des tables : elles appliquent une fois pour toutes les filtres métier.">
            {draft.views.map((w, i) => {
              const put = (c: Partial<View>) => set({ views: at(draft.views, i, { ...w, ...c }) });
              return (
                <div key={i} className="grid gap-2 rounded-md border border-line p-3 md:grid-cols-2">
                  <Field label="Nom (lettres, chiffres, _)"><input value={w.name} onChange={(e) => put({ name: e.target.value })} className={MONO} /></Field>
                  <Field label="Synonymes (virgules)"><input value={w.synonyms} onChange={(e) => put({ synonyms: e.target.value })} className={INPUT} /></Field>
                  <Field label="Description" wide><input value={w.description} onChange={(e) => put({ description: e.target.value })} className={INPUT} /></Field>
                  <Field label="Notes pour l’IA (une par ligne)" wide>
                    <textarea rows={Math.max(2, w.notes.split("\n").length)} value={w.notes} onChange={(e) => put({ notes: e.target.value })} className={INPUT}
                      placeholder={t("Une ligne = une commande payée ; pour compter des clients, partir de customers.")} />
                  </Field>
                  <Field label="Colonnes (une par ligne : nom : description)">
                    <textarea rows={Math.max(3, w.columns.split("\n").length)} value={w.columns} onChange={(e) => put({ columns: e.target.value })} className={MONO} />
                  </Field>
                  <Field label="SQL de la vue">
                    <textarea rows={Math.max(3, w.sql.split("\n").length)} value={w.sql} onChange={(e) => put({ sql: e.target.value })} className={MONO} spellCheck={false} />
                  </Field>
                  <div className="md:col-span-2"><button type="button" className={REMOVE} onClick={() => set({ views: without(draft.views, i) })}>{t("Supprimer la vue")}</button></div>
                </div>
              );
            })}
            <button type="button" className={ADD} onClick={() => set({ views: [...draft.views, { name: "", description: "", synonyms: "", notes: "", columns: "", sql: "" }] })}>{t("+ Ajouter une vue")}</button>
          </Section>

          <Section title="Jointures" help="Comment relier deux tables quand la base ne déclare pas de clé étrangère : table.colonne = table.colonne.">
            {draft.joins.map(([a, b], i) => (
              <div key={i} className="grid grid-cols-[1fr_auto_1fr_auto] items-center gap-2">
                <input value={a} placeholder="orders.customer_id" onChange={(e) => set({ joins: at(draft.joins, i, [e.target.value, b]) })} className={MONO} />
                <span className="text-zinc-500">=</span>
                <input value={b} placeholder="customers.id" onChange={(e) => set({ joins: at(draft.joins, i, [a, e.target.value]) })} className={MONO} />
                <button type="button" className={REMOVE} onClick={() => set({ joins: without(draft.joins, i) })}>{t("Supprimer")}</button>
              </div>
            ))}
            <button type="button" className={ADD} onClick={() => set({ joins: [...draft.joins, ["", ""]] })}>{t("+ Ajouter une jointure")}</button>
          </Section>
        </>
      )}
    </div>
  );
}
