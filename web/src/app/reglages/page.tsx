"use client";

import { useCallback, useEffect, useState } from "react";

import { useSession } from "@/components/Session";
import { api, type EditableSettings, type ServerSettings } from "@/lib/api";
import { cn } from "@/lib/format";
import { locale, t } from "@/lib/i18n";

type Key = keyof EditableSettings;
type FieldDef = { key: Key; label: string; help: string; kind: "model" | "number" | "choice"; unit?: string;
  choices?: [string, string][] };

const SECTIONS: { title: string; fields: FieldDef[] }[] = [
  {
    title: "Modèle",
    fields: [
      { key: "llm_model", label: "Modèle qui écrit le SQL", help: "Changer de modèle change la qualité et la durée des réponses : relancer l’évaluation ensuite.", kind: "model" },
      { key: "llm_answer_model", label: "Modèle qui rédige la réponse", help: "Vide = le même que pour le SQL.", kind: "model" },
      { key: "ollama_num_ctx", label: "Contexte du modèle local", help: "En jetons. Plus grand = plus de mémoire vive ou vidéo.", kind: "number", unit: "jetons" },
      { key: "ollama_num_gpu", label: "Couches sur la carte graphique", help: "-1 = toutes celles qui tiennent (Ollama décide), 0 = processeur seul, N = N couches. Le choix de la carte se fait dans le service Ollama (docs/deploiement.md).", kind: "number", unit: "couches" },
      { key: "ollama_num_batch", label: "Taille des lots de lecture", help: "Jetons du prompt lus d’un coup (0 = défaut d’Ollama, 512). Sur une puce graphique Intel (Vulkan), mettre 256 si le modèle répond par du charabia ou une réponse vide.", kind: "number", unit: "jetons" },
      { key: "gpu_slots", label: "Questions traitées en même temps", help: "Par instance d’Ollama (une par carte graphique, TALLY_OLLAMA_HOSTS). Les autres attendent leur tour. À monter avec OLLAMA_NUM_PARALLEL ; 0 = sans limite (vLLM).", kind: "number", unit: "par carte" },
      { key: "gpu_max_waiting", label: "File d’attente au plus", help: "Au-delà, une nouvelle question est refusée avec un message clair au lieu d’attendre sans fin.", kind: "number", unit: "questions" },
    ],
  },
  {
    title: "Requêtes",
    fields: [
      { key: "max_rows", label: "Lignes renvoyées au plus", help: "Ajouté à chaque requête (FETCH FIRST / LIMIT).", kind: "number", unit: "lignes" },
      { key: "statement_timeout_ms", label: "Durée maximale d’une requête", help: "Au-delà, la base l’interrompt.", kind: "number", unit: "ms" },
      { key: "max_corrections", label: "Corrections automatiques", help: "Nouvelles tentatives quand le SQL est refusé ou échoue.", kind: "number" },
      { key: "history_turns", label: "Mémoire de la conversation", help: "Échanges précédents que le modèle relit avec chaque question. Plus il y en a, plus il suit une longue conversation, mais plus la question est longue à lire (plus lent sur une petite carte graphique).", kind: "number", unit: "échanges" },
      { key: "clarify_policy", label: "Question ambiguë", help: "Demander une précision à l’utilisateur, ou choisir le sens par défaut et le signaler.", kind: "choice",
        choices: [["ask", "demander une précision"], ["assume", "choisir et le signaler"]] },
    ],
  },
  {
    title: "Comptes",
    fields: [
      { key: "session_hours", label: "Durée d’une connexion", help: "Pour les prochaines connexions.", kind: "number", unit: "heures" },
    ],
  },
];

const INPUT = "w-full rounded-md border border-zinc-300 bg-white px-2.5 py-1.5 text-[13px]";
const text = (value: unknown) => (value === null || value === undefined ? "" : String(value));

