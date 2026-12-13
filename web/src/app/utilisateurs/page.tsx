"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";

import { useSession } from "@/components/Session";
import { api, type UserRow } from "@/lib/api";
import { cn } from "@/lib/format";
import { t } from "@/lib/i18n";

const EMPTY = { username: "", display_name: "", role: "user", connections: [] as string[] };

export default function UsersPage() {
  const { me, connections } = useSession();
  const [users, setUsers] = useState<UserRow[]>([]);
  const [form, setForm] = useState(EMPTY);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [provisional, setProvisional] = useState<{ username: string; password: string; created: boolean } | null>(null);

  const load = useCallback(() => {
    api.users().then(setUsers, (e: unknown) => setMessage({ ok: false, text: String(e) }));
  }, []);
  useEffect(load, [load]);

  const run = async (action: () => Promise<unknown>, done: string) => {
    try {
      await action();
      setMessage({ ok: true, text: done });
      load();
      return true;
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) });
      return false;
    }
  };

  const create = async (event: FormEvent) => {
    event.preventDefault();
    let password = "";
    const ok = await run(async () => { password = (await api.createUser(form)).provisional_password ?? ""; }, t("Compte {name} créé.", { name: form.username }));
    if (ok) {
      setProvisional({ username: form.username.trim().toLowerCase(), password, created: true });
      setForm(EMPTY);
    }
  };

  const toggleAccess = (user: UserRow, id: string) => {
    const next = user.connections.includes(id) ? user.connections.filter((c) => c !== id) : [...user.connections, id];
    void run(() => api.updateUser(user.id, { connections: next }), t("Accès de {name} mis à jour.", { name: user.username }));
  };

  const resetPassword = async (user: UserRow) => {
    if (!window.confirm(t("Donner un nouveau mot de passe provisoire à {name} ? Son mot de passe actuel ne marchera plus.", { name: user.username }))) return;
    let password = "";
    const ok = await run(async () => {
      password = (await api.updateUser(user.id, { reset_password: true })).provisional_password ?? "";
    }, t("Mot de passe de {name} réinitialisé.", { name: user.username }));
    if (ok) setProvisional({ username: user.username, password, created: false });
  };

  if (me.role !== "admin") return <p className="px-8 py-6 text-[13px] text-zinc-500">{t("Réservé aux administrateurs.")}</p>;

  return (
    <div className="space-y-6 px-8 py-6">
      <header>
        <h1 className="text-[17px] font-semibold tracking-tight">{t("Utilisateurs")}</h1>
        <p className="max-w-3xl text-[12.5px] text-zinc-500">
          {t("Les administrateurs gèrent les bases et les comptes, et interrogent toutes les bases. Un utilisateur n’interroge que les bases cochées. Chacun ne voit que ses propres conversations.")}
        </p>
      </header>
      {message && (
        <p className={cn("rounded-md px-3 py-2 text-[13px]", message.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800")}>
          {message.text}
        </p>
      )}

      {provisional && (
        <div className="max-w-3xl rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-[13px] text-amber-950">
          <div className="font-medium">{t("Mot de passe provisoire de {name}, affiché une seule fois :", { name: provisional.username })}</div>
          <div className="mt-2 flex items-center gap-2">
            <code className="rounded bg-white px-2 py-1 font-mono text-[14px] select-all">{provisional.password}</code>
            <button type="button" onClick={() => void navigator.clipboard?.writeText(provisional.password)}
              className="rounded border border-amber-400 px-2 py-0.5 text-[12px] hover:bg-amber-100">{t("Copier")}</button>
            <button type="button" onClick={() => setProvisional(null)} className="ml-auto text-[12px] underline">{t("C’est noté")}</button>
          </div>
          <p className="mt-2 text-[12px]">
            {t(provisional.created
              ? "À transmettre à la personne par un canal sûr. À sa première connexion, elle devra choisir son propre mot de passe avant de pouvoir faire quoi que ce soit."
              : "À transmettre à la personne par un canal sûr. À sa prochaine connexion, elle devra choisir son propre mot de passe avant de pouvoir faire quoi que ce soit.")}
          </p>
        </div>
      )}

      <div className="overflow-x-auto rounded-lg border border-line bg-white">
        <table className="w-full text-left text-[13px]">
          <thead className="bg-zinc-50 text-[11.5px] text-zinc-500">
            <tr>
              <th className="px-3 py-2 font-semibold">{t("Compte")}</th>
              <th className="px-3 py-2 font-semibold">{t("Rôle")}</th>
              <th className="px-3 py-2 font-semibold">{t("Bases ouvertes")}</th>
              <th className="px-3 py-2 font-semibold">{t("État")}</th>
              <th className="px-3 py-2" />
            </tr>
          </thead>
          <tbody>
            {users.map((u) => (
              <tr key={u.id} className="border-t border-line align-top">
                <td className="px-3 py-2">
                  <div className="font-medium">{u.display_name}</div>
                  <div className="font-mono text-[11.5px] text-zinc-500">{u.username}</div>
                  {u.must_change && <div className="text-[11px] text-amber-700">{t("mot de passe provisoire")}</div>}
                  {u.directory && <div className="text-[11px] text-sky-700" title={t("Mot de passe vérifié par l’annuaire de l’établissement")}>{t("annuaire")}</div>}
                </td>
                <td className="px-3 py-2">
                  <select value={u.role} disabled={u.id === me.id}
                    onChange={(e) => void run(() => api.updateUser(u.id, { role: e.target.value }), t("Rôle de {name} changé.", { name: u.username }))}
                    className="rounded border border-line bg-white px-1.5 py-1 text-[12.5px]">
                    <option value="user">{t("utilisateur")}</option>
                    <option value="admin">{t("administrateur")}</option>
                  </select>
                </td>
                <td className="px-3 py-2">
                  {u.role === "admin" ? (
                    <span className="text-[12.5px] text-zinc-500">{t("toutes")}</span>
                  ) : connections.length === 0 ? (
                    <span className="text-[12.5px] text-zinc-500">{t("aucune base enregistrée")}</span>
                  ) : (
                    <div className="flex flex-wrap gap-x-3 gap-y-1">
                      {connections.map((c) => (
                        <label key={c.id} className="inline-flex items-center gap-1 text-[12.5px]">
                          <input type="checkbox" checked={u.connections.includes(c.id)} onChange={() => toggleAccess(u, c.id)} />
                          {c.name}
                        </label>
                      ))}
                    </div>
                  )}
                </td>
                <td className="px-3 py-2">
                  <button type="button" disabled={u.id === me.id}
                    onClick={() => void run(() => api.updateUser(u.id, { active: !u.active }), t(u.active ? "{name} désactivé." : "{name} réactivé.", { name: u.username }))}
                    className={cn("rounded px-1.5 py-0.5 text-[12px] font-medium", u.active ? "bg-emerald-50 text-emerald-800" : "bg-zinc-100 text-zinc-600")}>
                    {t(u.active ? "actif" : "désactivé")}
                  </button>
                </td>
                <td className="px-3 py-2 text-right whitespace-nowrap">
                  {!u.directory && (
                    <button type="button" onClick={() => void resetPassword(u)} className="rounded px-2 py-1 text-[12px] text-zinc-600 hover:bg-zinc-100">
                      {t("Réinitialiser le mot de passe")}
                    </button>
                  )}
                  {u.id !== me.id && (
                    <button type="button"
                      onClick={() => { if (window.confirm(t("Supprimer le compte {name} et son historique de conversations ?", { name: u.username }))) void run(() => api.deleteUser(u.id), t("{name} supprimé.", { name: u.username })); }}
                      className="rounded px-2 py-1 text-[12px] text-red-700 hover:bg-red-50">
                      {t("Supprimer")}
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <form onSubmit={(e) => void create(e)} className="max-w-3xl rounded-lg border border-line bg-white px-5 py-4">
        <h2 className="mb-3 text-[13px] font-semibold">{t("Nouveau compte")}</h2>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="text-[12.5px] text-zinc-700">{t("Identifiant")}
            <input required value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} placeholder={t("prenom.nom")}
              className="mt-1 w-full rounded-md border border-zinc-300 px-2.5 py-1.5 text-[13.5px]" />
          </label>
          <label className="text-[12.5px] text-zinc-700">{t("Nom affiché")}
            <input value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })}
              className="mt-1 w-full rounded-md border border-zinc-300 px-2.5 py-1.5 text-[13.5px]" />
          </label>
          <label className="text-[12.5px] text-zinc-700">{t("Rôle")}
            <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}
              className="mt-1 w-full rounded-md border border-zinc-300 bg-white px-2.5 py-1.5 text-[13.5px]">
              <option value="user">{t("utilisateur")}</option>
              <option value="admin">{t("administrateur")}</option>
            </select>
          </label>
        </div>
        {form.role === "user" && connections.length > 0 && (
          <fieldset className="mt-3 text-[12.5px] text-zinc-700">
            <legend>{t("Bases ouvertes")}</legend>
            <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
              {connections.map((c) => (
                <label key={c.id} className="inline-flex items-center gap-1">
                  <input type="checkbox" checked={form.connections.includes(c.id)}
                    onChange={() => setForm({ ...form, connections: form.connections.includes(c.id) ? form.connections.filter((x) => x !== c.id) : [...form.connections, c.id] })} />
                  {c.name}
                </label>
              ))}
            </div>
          </fieldset>
        )}
        <p className="mt-3 text-[12px] text-zinc-500">{t("Tally génère un mot de passe provisoire, affiché une fois ; la personne choisit le sien à sa première connexion.")}</p>
        <button type="submit" className="mt-3 rounded-md bg-ink px-4 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft">{t("Créer le compte")}</button>
      </form>
    </div>
  );
}
