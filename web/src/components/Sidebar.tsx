"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";

import { api, type Health } from "@/lib/api";
import { cn, setReporting, shortModel } from "@/lib/format";
import { t, useLanguage, type Language } from "@/lib/i18n";
import { AskIcon, AuditIcon, EvalIcon, LogoMark, SchemaIcon, ShieldIcon } from "./icons";
import { useRuns } from "./Runs";
import { useSession } from "./Session";

const NAV = [
  { href: "/", label: "Demander", icon: AskIcon, admin: false },
  { href: "/schema", label: "Schéma et couche sémantique", icon: SchemaIcon, admin: false },
  { href: "/eval", label: "Évaluation", icon: EvalIcon, admin: true },
  { href: "/audit", label: "Journal d'audit", icon: AuditIcon, admin: false },
  { href: "/suivi", label: "Suivi", icon: EvalIcon, admin: true },
  { href: "/bases", label: "Bases de données", icon: SchemaIcon, admin: true },
  { href: "/utilisateurs", label: "Utilisateurs", icon: ShieldIcon, admin: true },
  { href: "/reglages", label: "Réglages", icon: EvalIcon, admin: true },
];

export function Sidebar() {
  const pathname = usePathname();
  const { language, choose } = useLanguage();
  const { me, connections, connection, chooseConnection, logout } = useSession();
  const isAdmin = me.role === "admin";
  const { running } = useRuns();
  const [health, setHealth] = useState<Health | null>(null);
  useEffect(() => {
    api.health().then(
      (h) => {
        setReporting(h.currency, h.language);
        setHealth(h);
      },
      () => setHealth(null),
    );
  }, []);
  return (
    <aside className="sticky top-0 flex h-screen w-64 shrink-0 flex-col overflow-y-auto bg-ink text-zinc-300">
      <Link href="/" className="flex items-center gap-2.5 px-5 pt-6 pb-7">
        <span className="flex size-9 items-center justify-center rounded-lg bg-white/5 text-zinc-100 ring-1 ring-white/10">
          <LogoMark width={22} height={22} />
        </span>
        <span>
          <span className="block text-[18px] font-semibold tracking-tight text-white">Tally</span>
          <span className="block text-[11px] text-zinc-500">{t("des questions, du SQL vérifié")}</span>
        </span>
      </Link>
      <nav className="flex flex-col gap-0.5 px-3">
        {NAV.filter((item) => isAdmin || !item.admin).map(({ href, label, icon: Icon }) => (
          <Link
            key={href}
            href={href}
            className={cn(
              "flex items-center gap-3 rounded-md px-3 py-2 text-[13.5px] font-medium transition",
              pathname === href ? "bg-white/10 text-white" : "text-zinc-400 hover:bg-white/5 hover:text-zinc-100",
            )}
          >
            <Icon width={17} height={17} />
            {t(label)}
            {href === "/" && running > 0 && (
              <span title={t("Questions en cours : elles continuent pendant que vous naviguez")}
                className="ml-auto rounded-full bg-tally px-1.5 text-[11px] font-semibold text-white">{running}</span>
            )}
          </Link>
        ))}
      </nav>
      {connections.length > 0 && (
        <label className="mx-5 mt-6 block text-[12px] text-zinc-500">
          {t("Base interrogée")}
          <select value={connection} onChange={(e) => chooseConnection(e.target.value)}
            className="mt-1 w-full rounded-md border border-white/10 bg-white/5 px-2 py-1.5 text-[13px] text-zinc-100 outline-none">
            {connections.map((c) => <option key={c.id} value={c.id} className="text-zinc-900">{c.name}</option>)}
          </select>
        </label>
      )}
      {isAdmin && connection && (
        <div className="mx-3 mt-4">
          <div className="px-2 pb-1 text-[12px] text-zinc-500">{t("Améliorer les réponses de cette base")}</div>
          {[
            [`/bases/${connection}`, "Tables, descriptions et notes"],
            [`/bases/${connection}/regles`, "Règles et vocabulaire"],
            [`/bases/${connection}/couche`, "YAML et versions"],
            [`/bases/${connection}/evaluation`, "Évaluer la base"],
          ].map(([href, label]) => (
            <Link key={href} href={href}
              className={cn("block rounded-md px-3 py-1.5 text-[13px]",
                pathname === href ? "bg-white/10 text-white" : "text-zinc-400 hover:bg-white/5 hover:text-zinc-100")}>
              {t(label)}
            </Link>
          ))}
        </div>
      )}
      <div className="mt-auto space-y-3 border-t border-white/10 px-5 py-5 text-[12px]">
        {me.accounts && (
          <div className="flex items-center gap-2">
            <div className="min-w-0 flex-1">
              <div className="truncate font-medium text-zinc-200">{me.display_name || me.username}</div>
              <div className="text-zinc-500">{t(isAdmin ? "administrateur" : "utilisateur")} · <Link href="/compte" className="hover:text-zinc-200">{t("mon compte")}</Link></div>
            </div>
            <button type="button" onClick={logout} className="rounded px-2 py-1 text-zinc-400 hover:bg-white/5 hover:text-zinc-100">{t("Déconnexion")}</button>
          </div>
        )}
        {health ? (
          <>
            <div>
              <div className="text-zinc-500">{t("Base")}</div>
              <div className="font-medium text-zinc-200">
                {t("{company} · {tables} tables, {views} vues", { company: health.company || t("votre base"), tables: health.tables, views: health.views })}
              </div>
            </div>
            <div>
              <div className="text-zinc-500">{t("Modèle")}</div>
              <div className="font-medium break-all text-zinc-200">{shortModel(health.model)}</div>
            </div>
            <div className="flex flex-wrap gap-1.5">
              <span className="inline-flex items-center gap-1 rounded bg-emerald-400/10 px-1.5 py-0.5 text-emerald-300">
                <ShieldIcon width={12} height={12} /> {t("lecture seule")}
              </span>
              {health.free_only && health.provider === "openrouter" && (
                <span className="rounded bg-white/5 px-1.5 py-0.5 text-zinc-300">{t("modèles gratuits seulement")}</span>
              )}
              <span className="rounded bg-white/5 px-1.5 py-0.5 text-zinc-300">{t("aujourd’hui : {today}", { today: health.today })}</span>
            </div>
          </>
        ) : (
          <div className="text-zinc-500">{t("API injoignable")}</div>
        )}
        <div className="flex gap-1" role="group" aria-label={t("Langue de l’interface")}>
          {(["fr", "en"] as Language[]).map((code) => (
            <button key={code} type="button" onClick={() => choose(code)} aria-pressed={language === code}
              className={cn("rounded px-1.5 py-0.5 font-semibold uppercase",
                language === code ? "bg-white/10 text-white" : "text-zinc-500 hover:bg-white/5 hover:text-zinc-200")}>
              {code}
            </button>
          ))}
        </div>
      </div>
    </aside>
  );
}
