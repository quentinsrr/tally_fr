"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";

import { SendIcon, SparkIcon } from "@/components/icons";
import { useRuns } from "@/components/Runs";
import { useSession } from "@/components/Session";
import { TurnView } from "@/components/TurnView";
import { api, type ConversationSummary, type Saved } from "@/lib/api";
import { cn } from "@/lib/format";
import { locale, t, tn } from "@/lib/i18n";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <Chat />
    </Suspense>
  );
}

function Chat() {
  const params = useSearchParams();
  const runs = useRuns();
  const currentKey = runs.current;
  const thread = runs.threads[currentKey];
  const turns = thread?.turns ?? [];
  const conversationId = thread?.conversationId ?? null;
  const pendingHere = runs.pending(runs.current);
  const [input, setInput] = useState("");
  const [sqlOnly, setSqlOnly] = useState(false);
  const [saved, setSaved] = useState<Saved[]>([]);
  const [history, setHistory] = useState<ConversationSummary[]>([]);
  const [notice, setNotice] = useState("");
  const { connection } = useSession();
  const [company, setCompany] = useState("");
  const endRef = useRef<HTMLDivElement>(null);
  const autoAsked = useRef(false);

  const loadSaved = useCallback(() => {
    api.saved().then(setSaved, () => setSaved([]));
  }, []);
  const loadHistory = useCallback(() => {
    api.conversations().then(setHistory, () => setHistory([]));
  }, []);
  useEffect(() => {
    loadSaved();
    loadHistory();
  }, [connection, loadSaved, loadHistory]);
  useEffect(() => {
    api.health().then((h) => setCompany(h.company), () => setCompany(""));
  }, []);
  // A question finished (here or in another conversation): its conversation appears in the history; the model
  // writes the title in the background, picked up a little later.
  useEffect(
    () =>
      runs.onFinished(() => {
        loadHistory();
        window.setTimeout(loadHistory, 15000);
      }),
    [runs, loadHistory],
  );

  const { send } = runs;
  const ask = useCallback(
    (question: string) => {
      const q = question.trim();
      if (!q) return;
      setInput("");
      send({ question: q, sql_only: sqlOnly }, q);
    },
    [send, sqlOnly],
  );
  const retry = useCallback((question: string) => send({ question, sql_only: sqlOnly }, question), [send, sqlOnly]);

  useEffect(() => {
    const q = params.get("q");
    if (q && !autoAsked.current) {
      autoAsked.current = true;
      send({ question: q }, q);
    }
  }, [params, send]);

  useEffect(() => {
    const node = endRef.current;
    if (node && typeof node.scrollIntoView === "function") node.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns.length, currentKey]);

  const clarify = (option: { value: string; label: string }, clarificationId: string | null) => {
    send({ question: option.label, clarification: clarificationId ? { id: clarificationId, value: option.value } : null }, option.label);
  };

  const save = (question: string) => {
    api.addSaved(question).then(() => {
      loadSaved();
      setNotice(t("Ajoutée aux favoris (colonne de droite)."));
      window.setTimeout(() => setNotice(""), 4000);
    }, () => undefined);
  };

  const rename = async (c: ConversationSummary) => {
    const title = window.prompt(t("Nouveau titre"), c.title)?.trim();
    if (title) await api.renameConversation(c.id, title).then(loadHistory, () => undefined);
  };

  const remove = async (c: ConversationSummary) => {
    if (!window.confirm(t("Supprimer « {title} » de l’historique ?", { title: c.title }))) return;
    await api.deleteConversation(c.id).then(loadHistory, () => undefined);
    runs.forget(c.id);
  };

  // Conversations started here whose first question has not come back yet: not in the history yet.
  const fresh = Object.values(runs.threads).filter(
    (th) => th.turns.length > 0 && !history.some((c) => c.id === th.conversationId),
  );
  const pendingOf = (id: string) => {
    const th = Object.values(runs.threads).find((x) => x.conversationId === id);
    return th ? runs.pending(th.key) : 0;
  };

  return (
    <div className="flex min-h-screen">
      <section className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center gap-3 border-b border-line bg-paper/90 px-8 py-4 backdrop-blur">
          <div>
            <h1 className="text-[17px] font-semibold tracking-tight">{t("Interroger les données")}</h1>
            <p className="text-[12.5px] text-zinc-500">{t("Questions en langage courant, réponses par un SQL vérifié en lecture seule. Les questions de suite gardent le contexte.")}</p>
          </div>
          {turns.length > 0 && (
            <button type="button" onClick={runs.startNew}
              className="ml-auto rounded-md border border-line bg-white px-3 py-1.5 text-[12.5px] font-medium text-zinc-700 hover:border-zinc-400 disabled:opacity-50">
              {t("Nouvelle conversation")}
            </button>
          )}
        </header>

        <div className="flex-1 space-y-10 px-8 py-8">
          {turns.length === 0 && (
            <div className="max-w-3xl">
              <div className="flex items-center gap-2 text-[13px] font-medium text-tally"><SparkIcon width={16} height={16} /> {company ? t("Base {company}", { company }) : t("Votre base")}</div>
              <h2 className="mt-2 text-[26px] leading-tight font-semibold tracking-tight">{t("Que voulez-vous savoir ?")}</h2>
              <p className="mt-2 max-w-2xl text-[14.5px] leading-relaxed text-zinc-600">
                {t("Tally trouve les tables utiles, écrit le SQL, vérifie qu’il ne peut que lire (aucune écriture, aucune donnée personnelle, aucune jointure qui s’emballe), l’exécute avec un compte en lecture seule, corrige ses erreurs et répond avec les chiffres du résultat.")}
              </p>
              <div className="mt-6 grid gap-2 sm:grid-cols-2">
                {saved.slice(0, 8).map((s) => (
                  <button key={s.id} type="button" onClick={() => ask(s.question)}
                    className="rounded-lg border border-line bg-white px-4 py-3 text-left text-[13.5px] text-zinc-800 shadow-[0_1px_0_rgba(0,0,0,0.02)] hover:border-zinc-400">
                    {s.question}
                    {s.description && <span className="mt-1 block text-[11.5px] text-zinc-500">{s.description}</span>}
                  </button>
                ))}
              </div>
            </div>
          )}
          {turns.map((turn) => (
            <TurnView key={turn.id} turn={turn} onClarify={clarify} onSave={save} onRetry={retry} onStop={thread ? () => runs.stop(thread.key, turn.id) : undefined} busy={false} />
          ))}
          <div ref={endRef} />
        </div>

        {notice && <p className="mx-8 mb-2 rounded-md bg-emerald-50 px-3 py-1.5 text-[12.5px] text-emerald-800">{notice}</p>}
        <form onSubmit={(e) => { e.preventDefault(); ask(input); }} className="sticky bottom-0 border-t border-line bg-paper/95 px-8 py-4 backdrop-blur">
          <div className="flex items-center gap-2 rounded-xl border border-zinc-300 bg-white px-3 py-2 shadow-sm focus-within:border-zinc-500">
            <input value={input} onChange={(e) => setInput(e.target.value)}
              placeholder={t(turns.length ? "Question de suite, ex. « maintenant par mois » ou « seulement l'Europe »" : "ex. Chiffre d'affaires par mois en 2026")}
              className="min-w-0 flex-1 bg-transparent py-1.5 text-[14.5px] outline-none placeholder:text-zinc-400" />
            <label title={t("Écrire et vérifier le SQL sans l’exécuter : aucune donnée n’est lue")}
              className="flex shrink-0 cursor-pointer items-center gap-1 text-[12px] text-zinc-600">
              <input type="checkbox" checked={sqlOnly} onChange={(e) => setSqlOnly(e.target.checked)} /> {t("SQL seulement")}
            </label>
            <button type="submit" disabled={!input.trim()}
              className={cn("flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[13px] font-medium text-white", !input.trim() ? "bg-zinc-300" : "bg-ink hover:bg-ink-soft")}>
              {pendingHere > 0 ? t("Demander ({n} en cours)", { n: pendingHere }) : t("Demander")} <SendIcon width={14} height={14} />
            </button>
          </div>
        </form>
      </section>

      <aside className="sticky top-0 hidden h-screen w-72 shrink-0 overflow-auto border-l border-line bg-white/40 px-5 py-6 lg:block">
        <div className="flex items-center">
          <h3 className="text-[12px] font-semibold tracking-wider text-zinc-500 uppercase">{t("Historique")}</h3>
          <button type="button" onClick={runs.startNew}
            className="ml-auto rounded-md border border-line bg-white px-2 py-0.5 text-[12px] text-zinc-700 hover:border-zinc-400 disabled:opacity-50">{t("+ Nouvelle")}</button>
        </div>
        {history.length === 0 && <p className="mt-2 text-[12.5px] text-zinc-400">{t("Vos conversations apparaîtront ici.")}</p>}
        <ul className="mt-2 max-h-[55vh] space-y-0.5 overflow-auto">
          {fresh.map((th) => (
            <li key={th.key} className={cn("rounded-md", th.key === runs.current && "bg-white shadow-[0_0_0_1px_rgba(0,0,0,0.06)]")}>
              <button type="button" onClick={() => runs.select(th.key)} className="w-full px-2 py-1.5 text-left hover:text-zinc-900">
                <span className="block truncate text-[13px] text-zinc-800">{th.turns[0].question}</span>
                <span className="block text-[11px] font-medium text-tally">{t(runs.pending(th.key) > 0 ? "en cours…" : "terminée")}</span>
              </button>
            </li>
          ))}
          {history.map((c) => (
            <li key={c.id} className={cn("group flex items-start gap-1 rounded-md", c.id === conversationId && "bg-white shadow-[0_0_0_1px_rgba(0,0,0,0.06)]")}>
              <button type="button" onClick={() => void runs.open(c.id)}
                className="min-w-0 flex-1 px-2 py-1.5 text-left hover:text-zinc-900 disabled:opacity-50">
                <span className="block truncate text-[13px] text-zinc-800">{c.title || t("Sans titre")}</span>
                <span className="block text-[11px] text-zinc-400">
                  {when(c.last_at)} · {tn(c.turns, "{n} question", "{n} questions")}
                  {pendingOf(c.id) > 0 && <span className="ml-1 font-medium text-tally">· {t("en cours")}</span>}
                </span>
              </button>
              <button type="button" title={t("Renommer")} onClick={() => void rename(c)}
                className="invisible mt-1.5 rounded px-1 text-[12px] text-zinc-400 group-hover:visible hover:text-zinc-800">✎</button>
              <button type="button" title={t("Supprimer")} onClick={() => void remove(c)}
                className="invisible mt-1.5 rounded px-1 text-[12px] text-zinc-400 group-hover:visible hover:text-red-600">×</button>
            </li>
          ))}
        </ul>
        <h3 className="mt-6 text-[12px] font-semibold tracking-wider text-zinc-500 uppercase">{t("Questions favorites")}</h3>
        {saved.length === 0 && <p className="mt-2 text-[12.5px] text-zinc-400">{t("« ☆ Ajouter aux favoris » sur une question pour la retrouver ici.")}</p>}
        <ul className="mt-3 space-y-1">
          {saved.map((s) => (
            <li key={s.id} className="group flex items-start gap-1">
              <button type="button" onClick={() => ask(s.question)}
                className="flex-1 rounded-md px-2 py-1.5 text-left text-[13px] leading-snug text-zinc-700 hover:bg-white hover:text-zinc-900 disabled:opacity-50">
                {s.question}
                {s.category && <span className="ml-1 text-[11px] text-zinc-400">· {s.category}</span>}
              </button>
              <button type="button" title={t("Retirer")} onClick={() => { void api.deleteSaved(s.id).then(loadSaved); }}
                className="invisible mt-1 rounded px-1 text-[12px] text-zinc-400 group-hover:visible hover:text-red-600">×</button>
            </li>
          ))}
        </ul>
      </aside>
    </div>
  );
}

function when(iso: string): string {
  const date = new Date(iso);
  const days = Math.floor((Date.now() - date.getTime()) / 86_400_000);
  if (days < 1 && date.getDate() === new Date().getDate()) return date.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
  if (days < 7) return date.toLocaleDateString(locale(), { weekday: "long" });
  return date.toLocaleDateString(locale(), { day: "numeric", month: "short" });
}