export default function SettingsPage() {
  const { me } = useSession();
  const [state, setState] = useState<ServerSettings | null>(null);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const show = useCallback((s: ServerSettings) => {
    setState(s);
    setDraft(Object.fromEntries(Object.entries(s.values).map(([k, v]) => [k, text(v)])));
  }, []);
  useEffect(() => {
    api.settings().then(show, (e: unknown) => setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) }));
  }, [show]);

  const changed = state ? (Object.keys(draft) as Key[]).filter((k) => draft[k] !== text(state.values[k])) : [];

  const submit = async (changes: Partial<Record<Key, string | number | null>>, done: string) => {
    setBusy(true);
    setMessage(null);
    try {
      show(await api.saveSettings(changes));
      setMessage({ ok: true, text: done });
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  const save = () => {
    if (!state) return;
    const field = (k: Key) => SECTIONS.flatMap((s) => s.fields).find((f) => f.key === k);
    const changes = Object.fromEntries(changed.map((k) => [k, field(k)?.kind === "number" ? Number(draft[k]) : draft[k]]));
    void submit(changes, t("Réglages enregistrés. Les prochaines questions les utilisent."));
  };

  const backup = async () => {
    setBusy(true);
    try {
      const result = await api.backupNow();
      setState((s) => (s ? { ...s, backups: result.backups } : s));
      setMessage({ ok: true, text: t("Sauvegarde créée : {name}", { name: result.name }) });
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  if (me.role !== "admin") return <p className="px-8 py-6 text-[13px] text-zinc-500">{t("Réservé aux administrateurs.")}</p>;
  const https = typeof window !== "undefined" && window.location.protocol === "https:";

  return (
    <div className="max-w-4xl space-y-5 px-8 py-6">
      <header>
        <h1 className="text-[17px] font-semibold tracking-tight">{t("Réglages")}</h1>
        <p className="text-[12.5px] text-zinc-500">
          {t("Valables pour toutes les bases. Ils remplacent ceux du fichier de configuration du serveur (.env), que l’on retrouve avec « rétablir ». Les adresses, mots de passe et clés restent dans les fichiers du serveur.")}
        </p>
      </header>
      {message && <div className={cn("rounded-md px-3 py-2 text-[13px]", message.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800")}>{message.text}</div>}
      {!state ? <p className="text-[13px] text-zinc-500">{t("Chargement…")}</p> : (
        <>
          {SECTIONS.map((section) => (
            <section key={section.title} className="rounded-lg border border-line bg-white">
              <h2 className="border-b border-line px-4 py-2 text-[13px] font-semibold">{t(section.title)}</h2>
              {section.fields.map((f) => {
                const overridden = state.overridden.includes(f.key);
                const models = state.models ?? [];
                return (
                  <div key={f.key} className="grid grid-cols-[220px_1fr] gap-4 border-t border-line px-4 py-3 first-of-type:border-0">
                    <div>
                      <div className="text-[13px] font-medium">{t(f.label)}</div>
                      <div className="text-[11.5px] text-zinc-500">{t(f.help)}</div>
                    </div>
                    <div className="space-y-1">
                      <div className="flex items-center gap-2">
                        {f.kind === "choice" ? (
                          <select value={draft[f.key]} onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })} className={INPUT}>
                            {f.choices?.map(([v, l]) => <option key={v} value={v}>{t(l)}</option>)}
                          </select>
                        ) : f.kind === "model" && models.length > 0 ? (
                          <select value={draft[f.key]} onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })} className={INPUT}>
                            {f.key === "llm_answer_model" && <option value="">{t("(le même que pour le SQL)")}</option>}
                            {[...new Set([...models, draft[f.key]].filter(Boolean))].map((m) => <option key={m} value={m}>{m}</option>)}
                          </select>
                        ) : (
                          <input type={f.kind === "number" ? "number" : "text"} value={draft[f.key]}
                            onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })} className={INPUT} />
                        )}
                        {f.unit && <span className="text-[12px] text-zinc-500">{t(f.unit)}</span>}
                      </div>
                      <div className="text-[11.5px] text-zinc-400">
                        {overridden ? (
                          <>{t("modifié ici · .env : {value}", { value: text(state.defaults[f.key]) || t("(vide)") })}{" "}
                            <button type="button" disabled={busy} className="underline hover:text-zinc-700"
                              onClick={() => void submit({ [f.key]: null }, t("Valeur du fichier .env rétablie."))}>{t("rétablir")}</button></>
                        ) : t("valeur du fichier .env")}
                      </div>
                    </div>
                  </div>
                );
              })}
            </section>
          ))}
          {state.provider === "ollama" && state.loaded && (
            <p className="text-[12px] text-zinc-600">
              {state.loaded.length === 0 ? t("Aucun modèle chargé en ce moment (il se charge à la première question).") : state.loaded.map((m) => (
                <span key={m.name} className="mr-4">
                  {m.name} : <span className={m.gpu_percent >= 100 ? "text-emerald-800" : m.gpu_percent > 0 ? "text-amber-800" : "text-zinc-800"}>
                    {m.gpu_percent >= 100 ? t("100 % carte graphique") : m.gpu_percent > 0 ? t("{n} % carte graphique, le reste sur le processeur", { n: m.gpu_percent }) : t("processeur seul")}
                  </span> · {t("{size} Go · contexte {context}", { size: (m.size / 1e9).toFixed(1), context: m.context.toLocaleString(locale()) })}
                </span>
              ))}
            </p>
          )}
          {state.queue && (
            <div className="text-[12px] text-zinc-600">
              <p>
                {t("File du modèle : {n} en attente,", { n: state.queue.waiting.length })}{" "}
                {state.queue.hosts.map((h) => `${h.host.replace(/^https?:\/\//, "")} ${h.running}/${state.queue!.slots || "∞"}`).join(" · ") || t("aucune question encore")}
                {(state.queue.counts.refused || state.queue.counts.timeout || state.queue.counts.memory) ? (
                  <span className="text-amber-800">
                    {" "}· {t("refusées {refused}, attente dépassée {timeout}, mémoire GPU {memory}", { refused: state.queue.counts.refused ?? 0, timeout: state.queue.counts.timeout ?? 0, memory: state.queue.counts.memory ?? 0 })}
                  </span>
                ) : null}
              </p>
              {state.queue.history.length > 0 && (
                <p>
                  {t("Derniers appels : attente médiane")}{" "}
                  {[...state.queue.history].map((c) => c.wait_s).sort((a, b) => a - b)[Math.floor(state.queue.history.length / 2)].toFixed(1)} s,
                  {t("durée médiane")}{" "}
                  {[...state.queue.history].map((c) => c.run_s ?? 0).sort((a, b) => a - b)[Math.floor(state.queue.history.length / 2)].toFixed(1)} s
                  {" "}({t("{n} appels", { n: state.queue.history.length })})
                </p>
              )}
            </div>
          )}
          {(state.provider === "ollama" || state.provider === "vllm") && state.models === null && (
            <p className="text-[12px] text-amber-800">{t("{server} ne répond pas : la liste des modèles n’est pas disponible.", { server: state.provider === "vllm" ? "vLLM" : "Ollama" })}</p>
          )}
          <div className="flex justify-end">
            <button type="button" disabled={busy || changed.length === 0} onClick={save}
              className="rounded-md bg-ink px-4 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft disabled:bg-zinc-300">
              {changed.length ? t("Enregistrer ({n})", { n: changed.length }) : t("Aucune modification")}
            </button>
          </div>

          <section className="rounded-lg border border-line bg-white">
            <h2 className="border-b border-line px-4 py-2 text-[13px] font-semibold">{t("Sécurité du serveur")}</h2>
            <ul className="space-y-1.5 px-4 py-3 text-[12.5px]">
              <li className={https ? "text-emerald-800" : "text-amber-800"}>
                {t(https ? "✓ Accès en HTTPS." : "⚠ Accès sans HTTPS : à réserver au poste local. Pour un serveur partagé, voir docs/deploiement.md.")}
              </li>
              <li className={state.server.cookie_secure ? "text-emerald-800" : https ? "text-amber-800" : "text-zinc-600"}>
                {t(state.server.cookie_secure ? "✓ Cookie de session réservé au HTTPS (TALLY_COOKIE_SECURE=true)."
                  : "Cookie de session envoyé aussi en HTTP : mettre TALLY_COOKIE_SECURE=true dans le .env dès que l’accès est en HTTPS.")}
              </li>
              <li className="text-zinc-600">{t("Clé de chiffrement des mots de passe des bases : {key}. Elle n’est pas dans les sauvegardes : la garder à part.", { key: state.server.secret_key })}</li>
            </ul>
          </section>

          <section className="rounded-lg border border-line bg-white">
            <div className="flex items-center border-b border-line px-4 py-2">
              <h2 className="text-[13px] font-semibold">{t("Sauvegardes")}</h2>
              <button type="button" disabled={busy} onClick={() => void backup()}
                className="ml-auto rounded-md border border-zinc-300 px-3 py-1 text-[12.5px] hover:border-zinc-500 disabled:opacity-50">{t("Sauvegarder maintenant")}</button>
            </div>
            <p className="px-4 pt-2 text-[12px] text-zinc-500">
              {t("Connexions, couches et leurs versions, comptes, historique. Une copie est faite à chaque démarrage ; les 30 dernières sont gardées dans instance/backups (à recopier sur une autre machine). Restauration, application arrêtée :")}
              <code className="ml-1 rounded bg-zinc-100 px-1">./tally.sh restaurer instance/backups/…</code>
            </p>
            <ul className="px-4 py-2 font-mono text-[12px]">
              {state.backups.length === 0 ? <li className="font-sans text-zinc-500">{t("Aucune sauvegarde.")}</li> : state.backups.slice(0, 10).map((b) => (
                <li key={b.name} className="flex gap-4 py-0.5">
                  <span>{b.name}</span>
                  <span className="text-zinc-500">{t("{n} Ko", { n: Math.ceil(b.size / 1024) })}</span>
                  <span className="text-zinc-500">{new Date(b.created_at).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" })}</span>
                </li>
              ))}
            </ul>
          </section>
        </>
      )}
    </div>
  );
}
