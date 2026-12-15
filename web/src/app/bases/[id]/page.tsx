"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";

import { useSession } from "@/components/Session";
import { api, type ExposedTable, type TableChange } from "@/lib/api";
import { cn } from "@/lib/format";
import { locale, t, tn } from "@/lib/i18n";

type TableDraft = { allowed: boolean; pii: Set<string>; description: string; synonyms: string; notes: string;
  columns: Record<string, string> };
type Draft = Record<string, TableDraft>;

const lines = (text: string) => text.split("\n").map((s) => s.trim()).filter(Boolean);
const words = (text: string) => text.split(",").map((s) => s.trim()).filter(Boolean);

function draftOf(tables: ExposedTable[]): Draft {
  return Object.fromEntries(tables.map((tbl) => [tbl.name, {
    allowed: tbl.allowed,
    pii: new Set(tbl.columns.filter((c) => c.pii).map((c) => c.name)),
    description: tbl.description,
    synonyms: tbl.synonyms.join(", "),
    notes: (tbl.notes ?? []).join("\n"),
    columns: Object.fromEntries(tbl.columns.map((c) => [c.name, c.description])),
  }]));
}

/** What changed in one table, as the API expects it (null = nothing). */
function changeOf(a: TableDraft, b: TableDraft): TableChange | null {
  const piiChanged = a.pii.size !== b.pii.size || [...a.pii].some((c) => !b.pii.has(c));
  const described = Object.fromEntries(Object.entries(b.columns).filter(([c, v]) => v.trim() !== (a.columns[c] ?? "").trim()));
  const change: TableChange = { allowed: b.allowed, pii: [...b.pii] };
  if (b.description.trim() !== a.description.trim()) change.description = b.description;
  if (words(b.synonyms).join(",") !== words(a.synonyms).join(",")) change.synonyms = words(b.synonyms);
  if (lines(b.notes).join("\n") !== lines(a.notes).join("\n")) change.notes = lines(b.notes);
  if (Object.keys(described).length) change.column_descriptions = described;
  const touched = a.allowed !== b.allowed || piiChanged || change.description !== undefined || change.synonyms !== undefined || change.notes !== undefined
    || change.column_descriptions !== undefined;
  return touched ? change : null;
}

