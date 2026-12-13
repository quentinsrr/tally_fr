"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { useSession } from "@/components/Session";
import { api, type ConnectionForm, type ConnectionSummary, type ConnectionTest, type DataAccess } from "@/lib/api";
import { cn } from "@/lib/format";
import { t, tn } from "@/lib/i18n";

const PORTS = { oracle: 1521, postgres: 5432 } as const;
const NEW: ConnectionForm = { id: "", name: "", dialect: "oracle", host: "", port: null, database: "", username: "", password: "", data_schema: "", extra_schemas: "",
  data_access: ["allow_explain", "allow_execute", "show_rows", "send_rows_to_model"] };
const ACCESS: [DataAccess, string, string][] = [
  ["allow_explain", "Vérifier le SQL sur la base", "Plan d’exécution (EXPLAIN) : détecte les colonnes inconnues et les requêtes trop coûteuses, sans lire de ligne."],
  ["allow_execute", "Exécuter la requête", "En lecture seule. Décoché : Tally n’est qu’un générateur de SQL, à copier et exécuter soi-même."],
  ["show_rows", "Montrer les données à l’utilisateur", "Tableau et graphique. Décoché : seulement le nombre de lignes et les colonnes."],
  ["send_rows_to_model", "Envoyer les données au modèle", "Pour qu’il rédige la réponse. Décoché : la réponse est construite par Tally, le modèle ne voit aucune valeur."],
];

/** "Séjours CHU 2024" -> "sejours-chu-2024" (the identifier of a new connection). */
function slug(name: string): string {
  return name.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);
}

