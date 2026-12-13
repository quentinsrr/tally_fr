"use client";

import { createContext, Fragment, useCallback, useContext, useEffect, useState, type FormEvent, type ReactNode } from "react";

import { api, ApiError, currentConnection, setCurrentConnection, type ConnectionSummary, type Me } from "@/lib/api";
import { t, useLanguage } from "@/lib/i18n";
import { LogoMark } from "./icons";

type SessionValue = {
  me: Me;
  connections: ConnectionSummary[];
  connection: string;
  chooseConnection: (id: string) => void;
  refresh: () => void;
  logout: () => void;
};

const SessionContext = createContext<SessionValue | null>(null);

export function useSession(): SessionValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useSession outside <Session>");
  return value;
}

/** Asks who is logged in before showing anything: the login form, or the app with the chosen database. */
export function Session({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const [connections, setConnections] = useState<ConnectionSummary[]>([]);
  const [connection, setConnection] = useState("");
  useLanguage(); // the login forms follow the language

  const load = useCallback(async () => {
    try {
      const who = await api.me();
      let list: ConnectionSummary[] = [];
      try {
        list = (await api.connections()).connections;
      } catch {
        list = []; // no application database (single database of .env)
      }
      const stored = currentConnection();
      const chosen = list.some((c) => c.id === stored) ? stored : (list[0]?.id ?? "");
      if (chosen !== stored && chosen) setCurrentConnection(chosen);
      setConnections(list);
      setConnection(chosen);
      setMe(who);
    } catch {
      setMe(null);
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loads the session once, then on every 401
    void load();
    const onUnauthorized = () => setMe(null);
    window.addEventListener("tally:unauthorized", onUnauthorized);
    return () => window.removeEventListener("tally:unauthorized", onUnauthorized);
  }, [load]);

  if (me === undefined) return <div className="flex min-h-screen flex-1 items-center justify-center text-[13px] text-zinc-500">{t("Chargement…")}</div>;
  if (me === null) return <Login onDone={() => void load()} />;
  if (me.must_change) return <FirstPassword username={me.username} onDone={() => void load()} />;

  const value: SessionValue = {
    me,
    connections,
    connection,
    chooseConnection: (id) => {
      // No reload: the questions in progress go on (components/Runs), the pages below <PerDatabase> start afresh.
      setCurrentConnection(id);
      setConnection(id);
    },
    refresh: () => void load(),
    logout: () => {
      void api.logout().finally(() => {
        setMe(null);
      });
    },
  };
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

/** The API's reasons, in the interface's language. */
export function passwordProblem(message: string): string {
  if (message.includes("at least")) return t("Au moins 12 caractères.");
  if (message.includes("user name")) return t("Le mot de passe ne doit pas contenir l’identifiant (ni être « admin »).");
  if (message.includes("repetitive")) return t("Trop répétitif : au moins 5 caractères différents.");
  if (message.includes("differ")) return t("Le nouveau mot de passe doit différer de l’actuel.");
  if (message.includes("current password")) return t("Mot de passe actuel incorrect.");
  return message;
}

/** A provisional password (new account, reset, or admin / admin at installation) allows nothing else, as in MedFlow. */
function FirstPassword({ username, onDone }: { username: string; onDone: () => void }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (next !== again) return setError(t("Les deux saisies diffèrent."));
    setBusy(true);
    setError("");
    try {
      await api.changePassword(current, next);
      await api.login(username, next); // the change closed every session, this one included
      onDone();
    } catch (err) {
      setError(passwordProblem(err instanceof Error ? err.message : String(err)));
    } finally {
      setBusy(false);
    }
  };

  const field = (label: string, value: string, set: (v: string) => void, auto: string) => (
    <label className="mt-4 block text-[12.5px] font-medium text-zinc-700">
      {label}
      <input type="password" value={value} onChange={(e) => set(e.target.value)} autoComplete={auto} required
        className="mt-1 w-full rounded-md border border-zinc-300 px-3 py-2 text-[14px] outline-none focus:border-zinc-500" />
    </label>
  );

  return (
    <div className="flex min-h-screen flex-1 items-center justify-center bg-paper px-4">
      <form onSubmit={(e) => void submit(e)} className="w-full max-w-sm rounded-xl border border-line bg-white px-7 py-8 shadow-sm">
        <div className="text-[17px] font-semibold tracking-tight">{t("Choisissez votre mot de passe")}</div>
        <p className="mt-1 text-[12.5px] text-zinc-500">
          {t(username === "admin" ? "Le compte admin a encore son mot de passe d’installation." : "Votre mot de passe est provisoire.")}{" "}
          {t("Choisissez le vôtre pour continuer : 12 caractères au moins, sans votre identifiant.")}
        </p>
        <input type="text" value={username} autoComplete="username" readOnly hidden />
        {field(t(username === "admin" ? "Mot de passe actuel (admin)" : "Mot de passe provisoire"), current, setCurrent, "current-password")}
        {field(t("Nouveau mot de passe"), next, setNext, "new-password")}
        {field(t("Nouveau mot de passe, une seconde fois"), again, setAgain, "new-password")}
        {error && <p className="mt-4 text-[13px] text-red-700">{error}</p>}
        <button type="submit" disabled={busy}
          className="mt-6 w-full rounded-md bg-ink py-2 text-[14px] font-medium text-white hover:bg-ink-soft disabled:opacity-50">
          {t(busy ? "Enregistrement…" : "Enregistrer et continuer")}
        </button>
        <button type="button" onClick={() => void api.logout().finally(() => window.location.reload())}
          className="mt-2 w-full text-[12.5px] text-zinc-500 hover:text-zinc-800">{t("Se déconnecter")}</button>
      </form>
    </div>
  );
}

function Login({ onDone }: { onDone: () => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api.login(username, password);
      onDone();
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 401
          ? t("Identifiant ou mot de passe incorrect.")
          : err instanceof ApiError && err.status === 429
            ? t("Trop d’essais manqués : réessayez dans 15 minutes.")
            : err instanceof ApiError && err.status === 503
              ? t("L’annuaire de l’établissement ne répond pas : réessayez dans un instant, ou prévenez l’administrateur.")
              : t("Connexion impossible : {reason}", { reason: err instanceof Error ? err.message : String(err) }),
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-1 items-center justify-center bg-paper px-4">
      <form onSubmit={(e) => void submit(e)} className="w-full max-w-sm rounded-xl border border-line bg-white px-7 py-8 shadow-sm">
        <div className="mb-6 flex items-center gap-2.5">
          <span className="flex size-9 items-center justify-center rounded-lg bg-ink text-white"><LogoMark width={22} height={22} /></span>
          <div>
            <div className="text-[18px] font-semibold tracking-tight">Tally</div>
            <div className="text-[12px] text-zinc-500">{t("Connexion")}</div>
          </div>
        </div>
        {(
          <>
            <label className="block text-[12.5px] font-medium text-zinc-700">
              {t("Identifiant")}
              <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" autoFocus required
                className="mt-1 w-full rounded-md border border-zinc-300 px-3 py-2 text-[14px] outline-none focus:border-zinc-500" />
            </label>
            <label className="mt-4 block text-[12.5px] font-medium text-zinc-700">
              {t("Mot de passe")}
              <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required
                className="mt-1 w-full rounded-md border border-zinc-300 px-3 py-2 text-[14px] outline-none focus:border-zinc-500" />
            </label>
            {error && <p className="mt-4 text-[13px] text-red-700">{error}</p>}
            <button type="submit" disabled={busy}
              className="mt-6 w-full rounded-md bg-ink py-2 text-[14px] font-medium text-white hover:bg-ink-soft disabled:opacity-50">
              {t(busy ? "Connexion…" : "Se connecter")}
            </button>
          </>
        )}
      </form>
    </div>
  );
}

/**
 * Remounts its content when another database or language is chosen, so every page loads that database's data afresh
 * and shows its text in that language (the questions in progress go on, in <Runs> above).
 */
export function PerDatabase({ children }: { children: ReactNode }) {
  const { connection } = useSession();
  const { language } = useLanguage();
  return <Fragment key={`${connection}:${language}`}>{children}</Fragment>;
}
