"use client";

import { useState, type FormEvent } from "react";

import { passwordProblem, useSession } from "@/components/Session";
import { api } from "@/lib/api";
import { cn } from "@/lib/format";
import { t } from "@/lib/i18n";

export default function AccountPage() {
  const { me, connections } = useSession();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (next !== again) return setMessage({ ok: false, text: t("Les deux nouveaux mots de passe diffèrent.") });
    try {
      await api.changePassword(current, next);
      setMessage({ ok: true, text: t("Mot de passe changé : reconnectez-vous.") });
      setTimeout(() => window.dispatchEvent(new Event("tally:unauthorized")), 1500); // sessions were closed
    } catch (e) {
      setMessage({ ok: false, text: passwordProblem(e instanceof Error ? e.message : String(e)) });
    }
  };

  return (
    <div className="space-y-6 px-8 py-6">
      <header>
        <h1 className="text-[17px] font-semibold tracking-tight">{t("Mon compte")}</h1>
        <p className="text-[12.5px] text-zinc-500">
          {me.display_name || me.username} ({me.username}) · {me.role === "admin" ? t("administrateur, toutes les bases") : t("bases : {list}", { list: connections.map((c) => c.name).join(", ") || t("aucune") })}
        </p>
      </header>
      {me.directory ? (
        <p className="max-w-md rounded-lg border border-line bg-white px-5 py-4 text-[13px] text-zinc-600">
          {t("Votre mot de passe est celui de votre compte de l’établissement : il se change avec les outils habituels de l’établissement, pas dans Tally.")}
        </p>
      ) : (
      <form onSubmit={(e) => void submit(e)} className="max-w-md space-y-3 rounded-lg border border-line bg-white px-5 py-4">
        <h2 className="text-[13px] font-semibold">{t("Changer de mot de passe")}</h2>
        {[
          ["Mot de passe actuel", current, setCurrent, "current-password"],
          ["Nouveau mot de passe (12 caractères au moins)", next, setNext, "new-password"],
          ["Nouveau mot de passe, une seconde fois", again, setAgain, "new-password"],
        ].map(([label, value, set, auto]) => (
          <label key={label as string} className="block text-[12.5px] text-zinc-700">{t(label as string)}
            <input required type="password" autoComplete={auto as string} value={value as string}
              onChange={(e) => (set as (v: string) => void)(e.target.value)}
              className="mt-1 w-full rounded-md border border-zinc-300 px-2.5 py-1.5 text-[13.5px]" />
          </label>
        ))}
        {message && <p className={cn("text-[13px]", message.ok ? "text-emerald-700" : "text-red-700")}>{message.text}</p>}
        <button type="submit" className="rounded-md bg-ink px-4 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft">{t("Changer")}</button>
      </form>
      )}
    </div>
  );
}