export default function DatabasesPage() {
  const { me, refresh } = useSession();
  const [list, setList] = useState<ConnectionSummary[]>([]);
  const [form, setForm] = useState<ConnectionForm | null>(null);
  const [editing, setEditing] = useState<ConnectionSummary | null>(null);
  const [test, setTest] = useState<ConnectionTest | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(() => {
    api.connections().then((r) => setList(r.connections), (e: unknown) => setMessage({ ok: false, text: String(e) }));
  }, []);
  useEffect(load, [load]);

  const open = (item: ConnectionSummary | null) => {
    setEditing(item);
    setTest(null);
    setMessage(null);
    setForm(item ? {
      id: item.id, name: item.name, dialect: item.dialect as ConnectionForm["dialect"], host: item.host ?? "", port: item.port ?? null,
      database: item.database ?? "", username: item.username ?? "", password: "", data_schema: item.data_schema ?? "",
      extra_schemas: (item.extra_schemas ?? []).join(", "),
      data_access: item.data_access ?? NEW.data_access,
    } : { ...NEW });
  };

  const set = (patch: Partial<ConnectionForm>) => {
    if (!form) return;
    const next = { ...form, ...patch };
    if (!editing && patch.name !== undefined && (form.id === "" || form.id === slug(form.name))) next.id = slug(patch.name);
    setForm(next);
    setTest(null);
  };

  const runTest = async () => {
    if (!form) return;
    setBusy(true);
    try {
      setTest(await api.testConnection(form));
    } catch (e) {
      setTest({ ok: false, error: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!form) return;
    setBusy(true);
    try {
      if (editing) await api.updateConnection(editing.id, form);
      else await api.createConnection(form);
      setMessage({ ok: true, text: t(editing ? "Base « {name} » enregistrée." : "Base « {name} » enregistrée. Ouvrez-la aux utilisateurs dans l’écran Utilisateurs.", { name: form.name }) });
      setForm(null);
      load();
      refresh(); // the database selector of the sidebar
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  const remove = async (item: ConnectionSummary) => {
    if (!window.confirm(t("Supprimer la base « {name} » ? Sa couche sémantique, son historique et les accès des utilisateurs seront perdus.", { name: item.name }))) return;
    try {
      await api.deleteConnection(item.id);
      setMessage({ ok: true, text: t("Base « {name} » supprimée.", { name: item.name }) });
      if (editing?.id === item.id) setForm(null);
      load();
      refresh();
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) });
    }
  };

  if (me.role !== "admin") return <p className="px-8 py-6 text-[13px] text-zinc-500">{t("Réservé aux administrateurs.")}</p>;

  return (
    <div className="space-y-6 px-8 py-6">
      <header className="flex items-start gap-4">
        <div>
          <h1 className="text-[17px] font-semibold tracking-tight">{t("Bases de données")}</h1>
          <p className="max-w-3xl text-[12.5px] text-zinc-500">
            {t("Les bases que Tally peut interroger. Utilisez un compte en lecture seule (droit SELECT uniquement) : Tally vérifie et n’exécute que des lectures, le compte est la dernière protection. Les mots de passe sont chiffrés et jamais réaffichés.")}
          </p>
        </div>
        <button type="button" onClick={() => open(null)} className="ml-auto shrink-0 rounded-md bg-ink px-3 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft">
          {t("Ajouter une base")}
        </button>
      </header>
      {message && (
        <p className={cn("rounded-md px-3 py-2 text-[13px]", message.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800")}>{message.text}</p>
      )}

      <div className="overflow-x-auto rounded-lg border border-line bg-white">
        <table className="w-full text-left text-[13px]">
          <thead className="bg-zinc-50 text-[11.5px] text-zinc-500">
            <tr>
              <th className="px-3 py-2 font-semibold">{t("Base")}</th>
              <th className="px-3 py-2 font-semibold">{t("Type")}</th>
              <th className="px-3 py-2 font-semibold">{t("Serveur")}</th>
              <th className="px-3 py-2 font-semibold">{t("Compte · schéma")}</th>
              <th className="px-3 py-2 font-semibold">{t("Couche sémantique")}</th>
              <th className="px-3 py-2" />
            </tr>
          </thead>
          <tbody>
            {list.length === 0 && <tr><td colSpan={6} className="px-3 py-4 text-zinc-500">{t("Aucune base : cliquez sur « Ajouter une base ».")}</td></tr>}
            {list.map((c) => (
              <tr key={c.id} className={cn("border-t border-line", editing?.id === c.id && form && "bg-amber-50/40")}>
                <td className="px-3 py-2"><div className="font-medium">{c.name}</div><div className="font-mono text-[11.5px] text-zinc-500">{c.id}</div></td>
                <td className="px-3 py-2">{c.dialect === "oracle" ? "Oracle" : "PostgreSQL"}</td>
                <td className="px-3 py-2 font-mono text-[12px]">{c.host}:{c.port}/{c.database}</td>
                <td className="px-3 py-2 font-mono text-[12px]">{c.username} · {[c.data_schema, ...(c.extra_schemas ?? [])].join(", ")}</td>
                <td className="px-3 py-2 text-[12.5px]">{c.has_layer ? t("oui") : <span className="text-amber-700">{t("pas encore")}</span>}</td>
                <td className="px-3 py-2 text-right whitespace-nowrap">
                  <Link href={`/bases/${c.id}`} className="rounded px-2 py-1 text-[12px] text-zinc-600 hover:bg-zinc-100">{t("Tables")}</Link>
                  <Link href={`/bases/${c.id}/regles`} className="rounded px-2 py-1 text-[12px] text-zinc-600 hover:bg-zinc-100">{t("Règles et vocabulaire")}</Link>
                  <Link href={`/bases/${c.id}/couche`} className="rounded px-2 py-1 text-[12px] text-zinc-600 hover:bg-zinc-100">{t("Couche sémantique")}</Link>
                  <Link href={`/bases/${c.id}/evaluation`} className="rounded px-2 py-1 text-[12px] text-zinc-600 hover:bg-zinc-100">{t("Évaluation")}</Link>
                  <button type="button" onClick={() => open(c)} className="rounded px-2 py-1 text-[12px] text-zinc-600 hover:bg-zinc-100">{t("Modifier")}</button>
                  <button type="button" onClick={() => void remove(c)} className="rounded px-2 py-1 text-[12px] text-red-700 hover:bg-red-50">{t("Supprimer")}</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {form && (
        <form onSubmit={(e) => void save(e)} className="max-w-3xl rounded-lg border border-line bg-white px-5 py-4">
          <h2 className="mb-3 text-[13px] font-semibold">{editing ? t("Modifier « {name} »", { name: editing.name }) : t("Nouvelle base")}</h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Nom affiché"><input required value={form.name} onChange={(e) => set({ name: e.target.value })} placeholder={t("Séjours CHU")} className={INPUT} /></Field>
            <Field label="Identifiant (définitif)">
              <input required value={form.id} disabled={!!editing} onChange={(e) => set({ id: e.target.value })} pattern="[a-z0-9][a-z0-9_\-]{0,39}" className={cn(INPUT, "font-mono")} />
            </Field>
            <Field label="Type">
              <select value={form.dialect} onChange={(e) => set({ dialect: e.target.value as ConnectionForm["dialect"] })} className={INPUT}>
                <option value="oracle">Oracle</option>
                <option value="postgres">PostgreSQL</option>
              </select>
            </Field>
            <div className="grid grid-cols-[1fr_7rem] gap-2">
              <Field label="Serveur"><input required value={form.host} onChange={(e) => set({ host: e.target.value })} placeholder={t("db.exemple.local")} className={INPUT} /></Field>
              <Field label="Port"><input type="number" value={form.port ?? ""} placeholder={String(PORTS[form.dialect])}
                onChange={(e) => set({ port: e.target.value ? Number(e.target.value) : null })} className={INPUT} /></Field>
            </div>
            <Field label={form.dialect === "oracle" ? "Nom de service (ex. ORCLPDB1)" : "Nom de la base"}>
              <input required value={form.database} onChange={(e) => set({ database: e.target.value })} className={INPUT} />
            </Field>
            <Field label="Schéma des tables">
              <input required value={form.data_schema} onChange={(e) => set({ data_schema: e.target.value })} placeholder={form.dialect === "oracle" ? "APP_OWNER" : "public"} className={INPUT} />
            </Field>
            <Field label="Autres schémas (facultatif, séparés par des virgules)">
              <input value={form.extra_schemas} onChange={(e) => set({ extra_schemas: e.target.value })} placeholder={form.dialect === "oracle" ? "REFERENTIEL, PATIENTS" : "ref, finance"} className={INPUT} />
            </Field>
            <Field label="Compte (lecture seule)"><input required value={form.username} autoComplete="off" onChange={(e) => set({ username: e.target.value })} className={INPUT} /></Field>
            <Field label={editing ? "Mot de passe (vide = inchangé)" : "Mot de passe"}>
              <input type="password" autoComplete="new-password" required={!editing} value={form.password} onChange={(e) => set({ password: e.target.value })} className={INPUT} />
            </Field>
          </div>

          <fieldset className="mt-4 rounded-md border border-line px-3 py-2">
            <legend className="px-1 text-[12px] font-medium text-zinc-600">{t("Ce que Tally peut faire des données")}</legend>
            {ACCESS.map(([key, label, help]) => (
              <label key={key} className="flex items-start gap-2 py-1 text-[13px]">
                <input type="checkbox" className="mt-0.5" checked={form.data_access.includes(key)}
                  onChange={(e) => set({ data_access: e.target.checked ? [...form.data_access, key] : form.data_access.filter((a) => a !== key) })} />
                <span><span className="font-medium text-zinc-800">{t(label)}</span> <span className="text-zinc-500">— {t(help)}</span></span>
              </label>
            ))}
            {form.data_access.length === 0 && <p className="text-[12px] text-sky-800">{t("Tout décoché : générateur de SQL pur, seul le schéma est lu.")}</p>}
          </fieldset>

          {test && (
            <div className={cn("mt-4 rounded-md px-3 py-2 text-[13px]", test.ok ? (test.warnings?.length ? "bg-amber-50 text-amber-900" : "bg-emerald-50 text-emerald-800") : "bg-red-50 text-red-800")}>
              {test.ok ? (
                <>
                  <div className="font-medium">{tn(test.tables?.length ?? 0, "Connexion réussie : {n} table visible.", "Connexion réussie : {n} tables visibles.")}</div>
                  {!!test.tables?.length && <div className="mt-1 font-mono text-[11.5px] opacity-80">{test.tables.slice(0, 30).join(", ")}{test.tables.length > 30 ? "…" : ""}</div>}
                  {test.warnings?.map((w) => <div key={w} className="mt-1.5">⚠ {w}</div>)}
                </>
              ) : (
                <><span className="font-medium">{t("Échec de la connexion :")}</span> {test.error}</>
              )}
            </div>
          )}

          <div className="mt-4 flex gap-2">
            <button type="button" disabled={busy} onClick={() => void runTest()} className="rounded-md border border-zinc-300 bg-white px-3 py-1.5 text-[13px] font-medium hover:border-zinc-500 disabled:opacity-50">
              {busy ? "…" : t("Tester la connexion")}
            </button>
            <button type="submit" disabled={busy} className="rounded-md bg-ink px-4 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft disabled:opacity-50">{t("Enregistrer")}</button>
            <button type="button" onClick={() => setForm(null)} className="rounded-md px-3 py-1.5 text-[13px] text-zinc-600 hover:bg-zinc-100">{t("Annuler")}</button>
          </div>
        </form>
      )}
    </div>
  );
}

const INPUT = "mt-1 w-full rounded-md border border-zinc-300 bg-white px-2.5 py-1.5 text-[13.5px] disabled:bg-zinc-100";

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return <label className="block text-[12.5px] text-zinc-700">{t(label)}{children}</label>;
}
