// Every French text of the interface has its English entry in src/lib/en.ts (and no entry is left unused).
//   node scripts/i18n-check.mjs          list the problems, exit 1 if any
//   node scripts/i18n-check.mjs --keys   print every key found, as JSON
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const SRC = new URL("../src/", import.meta.url).pathname;
const files = (dir) =>
  readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
    e.isDirectory() ? files(join(dir, e.name)) : /\.tsx?$/.test(e.name) && e.name !== "en.ts" ? [join(dir, e.name)] : [],
  );

const LITERAL = String.raw`"((?:[^"\\\n]|\\.)*)"`;
const unescape = (s) => JSON.parse(`"${s}"`);
const PATTERNS = [
  new RegExp(String.raw`\bt\(\s*${LITERAL}`, "g"), // t("…")
  new RegExp(String.raw`\btn\([^,]+,\s*${LITERAL},\s*${LITERAL}`, "g"), // tn(n, "…", "…")
  new RegExp(String.raw`\bt\([^;\n]*?\?\s*${LITERAL}\s*:\s*${LITERAL}`, "g"), // t(cond ? "…" : "…")
  new RegExp(String.raw`\b(?:label|title|help|unit)[=:]\s*${LITERAL}`, "g"), // texts given to components and tables of fields
  new RegExp(String.raw`\[\s*(?:"[^"]*"|\`[^\`]*\`),\s*${LITERAL}(?:,\s*${LITERAL})?\s*\]`, "g"), // ["key", "label", "help"] rows
];
const FRENCH = /[àâçéèêëîïôûùœÀÉ«»’]/;

const keys = new Set();
for (const file of files(SRC)) {
  // comments are not shown: drop them
  const text = readFileSync(file, "utf8").replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "").replace(/ \/\/ .*$/gm, "");
  for (const pattern of PATTERNS) for (const m of text.matchAll(pattern)) m.slice(1).forEach((k) => k !== undefined && keys.add(unescape(k)));
  // values of label tables (Record<string, string>) and of header lists ["…", "…"].map(…)
  for (const m of text.matchAll(/Record<string, string> = \{([^}]*)\}|\(\{([^}]*)\} as Record<string, string>\)/g)) for (const v of (m[1] ?? m[2]).matchAll(new RegExp(`:\\s*${LITERAL}`, "g"))) keys.add(unescape(v[1]));
  for (const m of text.matchAll(/\[((?:\s*"[^"\n]*",?)+)\s*\]\.map/g)) for (const v of m[1].matchAll(new RegExp(LITERAL, "g"))) keys.add(unescape(v[1]));
  // any other French literal is a text someone forgot to pass to t()
  for (const m of text.matchAll(new RegExp(LITERAL, "g"))) if (FRENCH.test(m[1])) keys.add(unescape(m[1]));
}
for (const k of [...keys]) if (!/[A-Za-zÀ-ÿ]/.test(k) || /^(fr|en)$/.test(k) || /^[\w.+-]+\/[\w.+-]+$/.test(k) || /^(px|py|text|bg|rounded|flex|grid|block|mt|mb)-/.test(k)) keys.delete(k);

if (process.argv.includes("--keys")) {
  console.log(JSON.stringify([...keys].sort(), null, 1));
  process.exit(0);
}
const { EN } = await import(new URL("../src/lib/en.ts", import.meta.url));
const missing = [...keys].filter((k) => !(k in EN) && !ASCII_SAME(k));
const unused = Object.keys(EN).filter((k) => !keys.has(k));
function ASCII_SAME(k) {
  return /^[A-Z0-9 _./%-]+$/.test(k) || ["vLLM", "Ollama", "ms"].includes(k); // SQL, 95 %, names, units: same in both
}
for (const k of missing) console.log(`missing: ${JSON.stringify(k)}`);
for (const k of unused) console.log(`unused:  ${JSON.stringify(k)}`);
process.exit(missing.length || unused.length ? 1 : 0);