export default function TablesPage() {
  const { id } = useParams<{ id: string }>();
  const { me, connections } = useSession();
  const [tables, setTables] = useState<ExposedTable[] | null>(null);
  const [draft, setDraft] = useState<Draft>({});
  const [open, setOpen] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string; problems?: string[]; warnings?: string[] } | null>(null);
  const name = connections.find((c) => c.id === id)?.name ?? id;

  const load = useCallback(() => {
    api.tables(id).then(
      (r) => { setTables(r.tables); setDraft(draftOf(r.tables)); },
      (e: unknown) => setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) }),
    );
  }, [id]);
  useEffect(load, [load]);

  const changed = useMemo(() => {
    if (!tables) return [];
    const initial = draftOf(tables);
    return tables.map((tbl) => tbl.name).filter((n) => !!draft[n] && changeOf(initial[n], draft[n]) !== null);
  }, [tables, draft]);

  const edit = (table: string, patch: Partial<TableDraft>) => setDraft((d) => ({ ...d, [table]: { ...d[table], ...patch } }));
  const editColumn = (table: string, column: string, text: string) =>
    setDraft((d) => ({ ...d, [table]: { ...d[table], columns: { ...d[table].columns, [column]: text } } }));
  const toggleTable = (table: string) => setDraft((d) => ({ ...d, [table]: { ...d[table], allowed: !d[table].allowed } }));
  const toggleColumn = (table: string, column: string) => setDraft((d) => {
    const pii = new Set(d[table].pii);
    if (pii.has(column)) pii.delete(column); else pii.add(column);
    return { ...d, [table]: { ...d[table], pii } };
  });
  const markSuggested = () => setDraft((d) => {
    const next = { ...d };
    for (const tbl of tables ?? []) {
      const pii = new Set(next[tbl.name].pii);
      tbl.columns.filter((c) => c.suggested).forEach((c) => pii.add(c.name));
      next[tbl.name] = { ...next[tbl.name], pii };
    }
    return next;
  });

  // The model proposes from the schema alone; only empty fields are filled, nothing is saved until « Enregistrer ».
  const [proposing, setProposing] = useState<string | null>(null);
  const propose = async (table: string): Promise<boolean> => {
    setProposing(table);
    try {
      const p = await api.proposeTable(id, table);
      setDraft((d) => {
        const cur = d[table];
        const columns = { ...cur.columns };
        for (const [name, text] of Object.entries(p.column_descriptions)) if (!columns[name]?.trim()) columns[name] = text;
        return { ...d, [table]: { ...cur, description: cur.description.trim() ? cur.description : p.description,
          synonyms: cur.synonyms.trim() ? cur.synonyms : p.synonyms.join(", "), columns } };
      });
      return true;
    } catch (e) {
      setMessage({ ok: false, text: `${table} : ${e instanceof Error ? e.message : String(e)}` });
      return false;
    } finally {
      setProposing(null);
    }
  };
  const undescribed = (tables ?? []).filter((tbl) => draft[tbl.name]?.allowed && !draft[tbl.name]?.description.trim() && !tbl.comment);
  const proposeAll = async () => {
    setMessage(null);
    let done = 0;
    for (const tbl of undescribed) if (await propose(tbl.name)) done += 1;
    setMessage({ ok: true, text: tn(done, "{n} table décrite par le modèle, à partir du schéma seul : relire (« Décrire et annoter »), corriger, puis Enregistrer.", "{n} tables décrites par le modèle, à partir du schéma seul : relire (« Décrire et annoter »), corriger, puis Enregistrer.") });
  };

  const save = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const initial = draftOf(tables ?? []);
      const body = Object.fromEntries(changed.map((n) => [n, changeOf(initial[n], draft[n]) as TableChange]));
      const result = await api.saveTables(id, body);
      if (result.saved) {
        setMessage({ ok: true, text: tn(changed.length, "{n} table mise à jour. Les prochaines questions en tiennent compte.", "{n} tables mises à jour. Les prochaines questions en tiennent compte."), warnings: result.warnings });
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
  const shown = (tables ?? []).filter((tbl) => !filter || tbl.name.includes(filter.toLowerCase()) || tbl.columns.some((c) => c.name.includes(filter.toLowerCase())));
  const suggestions = (tables ?? []).reduce((n, tbl) => n + tbl.columns.filter((c) => c.suggested && !draft[tbl.name]?.pii.has(c.name)).length, 0);
  const exposed = Object.values(draft).filter((d) => d.allowed).length;

  return (
    <div className="space-y-5 px-8 py-6">
      <header>
        <Link href="/bases" className="text-[12px] text-zinc-500 hover:text-zinc-800">{t("← Bases de données")}</Link>
        <div className="mt-1 flex items-baseline gap-3">
          <h1 className="text-[17px] font-semibold tracking-tight">{t("Tables de « {name} »", { name })}</h1>
          <Link href={`/bases/${id}/regles`} className="text-[12px] text-zinc-500 underline hover:text-zinc-800">{t("Règles et vocabulaire")}</Link>
          <Link href={`/bases/${id}/couche`} className="text-[12px] text-zinc-500 underline hover:text-zinc-800">{t("Couche sémantique complète (YAML, versions)")}</Link>
        </div>
        <p className="max-w-3xl text-[12.5px] text-zinc-500">
          {t("Décochez une table pour la retirer des questions. Cochez « donnée personnelle » sur une colonne pour que toute requête qui la lit soit refusée. « Décrire et annoter » ouvre la description, les synonymes (les mots des utilisateurs), les notes pour l’IA et le sens de chaque colonne : c’est ce qui aide le plus le modèle à écrire le bon SQL. Règles métier, vocabulaire, indicateurs, vues et jointures : écran « Règles et vocabulaire ». Les colonnes sur lesquelles le compte n’a pas de droit SELECT n’apparaissent pas : elles sont déjà inaccessibles.")}
        </p>
      </header>
      {message && (
        <div className={cn("rounded-md px-3 py-2 text-[13px]", message.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800")}>
          {message.text}
          {message.problems && <ul className="mt-1 list-disc pl-5">{message.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
          {message.warnings && message.warnings.length > 0 && (
            <div className="mt-2 rounded bg-amber-50 px-2 py-1 text-amber-900">
              {t("Attention : le compte de lecture peut encore lire ces données personnelles ; seuls les contrôles de Tally les cachent. Retirez-lui le droit dans la base :")}
              <ul className="mt-1 list-disc pl-5 font-mono text-[12px]">{message.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
            </div>
          )}
        </div>
      )}
      {!tables ? <p className="text-[13px] text-zinc-500">{t("Lecture du schéma…")}</p> : (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder={t("Filtrer tables ou colonnes")}
              className="w-64 rounded-md border border-zinc-300 bg-white px-2.5 py-1.5 text-[13px]" />
            <span className="text-[12.5px] text-zinc-500">{tn(exposed, "{n} table exposée sur {total}", "{n} tables exposées sur {total}", { total: tables.length })}</span>
            {suggestions > 0 && (
              <button type="button" onClick={markSuggested} className="rounded-md border border-amber-300 bg-amber-50 px-2.5 py-1 text-[12.5px] text-amber-900 hover:border-amber-500">
                {suggestions > 1 ? t("Marquer les {n} colonnes suspectes", { n: suggestions }) : t("Marquer la colonne suspecte")}
              </button>
            )}
            {undescribed.length > 0 && (
              <button type="button" disabled={proposing !== null} onClick={() => void proposeAll()}
                title={t("Le modèle lit les noms, types, clés et commentaires (aucune donnée) ; rien n’est enregistré avant relecture")}
                className="rounded-md border border-violet-300 bg-violet-50 px-2.5 py-1 text-[12.5px] text-violet-900 hover:border-violet-500 disabled:opacity-60">
                {proposing ? t("Proposition en cours : {table}…", { table: proposing }) : t("Proposer les descriptions manquantes ({n})", { n: undescribed.length })}
              </button>
            )}
            <button type="button" disabled={busy || changed.length === 0} onClick={() => void save()}
              className="ml-auto rounded-md bg-ink px-4 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft disabled:bg-zinc-300">
              {busy ? t("Vérification…") : changed.length ? t("Enregistrer ({n})", { n: changed.length }) : t("Aucune modification")}
            </button>
          </div>
          <div className="overflow-hidden rounded-lg border border-line bg-white">
            {shown.map((tbl) => {
              const d = draft[tbl.name];
              const pii = d?.pii.size ?? 0;
              const suspect = tbl.columns.filter((c) => c.suggested && !d?.pii.has(c.name)).length;
              return (
                <div key={tbl.name} className="border-t border-line first:border-0">
                  <div className={cn("flex items-center gap-3 px-4 py-2", !d?.allowed && "bg-zinc-50 text-zinc-400")}>
                    <input type="checkbox" checked={!!d?.allowed} onChange={() => toggleTable(tbl.name)} title={t("Exposer cette table aux questions")} />
                    <button type="button" onClick={() => setOpen(open === tbl.name ? null : tbl.name)} className="flex min-w-0 flex-1 items-baseline gap-2 text-left">
                      <span className="font-mono text-[13px] font-semibold">{tbl.name}</span>
                      <span className="text-[11.5px] text-zinc-500">{t("{rows} lignes · {columns} colonnes", { rows: tbl.row_count.toLocaleString(locale()), columns: tbl.columns.length })}</span>
                      {(d?.description || tbl.comment) && <span className="truncate text-[12px] text-zinc-500">— {d?.description || tbl.comment}</span>}
                    </button>
                    {pii > 0 && <span className="rounded bg-red-50 px-1.5 py-0.5 text-[11px] font-medium text-red-700">{pii} perso.</span>}
                    {suspect > 0 && <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[11px] font-medium text-amber-800">{t("{n} à vérifier", { n: suspect })}</span>}
                    {d && d.notes.trim() && <span className="rounded bg-sky-50 px-1.5 py-0.5 text-[11px] font-medium text-sky-800">{d.notes.split("\n").filter((l) => l.trim()).length} note(s)</span>}
                    <button type="button" onClick={() => setOpen(open === tbl.name ? null : tbl.name)}
                      className="rounded-md border border-zinc-300 bg-white px-2.5 py-1 text-[12px] text-zinc-700 hover:border-zinc-500">
                      {t(open === tbl.name ? "Fermer" : "Décrire et annoter")}
                    </button>
                  </div>
                  {open === tbl.name && d && (
                    <div className="grid gap-2 border-t border-line bg-zinc-50/60 px-4 py-3 pl-11 text-[12.5px] md:grid-cols-2">
                      <label className="grid gap-1">
                        <span className="text-zinc-500">{t("Description")}</span>
                        <textarea rows={2} value={d.description} placeholder={tbl.comment || t("Ce que contient la table, une ligne = …")}
                          onChange={(e) => edit(tbl.name, { description: e.target.value })}
                          className="rounded-md border border-zinc-300 bg-white px-2 py-1" />
                      </label>
                      <label className="grid gap-1">
                        <span className="text-zinc-500">{t("Synonymes (séparés par des virgules)")}</span>
                        <input value={d.synonyms} placeholder={t("clients, acheteurs, comptes")}
                          onChange={(e) => edit(tbl.name, { synonyms: e.target.value })}
                          className="rounded-md border border-zinc-300 bg-white px-2 py-1" />
                      </label>
                      <div className="flex items-center gap-2 md:col-span-2">
                        <button type="button" disabled={proposing !== null} onClick={() => void propose(tbl.name)}
                          className="rounded-md border border-violet-300 bg-white px-2.5 py-1 text-[12px] text-violet-900 hover:border-violet-500 disabled:opacity-60">
                          {t(proposing === tbl.name ? "Le modèle écrit…" : "Proposer avec le modèle")}
                        </button>
                        <span className="text-[11.5px] text-zinc-500">{t("remplit les champs vides à partir du schéma (aucune donnée lue) ; à relire avant d’enregistrer")}</span>
                      </div>
                      <label className="grid gap-1 md:col-span-2">
                        <span className="text-zinc-500">{t("Notes pour l’IA (une par ligne : règles, pièges, valeurs à connaître)")}</span>
                        <textarea rows={Math.max(2, d.notes.split("\n").length)} value={d.notes}
                          placeholder={t("Toujours exclure les comptes de test (is_test_account = 1).\nstatus 'C' = annulé : ne pas le compter dans le chiffre d’affaires.")}
                          onChange={(e) => edit(tbl.name, { notes: e.target.value })}
                          className="rounded-md border border-zinc-300 bg-white px-2 py-1" />
                      </label>
                    </div>
                  )}
                  {open === tbl.name && (
                    <table className="w-full border-t border-line text-[12.5px]">
                      <thead className="text-[11px] text-zinc-500">
                        <tr>
                          <th className="px-4 py-1 pl-11 text-left font-medium">{t("Colonne")}</th>
                          <th className="px-3 py-1 text-left font-medium">{t("Type")}</th>
                          <th className="px-3 py-1 text-left font-medium">{t("Description et note pour l’IA (sens, unité, codes : ex. « montant TTC en euros », « P = payé »)")}</th>
                          <th />
                        </tr>
                      </thead>
                      <tbody>
                        {tbl.columns.map((c) => (
                          <tr key={c.name} className={cn("border-t border-line first:border-0", d?.pii.has(c.name) && "bg-red-50/40")}>
                            <td className="w-56 px-4 py-1.5 pl-11 font-mono">{c.name}{c.primary_key && <span className="ml-1 text-amber-600">🔑</span>}</td>
                            <td className="px-3 py-1.5 text-zinc-500">{c.type}</td>
                            <td className="w-1/2 px-3 py-1.5">
                              <input value={d?.columns[c.name] ?? ""} placeholder={c.comment || "—"}
                                onChange={(e) => editColumn(tbl.name, c.name, e.target.value)}
                                className="w-full rounded border border-zinc-200 bg-white px-1.5 py-0.5 placeholder:text-zinc-300 hover:border-zinc-300 focus:border-zinc-400" />
                              {c.suggested && !d?.pii.has(c.name) && <span className="text-[11.5px] text-amber-800">{t("nom de colonne suspect")}</span>}
                            </td>
                            <td className="px-4 py-1.5 text-right">
                              <label className="inline-flex items-center gap-1.5">
                                <input type="checkbox" checked={!!d?.pii.has(c.name)} onChange={() => toggleColumn(tbl.name, c.name)} />
                                {t("donnée personnelle")}
                              </label>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}
