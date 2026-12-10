"use client";

import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";

import { api, askStream, storedResult, type AskBody, type Step } from "@/lib/api";
import type { Turn } from "./TurnView";

/**
 * The questions being asked, kept above the pages: leaving « Demander » for another screen or another conversation
 * does not stop them, and their answers are there on return.
 *
 * - Several conversations can run at once, but at most MAX_STREAMS questions are sent to the server together
 *   (the browser opens only a few connections per server, and the model queue does the rest); the others wait here.
 * - In one conversation, a question waits for the previous one: a follow-up needs its answer.
 */
export type Thread = { key: string; conversationId: string | null; turns: Turn[] };

const MAX_STREAMS = 3;

type RunsValue = {
  threads: Record<string, Thread>;
  current: string;
  running: number;
  /** Questions still waiting or running, per thread. */
  pending: (key: string) => number;
  select: (key: string) => void;
  startNew: () => void;
  open: (conversationId: string) => Promise<void>;
  send: (body: Omit<AskBody, "conversation_id">, shown: string) => void;
  forget: (conversationId: string) => void;
  onFinished: (listener: () => void) => () => void;
};

const RunsContext = createContext<RunsValue | null>(null);

export function useRuns(): RunsValue {
  const value = useContext(RunsContext);
  if (!value) throw new Error("useRuns outside <Runs>");
  return value;
}

const waitStep = (title: string): Step => ({ kind: "queue", title, detail: {}, ms: 0 });

export function Runs({ children }: { children: ReactNode }) {
  const [threads, setThreads] = useState<Record<string, Thread>>(() => ({ "new-0": { key: "new-0", conversationId: null, turns: [] } }));
  const [current, setCurrent] = useState("new-0");
  const [pendingByThread, setPending] = useState<Record<string, number>>({});
  const conversationIds = useRef<Record<string, string | null>>({});
  const tails = useRef<Record<string, Promise<void> | undefined>>({});
  const streams = useRef({ active: 0, waiting: [] as (() => void)[] });
  const listeners = useRef(new Set<() => void>());
  const counter = useRef(0);

  const patchThread = useCallback((key: string, fn: (t: Thread) => Thread) => {
    setThreads((all) => (all[key] ? { ...all, [key]: fn(all[key]) } : all));
  }, []);
  const patchTurn = useCallback(
    (key: string, id: string, fn: (t: Turn) => Turn) =>
      patchThread(key, (t) => ({ ...t, turns: t.turns.map((turn) => (turn.id === id ? fn(turn) : turn)) })),
    [patchThread],
  );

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

  const startNew = useCallback(() => {
    counter.current += 1;
    const key = `new-${counter.current}`;
    setThreads((all) => ({ ...all, [key]: { key, conversationId: null, turns: [] } }));
    setCurrent(key);
  }, []);

  const open = useCallback(async (conversationId: string) => {
    const known = Object.values(threads).find((t) => t.conversationId === conversationId);
    if (known) {
      setCurrent(known.key);
      return;
    }
    const conversation = await api.conversation(conversationId);
    const key = `conv-${conversationId}`;
    conversationIds.current[key] = conversationId;
    setThreads((all) => ({
      ...all,
      [key]: {
        key,
        conversationId,
        turns: conversation.turns.map((t) => ({ id: t.id, question: t.question, steps: [], result: storedResult(conversationId, t), error: null })),
      },
    }));
    setCurrent(key);
  }, [threads]);

  const send = useCallback(
    (body: Omit<AskBody, "conversation_id">, shown: string) => {
      const key = current;
      const id = `${Date.now()}-${Math.random()}`;
      const previous = tails.current[key];
      patchThread(key, (t) => ({
        ...t,
        turns: [...t.turns, { id, question: shown, steps: previous ? [waitStep("En attente de la question précédente de cette conversation")] : [], result: null, error: null }],
      }));
      setPending((p) => ({ ...p, [key]: (p[key] ?? 0) + 1 }));
      const run = async () => {
        await previous;
        await acquire(() => patchTurn(key, id, (turn) => ({ ...turn, steps: [...turn.steps, waitStep("En attente : d’autres questions sont en cours")] })));
        try {
          const result = await askStream({ ...body, conversation_id: conversationIds.current[key] ?? null }, (step) =>
            patchTurn(key, id, (turn) => ({ ...turn, steps: [...turn.steps, step] })),
          );
          conversationIds.current[key] = result.conversation_id;
          patchTurn(key, id, (turn) => ({ ...turn, result }));
          patchThread(key, (t) => ({ ...t, conversationId: result.conversation_id }));
        } catch (error) {
          patchTurn(key, id, (turn) => ({ ...turn, error: `La requête a échoué : ${error instanceof Error ? error.message : String(error)}` }));
        } finally {
          release();
          setPending((p) => ({ ...p, [key]: (p[key] ?? 1) - 1 }));
          listeners.current.forEach((listener) => listener());
        }
      };
      const tail = run();
      tails.current[key] = tail;
      void tail.finally(() => {
        if (tails.current[key] === tail) delete tails.current[key];
      });
    },
    [acquire, current, patchThread, patchTurn, release],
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

  const onFinished = useCallback((listener: () => void) => {
    listeners.current.add(listener);
    return () => void listeners.current.delete(listener);
  }, []);

  const value = useMemo<RunsValue>(
    () => ({
      threads,
      current,
      running: Object.values(pendingByThread).reduce((a, b) => a + b, 0),
      pending: (key) => pendingByThread[key] ?? 0,
      select: setCurrent,
      startNew,
      open,
      send,
      forget,
      onFinished,
    }),
    [threads, current, pendingByThread, startNew, open, send, forget, onFinished],
  );
  return <RunsContext.Provider value={value}>{children}</RunsContext.Provider>;
}
