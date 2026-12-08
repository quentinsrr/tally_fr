"use client";

import { createContext, useCallback, useContext, useEffect, useState, type FormEvent, type ReactNode } from "react";

import { api, ApiError, currentConnection, setCurrentConnection, type ConnectionSummary, type Me } from "@/lib/api";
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
  const [setupNeeded, setSetupNeeded] = useState(false);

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
    } catch (error) {
      setSetupNeeded(error instanceof ApiError && error.message.includes("first administrator"));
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

  if (me === undefined) return <div className="flex min-h-screen flex-1 items-center justify-center text-[13px] text-zinc-500">Chargement…</div>;
  if (me === null) return <Login onDone={() => void load()} setupNeeded={setupNeeded} />;

  const value: SessionValue = {
    me,
    connections,
    connection,
    chooseConnection: (id) => {
      setCurrentConnection(id);
      window.location.reload(); // every page reloads its data for the new database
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

function Login({ onDone, setupNeeded }: { onDone: () => void; setupNeeded: boolean }) {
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
          ? "Identifiant ou mot de passe incorrect."
          : err instanceof ApiError && err.status === 429
            ? "Trop d’essais manqués : réessayez dans quelques minutes."
            : `Connexion impossible : ${err instanceof Error ? err.message : String(err)}`,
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
            <div className="text-[12px] text-zinc-500">Connexion</div>
          </div>
        </div>
        {setupNeeded ? (
          <p className="rounded-md bg-amber-50 px-3 py-2 text-[13px] text-amber-900">
            Aucun compte n’existe encore. Sur le serveur, créer le premier administrateur avec <code>./tally.sh admin</code>.
          </p>
        ) : (
          <>
            <label className="block text-[12.5px] font-medium text-zinc-700">
              Identifiant
              <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" autoFocus required
                className="mt-1 w-full rounded-md border border-zinc-300 px-3 py-2 text-[14px] outline-none focus:border-zinc-500" />
            </label>
            <label className="mt-4 block text-[12.5px] font-medium text-zinc-700">
              Mot de passe
              <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required
                className="mt-1 w-full rounded-md border border-zinc-300 px-3 py-2 text-[14px] outline-none focus:border-zinc-500" />
            </label>
            {error && <p className="mt-4 text-[13px] text-red-700">{error}</p>}
            <button type="submit" disabled={busy}
              className="mt-6 w-full rounded-md bg-ink py-2 text-[14px] font-medium text-white hover:bg-ink-soft disabled:opacity-50">
              {busy ? "Connexion…" : "Se connecter"}
            </button>
          </>
        )}
      </form>
    </div>
  );
}
