/**
 * A result as a CSV file that Excel opens directly in French: ";" between columns, decimal comma, UTF-8 with its
 * byte-order mark (accents shown right).
 */
function cell(value: unknown): string {
  if (value === null || value === undefined) return "";
  const text = typeof value === "number" ? String(value).replace(".", ",") : typeof value === "object" ? JSON.stringify(value) : String(value);
  return /[";\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

export function toCsv(columns: string[], rows: unknown[][]): string {
  return "﻿" + [columns, ...rows].map((row) => row.map(cell).join(";")).join("\r\n") + "\r\n";
}

export function downloadCsv(name: string, columns: string[], rows: unknown[][]): void {
  const url = URL.createObjectURL(new Blob([toCsv(columns, rows)], { type: "text/csv;charset=utf-8" }));
  const link = Object.assign(document.createElement("a"), { href: url, download: name });
  link.click();
  URL.revokeObjectURL(url);
}

/** A file name from the question: "chiffre-d-affaires-par-mois.csv". */
export function fileName(question: string): string {
  const slug = question.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  return `${slug.slice(0, 60) || "resultat"}.csv`;
}
