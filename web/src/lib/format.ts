import { t } from "./i18n";

export function cn(...classes: (string | false | null | undefined)[]): string {
  return classes.filter(Boolean).join(" ");
}

const MONEY = /(_usd$|revenue|refund|amount|budget|aov|price|received)/i;
const RATIO = /(pct|percent|share|rate|ratio|roi)/i;

// Set from /health (the semantic layer's reporting currency and language) so tables and charts match the answer.
let currency = "";
let locale = "en-US";

export function setReporting(code: string | undefined, language: string | undefined): void {
  currency = (code ?? "").toUpperCase();
  locale = language === "fr" ? "fr-FR" : "en-US";
}

function money(value: number, digits: number): string {
  if (!currency) return value.toLocaleString(locale, { maximumFractionDigits: digits });
  return value.toLocaleString(locale, { style: "currency", currency, maximumFractionDigits: digits });
}

export function humanize(column: string): string {
  const text = column.replace(/_usd$/, " (USD)").replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function isMoney(column: string): boolean {
  return MONEY.test(column) && !RATIO.test(column);
}

export function isRatio(column: string): boolean {
  return RATIO.test(column) && !/roi/i.test(column);
}

export function formatValue(value: unknown, column = ""): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") {
    if (isRatio(column) && Math.abs(value) <= 5) return `${(value * 100).toFixed(1)}%`;
    if (isMoney(column)) return money(value, 2);
    if (Number.isInteger(value)) return value.toLocaleString(locale);
    return value.toLocaleString(locale, { maximumFractionDigits: 4 });
  }
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}T00:00:00/.test(value)) return value.slice(0, 10);
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}T/.test(value)) return value.slice(0, 16).replace("T", " ");
  return String(value);
}

export function compact(value: number, column = ""): string {
  if (isRatio(column) && Math.abs(value) <= 5) return `${(value * 100).toFixed(0)}%`;
  const abs = Math.abs(value);
  const scaled = abs >= 1e6 ? `${(value / 1e6).toFixed(1)}M` : abs >= 1e3 ? `${(value / 1e3).toFixed(0)}K` : `${Number.isInteger(value) ? value : value.toFixed(1)}`;
  const text = locale === "fr-FR" ? scaled.replace(".", ",") : scaled;
  if (!isMoney(column) || !currency) return text;
  const symbol = { USD: "$", EUR: "€", GBP: "£" }[currency] ?? currency;
  return locale === "fr-FR" || symbol === currency ? `${text} ${symbol}` : `${symbol}${text}`;
}

export function ms(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return value >= 1000 ? `${(value / 1000).toFixed(1)} s` : `${Math.round(value)} ms`;
}

export function shortModel(label: string): string {
  return label.replace(/^openrouter\//, "").replace(/^fake\/demo$/, t("modèle de démo hors ligne"));
}
