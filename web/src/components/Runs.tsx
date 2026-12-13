"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { api, askStream, cancelRun, followRun, storedResult, type AgentResult, type AskBody, type Step } from "@/lib/api";
import { language, t } from "@/lib/i18n";
import { useSession } from "./Session";
import type { Turn } from "./TurnView";

/**
 * The questions being asked, kept above the pages: changing page, conversation or database does not stop them, and
 * a reloaded page gets them back.
 *
 * - The server keeps each question running and its steps (/api/runs): after a reload, the page reattaches to them.
 * - At most MAX_STREAMS questions are sent to the server together (the browser opens only a few connections per
 *   server, the model queue does the rest); the others wait here, written down so a reload does not lose them.
 * - In one conversation, a question waits for the previous one: a follow-up needs its answer.
 */
export type Thread = { key: string; connection: string; conversationId: string | null; turns: Turn[] };

const MAX_STREAMS = 3;
const WAITING_KEY = "tally:waiting";

type Waiting = { key: string; connection: string; turnId: string; body: Omit<AskBody, "conversation_id">; shown: string };

type RunsValue = {
  threads: Record<string, Thread>;
  current: string;
  running: number;
  pending: (key: string) => number;
  select: (key: string) => void;
  startNew: () => void;
  open: (conversationId: string) => Promise<void>;
  send: (body: Omit<AskBody, "conversation_id">, shown: string) => void;
  forget: (conversationId: string) => void;
  stop: (key: string, turnId: string) => void;
  onFinished: (listener: () => void) => () => void;
};

const RunsContext = createContext<RunsValue | null>(null);

export function useRuns(): RunsValue {
  const value = useContext(RunsContext);
  if (!value) throw new Error("useRuns outside <Runs>");
  return value;
}

const waitStep = (title: string): Step => ({ kind: "queue", title, detail: {}, ms: 0 });
/** While the tab is hidden, finished answers count in its title ("(2) Tally") and, if allowed, as a notification. */
const unread = { count: 0, title: "" };
function announce(question: string, ok: boolean) {
  if (typeof document === "undefined" || !document.hidden) return;
  if (unread.count === 0) unread.title = document.title;
  unread.count += 1;
  document.title = `(${unread.count}) ${unread.title}`;
  if ("Notification" in window && Notification.permission === "granted")
    new Notification(t(ok ? "Réponse prête" : "Question terminée sans réponse"), { body: question, tag: "tally" });
}
function seen() {
  if (document.hidden || unread.count === 0) return;
  document.title = unread.title;
  unread.count = 0;
}
function askToNotify() {
  if ("Notification" in window && Notification.permission === "default") void Notification.requestPermission();
}

