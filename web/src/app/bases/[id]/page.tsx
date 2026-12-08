"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";

import { useSession } from "@/components/Session";
import { api, type ExposedTable } from "@/lib/api";
import { cn } from "@/lib/format";

type Draft = Record<string, { allowed: boolean; pii: Set<string> }>;

function draftOf(tables: ExposedTable[]): Draft {
  return Object.fromEntries(tables.map((t) => [t.name, { allowed: t.allowed, pii: new Set(t.columns.filter((c) => c.pii).map((c) => c.name)) }]));
}

export default function TablesPage() {
  const { id } = useParams<{ id: string }>();
  const { me, connections } = useSession();
  const [tables, setTables] = useState<ExposedTable[] | null>(null);
  const [draft, setDraft] = useState<Draft>({});
  const [open, setOpen] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string; problems?: string[] } | null>(null);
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
    return tables.map((t) => t.name).filter((n) => {
      const a = initial[n], b = draft[n];
      return !!b && (a.allowed !== b.allowed || a.pii.size !== b.pii.size || [...a.pii].some((c) => !b.pii.has(c)));
    });
  }, [tables, draft]);

  const toggleTable = (table: string) => setDraft((d) => ({ ...d, [table]: { ...d[table], allowed: !d[table].allowed } }));
  const toggleColumn = (table: string, column: string) => setDraft((d) => {
    const pii = new Set(d[table].pii);
    if (pii.has(column)) pii.delete(column); else pii.add(column);
    return { ...d, [table]: { ...d[table], pii } };
  });
  const markSuggested = () => setDraft((d) => {
    const next = { ...d };
    for (const t of tables ?? []) {
      const pii = new Set(next[t.name].pii);
      t.columns.filter((c) => c.suggested).forEach((c) => pii.add(c.name));
      next[t.name] = { ...next[t.name], pii };
    }
    return next;
  });

  const save = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const body = Object.fromEntries(changed.map((n) => [n, { allowed: draft[n].allowed, pii: [...draft[n].pii] }]));
      const result = await api.saveTables(id, body);
      if (result.saved) {
        setMessage({ ok: true, text: `${changed.length} table${changed.length > 1 ? "s" : ""} mise${changed.length > 1 ? "s" : ""} à jour. Les prochaines questions en tiennent compte.` });
        load();
      } else {
        setMessage({ ok: false, text: "Rien n’a été enregistré :", problems: result.problems });
      }
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  if (me.role !== "admin") return <p className="px-8 py-6 text-[13px] text-zinc-500">Réservé aux administrateurs.</p>;
  const shown = (tables ?? []).filter((t) => !filter || t.name.includes(filter.toLowerCase()) || t.columns.some((c) => c.name.includes(filter.toLowerCase())));
  const suggestions = (tables ?? []).reduce((n, t) => n + t.columns.filter((c) => c.suggested && !draft[t.name]?.pii.has(c.name)).length, 0);
  const exposed = Object.values(draft).filter((d) => d.allowed).length;

  return (
    <div className="space-y-5 px-8 py-6">
      <header>
        <Link href="/bases" className="text-[12px] text-zinc-500 hover:text-zinc-800">← Bases de données</Link>
        <h1 className="mt-1 text-[17px] font-semibold tracking-tight">Tables de « {name} »</h1>
        <p className="max-w-3xl text-[12.5px] text-zinc-500">
          Décochez une table pour la retirer des questions. Cochez « donnée personnelle » sur une colonne pour que toute requête
          qui la lit soit refusée. Les colonnes sur lesquelles le compte n’a pas de droit SELECT n’apparaissent pas : elles sont
          déjà inaccessibles.
        </p>
      </header>
      {message && (
        <div className={cn("rounded-md px-3 py-2 text-[13px]", message.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800")}>
          {message.text}
          {message.problems && <ul className="mt-1 list-disc pl-5">{message.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
        </div>
      )}
      {!tables ? <p className="text-[13px] text-zinc-500">Lecture du schéma…</p> : (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Filtrer tables ou colonnes"
              className="w-64 rounded-md border border-zinc-300 bg-white px-2.5 py-1.5 text-[13px]" />
            <span className="text-[12.5px] text-zinc-500">{exposed} table{exposed > 1 ? "s" : ""} exposée{exposed > 1 ? "s" : ""} sur {tables.length}</span>
            {suggestions > 0 && (
              <button type="button" onClick={markSuggested} className="rounded-md border border-amber-300 bg-amber-50 px-2.5 py-1 text-[12.5px] text-amber-900 hover:border-amber-500">
                {suggestions > 1 ? `Marquer les ${suggestions} colonnes suspectes` : "Marquer la colonne suspecte"}
              </button>
            )}
            <button type="button" disabled={busy || changed.length === 0} onClick={() => void save()}
              className="ml-auto rounded-md bg-ink px-4 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft disabled:bg-zinc-300">
              {busy ? "Vérification…" : changed.length ? `Enregistrer (${changed.length})` : "Aucune modification"}
            </button>
          </div>
          <div className="overflow-hidden rounded-lg border border-line bg-white">
            {shown.map((t) => {
              const d = draft[t.name];
              const pii = d?.pii.size ?? 0;
              const suspect = t.columns.filter((c) => c.suggested && !d?.pii.has(c.name)).length;
              return (
                <div key={t.name} className="border-t border-line first:border-0">
                  <div className={cn("flex items-center gap-3 px-4 py-2", !d?.allowed && "bg-zinc-50 text-zinc-400")}>
                    <input type="checkbox" checked={!!d?.allowed} onChange={() => toggleTable(t.name)} title="Exposer cette table aux questions" />
                    <button type="button" onClick={() => setOpen(open === t.name ? null : t.name)} className="flex min-w-0 flex-1 items-baseline gap-2 text-left">
                      <span className="font-mono text-[13px] font-semibold">{t.name}</span>
                      <span className="text-[11.5px] text-zinc-500">{t.row_count.toLocaleString("fr-FR")} lignes · {t.columns.length} colonnes</span>
                      {t.description && <span className="truncate text-[12px] text-zinc-500">— {t.description}</span>}
                    </button>
                    {pii > 0 && <span className="rounded bg-red-50 px-1.5 py-0.5 text-[11px] font-medium text-red-700">{pii} perso.</span>}
                    {suspect > 0 && <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[11px] font-medium text-amber-800">{suspect} à vérifier</span>}
                    <span className="text-[11px] text-zinc-400">{open === t.name ? "▲" : "▼"}</span>
                  </div>
                  {open === t.name && (
                    <table className="w-full border-t border-line text-[12.5px]">
                      <tbody>
                        {t.columns.map((c) => (
                          <tr key={c.name} className={cn("border-t border-line first:border-0", d?.pii.has(c.name) && "bg-red-50/40")}>
                            <td className="w-1/3 px-4 py-1.5 pl-11 font-mono">{c.name}{c.primary_key && <span className="ml-1 text-amber-600">🔑</span>}</td>
                            <td className="px-3 py-1.5 text-zinc-500">{c.type}</td>
                            <td className="px-3 py-1.5">{c.suggested && !d?.pii.has(c.name) && <span className="text-[11.5px] text-amber-800">nom de colonne suspect</span>}</td>
                            <td className="px-4 py-1.5 text-right">
                              <label className="inline-flex items-center gap-1.5">
                                <input type="checkbox" checked={!!d?.pii.has(c.name)} onChange={() => toggleColumn(t.name, c.name)} />
                                donnée personnelle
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
