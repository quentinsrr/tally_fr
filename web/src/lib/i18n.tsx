"use client";

import { createContext, useCallback, useContext, useEffect, useSyncExternalStore, type ReactNode } from "react";

import { EN } from "./en";

/**
 * French or English interface. The French text is the key: `t("Enregistrer")` gives it back in French, or its
 * entry in `EN` in English (the French text itself when an entry is missing). `{name}` parts are filled from `vars`.
 * The choice is kept in the browser; by default, the browser's language (French unless it says otherwise).
 */
export type Language = "fr" | "en";

const KEY = "tally:language";
const EVENT = "tally:language";
let current: Language = "fr";

function stored(): Language {
  const saved = window.localStorage.getItem(KEY);
  if (saved === "fr" || saved === "en") return saved;
  return navigator.language.toLowerCase().startsWith("fr") ? "fr" : "en";
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener(EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

/** The provider's language becomes the one of t(), before its children render (they read it while rendering). */
function follow(lang: Language): void {
  current = lang;
}

/** The current language, for code outside components (API calls, formats). */
export function language(): Language {
  return current;
}

/** The text in the current language. */
export function t(french: string, vars?: Record<string, string | number>): string {
  let text = current === "en" ? (EN[french] ?? french) : french;
  if (vars) for (const [name, value] of Object.entries(vars)) text = text.replaceAll(`{${name}}`, String(value));
  return text;
}

/**
 * A count with its noun: `tn(n, "{n} ligne", "{n} lignes")`. French takes the singular for 0 and 1, English for 1 only.
 */
export function tn(count: number, one: string, many: string, vars?: Record<string, string | number>): string {
  const single = current === "en" ? count === 1 : count <= 1;
  return t(single ? one : many, { n: count.toLocaleString(locale()), ...vars });
}

/** "fr-FR" or "en-US", for numbers and dates. */
export function locale(): string {
  return current === "en" ? "en-US" : "fr-FR";
}

type LanguageValue = { language: Language; choose: (language: Language) => void };

const LanguageContext = createContext<LanguageValue>({ language: "fr", choose: () => {} });

/** Re-renders with the current language (and the components below, through their key). */
export function useLanguage(): LanguageValue {
  return useContext(LanguageContext);
}

export function LanguageProvider({ children }: { children: ReactNode }) {
  // "fr" while the page is rendered on the server and hydrated, then the browser's choice.
  const lang = useSyncExternalStore(subscribe, stored, () => "fr" as Language);
  follow(lang);
  useEffect(() => {
    document.documentElement.lang = lang;
    document.title = t("Tally - interrogez votre base en langage courant");
  }, [lang]);
  const choose = useCallback((next: Language) => {
    window.localStorage.setItem(KEY, next);
    window.dispatchEvent(new Event(EVENT));
  }, []);
  return <LanguageContext.Provider value={{ language: lang, choose }}>{children}</LanguageContext.Provider>;
}