const newKey = () => `new-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;

function readWaiting(): Waiting[] {
  try {
    return JSON.parse(window.localStorage.getItem(WAITING_KEY) ?? "[]") as Waiting[];
  } catch {
    return [];
  }
}

export function Runs({ children }: { children: ReactNode }) {
  const { connection } = useSession();
  const [threads, setThreads] = useState<Record<string, Thread>>({});
  const [currentBy, setCurrentBy] = useState<Record<string, string>>({});
  const [pendingByThread, setPending] = useState<Record<string, number>>({});
  const conversationIds = useRef<Record<string, string | null>>({});
  const tails = useRef<Record<string, Promise<void> | undefined>>({});
  const streams = useRef({ active: 0, waiting: [] as (() => void)[] });
  const waiting = useRef<Waiting[]>([]);
  const listeners = useRef(new Set<() => void>());
  const stopped = useRef(new Set<string>()); // turns stopped before they were sent

  const patchThread = useCallback((key: string, fn: (t: Thread) => Thread) => {
    setThreads((all) => (all[key] ? { ...all, [key]: fn(all[key]) } : all));
  }, []);
  const patchTurn = useCallback(
    (key: string, id: string, fn: (t: Turn) => Turn) =>
      patchThread(key, (t) => ({ ...t, turns: t.turns.map((turn) => (turn.id === id ? fn(turn) : turn)) })),
    [patchThread],
  );
  const addThread = useCallback((thread: Thread) => {
    conversationIds.current[thread.key] ??= thread.conversationId;
    setThreads((all) => (all[thread.key] ? all : { ...all, [thread.key]: thread }));
  }, []);
  const saveWaiting = () => window.localStorage.setItem(WAITING_KEY, JSON.stringify(waiting.current));

  const acquire = useCallback(async (onWait: () => void) => {
    const s = streams.current;
    if (s.active >= MAX_STREAMS) {
      onWait();
      await new Promise<void>((resolve) => s.waiting.push(resolve));
    }
    s.active += 1;
  }, []);
  const release = useCallback(() => {
    const s = streams.current;
    s.active -= 1;
    s.waiting.shift()?.();
  }, []);

  /** Chain a job after the thread's previous question, counting it as pending until it ends; true when it waits. */
  const chain = useCallback((key: string, job: () => Promise<void>) => {
    setPending((p) => ({ ...p, [key]: (p[key] ?? 0) + 1 }));
    const previous = tails.current[key];
    const tail = (async () => {
      await previous;
      try {
        await job();
      } finally {
        setPending((p) => ({ ...p, [key]: (p[key] ?? 1) - 1 }));
        listeners.current.forEach((listener) => listener());
      }
    })();
    tails.current[key] = tail;
    void tail.finally(() => {
      if (tails.current[key] === tail) delete tails.current[key];
    });
    return previous !== undefined;
  }, []);

  const finish = useCallback(
    (key: string, id: string, result: AgentResult) => {
      conversationIds.current[key] = result.conversation_id;
      announce(result.question, result.status !== "error");
      patchTurn(key, id, (turn) => ({ ...turn, result }));
      patchThread(key, (t) => ({ ...t, conversationId: result.conversation_id }));
    },
    [patchThread, patchTurn],
  );
  const fail = useCallback(
    (key: string, id: string, error: unknown) =>
      patchTurn(key, id, (turn) => ({ ...turn, error: t("La requête a échoué : {reason}", { reason: error instanceof Error ? error.message : String(error) }) })),
    [patchTurn],
  );
  const onStep = useCallback(
    (key: string, id: string) => (step: Step) => patchTurn(key, id, (turn) => ({ ...turn, steps: [...turn.steps, step] })),
    [patchTurn],
  );

  /** Queue a question in its thread: it waits for the previous one, then for a free stream, then runs. */
  const enqueue = useCallback(
    (item: Waiting) => {
      waiting.current.push(item);
      saveWaiting();
      const { key, turnId: id } = item;
      const queued = chain(key, async () => {
        const drop = () => {
          waiting.current = waiting.current.filter((w) => w.turnId !== id);
          saveWaiting();
        };
        if (stopped.current.has(id)) return drop();
        await acquire(() => patchTurn(key, id, (turn) => ({ ...turn, steps: [...turn.steps, waitStep(t("En attente : d’autres questions sont en cours"))] })));
        drop();
        if (stopped.current.has(id)) return release();
        try {
          const body = { ...item.body, conversation_id: conversationIds.current[key] ?? null, thread: key };
          // The server names the conversation at once: the tab joins it in the history while the question runs.
          const started = (run: { id: string; conversation_id: string | null }) => {
            if (stopped.current.has(id)) void cancelRun(run.id); // stopped while it was being sent
            patchTurn(key, id, (turn) => ({ ...turn, runId: run.id }));
            conversationIds.current[key] = run.conversation_id;
            patchThread(key, (t) => ({ ...t, conversationId: run.conversation_id }));
          };
          const result = await askStream({ ...body, language: language() }, onStep(key, id), item.connection, started);
          if (!stopped.current.has(id)) finish(key, id, result);
        } catch (error) {
          fail(key, id, error);
        } finally {
          release();
        }
      });
      if (queued) patchTurn(key, id, (turn) => ({ ...turn, steps: [waitStep(t("En attente de la question précédente de cette conversation")), ...turn.steps] }));
    },
    [acquire, chain, fail, finish, onStep, patchThread, patchTurn, release],
  );

  useEffect(() => {
    document.addEventListener("visibilitychange", seen);
    return () => document.removeEventListener("visibilitychange", seen);
  }, []);

  // Once per page: put back the questions the server is still answering, then those that waited here.
  const restored = useRef(false);
  useEffect(() => {
    if (restored.current) return;
    restored.current = true;
    void (async () => {
      const left = readWaiting();
      const runs = await api.runs().catch(() => []);
      const byThread = new Map<string, typeof runs>();
      for (const run of runs) if (run.thread) byThread.set(run.thread, [...(byThread.get(run.thread) ?? []), run]);
      for (const [key, list] of byThread) {
        // Only threads still in use: a question running, or one waiting after it.
        if (!list.some((r) => !r.done) && !left.some((w) => w.key === key)) {
          byThread.delete(key);
          continue;
        }
        const first = list[0];
        let earlier: Turn[] = [];
        if (first.conversation_id) {
          const id = first.conversation_id;
          const conversation = await api.conversation(id).catch(() => null);
          earlier = (conversation?.turns ?? [])
            .filter((t) => Date.parse(t.created_at) / 1000 < first.started)
            .map((t) => ({ id: t.id, question: t.question, steps: [], result: storedResult(id, t), error: null }));
        }
        addThread({
          key,
          connection: first.connection,
          conversationId: first.conversation_id,
          turns: [...earlier, ...list.map((r) => ({ id: r.id, runId: r.id, question: r.question, steps: [], result: null, error: null }))],
        });
        for (const run of list) {
          chain(key, async () => {
            try {
              finish(key, run.id, await followRun(run.id, onStep(key, run.id)));
            } catch (error) {
              fail(key, run.id, error);
            }
          });
        }
      }
      for (const item of left) {
        addThread({ key: item.key, connection: item.connection, conversationId: null, turns: [] });
        patchThread(item.key, (t) => ({ ...t, turns: [...t.turns, { id: item.turnId, question: item.shown, steps: [], result: null, error: null }] }));
        enqueue(item);
      }
      const back: { thread: string; connection: string }[][] = [...byThread.values(), ...left.map((w) => [{ thread: w.key, connection: w.connection }])];
      for (const [run] of back) setCurrentBy((c) => (c[run.connection] ? c : { ...c, [run.connection]: run.thread }));
    })();
  }, [addThread, chain, enqueue, fail, finish, onStep, patchThread]);

  // Each database has its own conversation on screen; none yet = an empty one, created by its first question.
  const current = currentBy[connection] ?? "";

  const select = useCallback((key: string) => setCurrentBy((c) => ({ ...c, [connection]: key })), [connection]);

  const startNew = useCallback(() => select(""), [select]);

  const open = useCallback(
    async (conversationId: string) => {
      const known = Object.values(threads).find((t) => t.conversationId === conversationId);
      if (known) return select(known.key);
      const conversation = await api.conversation(conversationId);
      const key = `conv-${conversationId}`;
      addThread({
        key,
        connection,
        conversationId,
        turns: conversation.turns.map((t) => ({ id: t.id, question: t.question, steps: [], result: storedResult(conversationId, t), error: null, feedback: conversation.feedback?.[t.id] })),
      });
      select(key);
    },
    [addThread, connection, select, threads],
  );

  const send = useCallback(
    (body: Omit<AskBody, "conversation_id">, shown: string) => {
      askToNotify(); // the browser asks once, on the first question
      const key = current || newKey();
      const turnId = `${Date.now()}-${Math.random()}`;
      const turn = { id: turnId, question: shown, steps: [], result: null, error: null };
      if (current) patchThread(key, (t) => ({ ...t, turns: [...t.turns, turn] }));
      else {
        addThread({ key, connection, conversationId: null, turns: [turn] });
        select(key);
      }
      enqueue({ key, connection, turnId, body, shown });
    },
    [addThread, connection, current, enqueue, patchThread, select],
  );

  const forget = useCallback(
    (conversationId: string) => {
      const known = Object.values(threads).find((t) => t.conversationId === conversationId);
      if (!known) return;
      setThreads((all) => {
        const rest = { ...all };
        delete rest[known.key];
        return rest;
      });
      if (known.key === current) startNew();
    },
    [current, startNew, threads],
  );

  const stop = useCallback(
    (key: string, turnId: string) => {
      const turn = threads[key]?.turns.find((t) => t.id === turnId);
      if (!turn || turn.result || turn.error) return;
      if (turn.runId) return void cancelRun(turn.runId); // its stream ends on "cancelled"
      stopped.current.add(turnId); // not sent yet: it is skipped when its turn comes
      patchTurn(key, turnId, (t) => ({ ...t, error: "cancelled" }));
    },
    [patchTurn, threads],
  );

  const onFinished = useCallback((listener: () => void) => {
    listeners.current.add(listener);
    return () => void listeners.current.delete(listener);
  }, []);

  const value = useMemo<RunsValue>(() => {
    const shown = Object.fromEntries(Object.entries(threads).filter(([, t]) => t.connection === connection));
    return {
      threads: shown,
      current,
      running: Object.values(pendingByThread).reduce((a, b) => a + b, 0),
      pending: (key) => pendingByThread[key] ?? 0,
      select,
      startNew,
      open,
      send,
      forget,
      stop,
      onFinished,
    };
  }, [threads, connection, current, pendingByThread, select, startNew, open, send, forget, stop, onFinished]);
  return <RunsContext.Provider value={value}>{children}</RunsContext.Provider>;
}
