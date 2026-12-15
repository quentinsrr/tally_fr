"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { useSession } from "@/components/Session";
import { api, type LayerSave, type LayerVersion } from "@/lib/api";
import { cn } from "@/lib/format";
import { locale, t } from "@/lib/i18n";

const BUTTON = "rounded-md border border-zinc-300 bg-white px-3 py-1.5 text-[13px] hover:border-zinc-500 disabled:opacity-50";

function sourceLabel(source: string): string {
  if (source.startsWith("restore:")) return t("restauration de la version {n}", { n: source.slice(8) });
  const label = ({ editor: "éditeur", import: "import de fichier", tables: "écran Tables", rules: "écran Règles et vocabulaire", initial: "état initial" } as Record<string, string>)[source];
  return label ? t(label) : source;
}

function when(iso: string): string {
  return new Date(iso).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" });
}

type Result = { kind: "check" | "save" | "restore"; result: LayerSave };

export default function LayerPage() {
  const { id } = useParams<{ id: string }>();
  const { me, connections } = useSession();
  const name = connections.find((c) => c.id === id)?.name ?? id;
  const [saved, setSaved] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [source, setSource] = useState<"editor" | "import">("editor");
  const [versions, setVersions] = useState<LayerVersion[]>([]);
  const [preview, setPreview] = useState<{ id: number; yaml: string } | null>(null);
  const [outcome, setOutcome] = useState<Result | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const dirty = saved !== null && text !== saved;

  const load = useCallback(() => {
    Promise.all([api.layer(id), api.layerVersions(id)]).then(
      ([layer, list]) => { setSaved(layer.yaml); setText(layer.yaml); setSource("editor"); setVersions(list.versions); },
      (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
    );
  }, [id]);
  useEffect(load, [load]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const run = async (kind: Result["kind"], call: () => Promise<LayerSave>) => {
    setBusy(true);
    setError(null);
    setOutcome(null);
    try {
      const result = await call();
      setOutcome({ kind, result });
      if (result.saved) {
        setPreview(null);
        load();
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const importFile = async (chosen: File | undefined) => {
    if (!chosen) return;
    if (chosen.size > 2_000_000) { setError("fichier trop gros (2 Mo au plus)"); return; }
    setText(await chosen.text());
    setSource("import");
    setOutcome(null);
    setPreview(null);
    if (file.current) file.current.value = "";
  };

  const exportText = (content: string, suffix = "") => {
    const url = URL.createObjectURL(new Blob([content], { type: "application/yaml" }));
    const link = Object.assign(document.createElement("a"), { href: url, download: `couche-${id}${suffix}.yaml` });
    link.click();
    URL.revokeObjectURL(url);
  };

  const showVersion = async (version: number) => {
    try {
      setPreview(await api.layerVersion(id, version));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  // Tab inserts two spaces (YAML indentation) instead of leaving the editor.
  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== "Tab" || e.shiftKey) return;
    e.preventDefault();
    const area = e.currentTarget;
    const { selectionStart: start, selectionEnd: end } = area;
    setText(text.slice(0, start) + "  " + text.slice(end));
    requestAnimationFrame(() => area.setSelectionRange(start + 2, start + 2));
  };

  if (me.role !== "admin") return <p className="px-8 py-6 text-[13px] text-zinc-500">{t("Réservé aux administrateurs.")}</p>;
  const failedSave = outcome && !outcome.result.saved && outcome.kind !== "check" && outcome.result.problems.length > 0;

  return (
    <div className="space-y-4 px-8 py-6">
      <header>
        <Link href="/bases" className="text-[12px] text-zinc-500 hover:text-zinc-800">{t("← Bases de données")}</Link>
        <h1 className="mt-1 text-[17px] font-semibold tracking-tight">{t("Couche sémantique de « {name} »", { name })}</h1>
        <p className="max-w-3xl text-[12.5px] text-zinc-500">
          {t("Le dictionnaire que lit le modèle : descriptions, synonymes, règles métier, indicateurs, vues sémantiques et jointures (format décrit dans docs/couche-semantique.md). Chaque enregistrement est d’abord contrôlé contre la base, puis gardé comme une version que l’on peut restaurer. Pour exposer des tables ou les décrire sans écrire de YAML :")}{" "}
          <Link href={`/bases/${id}`} className="underline">{t("écran Tables")}</Link>.
        </p>
      </header>

      {error && <div className="rounded-md bg-red-50 px-3 py-2 text-[13px] text-red-800">{error}</div>}
      {outcome && (
        <div className={cn("rounded-md px-3 py-2 text-[13px]",
          outcome.result.saved ? (outcome.result.problems.length ? "bg-amber-50 text-amber-900" : "bg-emerald-50 text-emerald-800")
            : outcome.result.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800")}>
          {outcome.result.saved
            ? t(outcome.kind === "restore" ? "Version restaurée. Les prochaines questions en tiennent compte." : "Enregistré. Les prochaines questions en tiennent compte.")
            : t(outcome.result.ok ? "Aucun problème : la couche correspond à la base." : outcome.kind === "check" ? "Problèmes trouvés :" : "Rien n’a été enregistré :")}
          {outcome.result.problems.length > 0 && (
            <ul className="mt-1 list-disc pl-5 font-mono text-[12px]">{outcome.result.problems.map((p) => <li key={p}>{p}</li>)}</ul>
          )}
          {(outcome.result.warnings?.length ?? 0) > 0 && (
            <div className="mt-2 rounded bg-amber-50 px-2 py-1 text-amber-900">
              {t("Attention : le compte de lecture peut encore lire ces données personnelles ; seuls les contrôles de Tally les cachent. Retirez-lui le droit dans la base :")}
              <ul className="mt-1 list-disc pl-5 font-mono text-[12px]">{outcome.result.warnings?.map((w) => <li key={w}>{w}</li>)}</ul>
            </div>
          )}
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-[1fr_280px]">
        <section className="space-y-2">
          {preview ? (
            <>
              <div className="flex flex-wrap items-center gap-2 rounded-md bg-sky-50 px-3 py-2 text-[13px] text-sky-900">
                <span className="mr-auto">{t("Version {n} (lecture seule)", { n: preview.id })}</span>
                <button type="button" className={BUTTON} disabled={busy} onClick={() => void run("restore", () => api.restoreLayerVersion(id, preview.id))}>{t("Restaurer cette version")}</button>
                <button type="button" className={BUTTON} onClick={() => { setText(preview.yaml); setSource("editor"); setPreview(null); }}>{t("Copier dans l’éditeur")}</button>
                <button type="button" className={BUTTON} onClick={() => exportText(preview.yaml, `-v${preview.id}`)}>{t("Exporter")}</button>
                <button type="button" className={BUTTON} onClick={() => setPreview(null)}>{t("Fermer")}</button>
              </div>
              <pre className="h-[65vh] overflow-auto rounded-lg border border-line bg-zinc-50 p-3 font-mono text-[12.5px] leading-5">{preview.yaml}</pre>
            </>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" className={BUTTON} disabled={busy || saved === null} onClick={() => void run("check", () => api.saveLayer(id, text, { dry_run: true }))}>
                  {t("Vérifier")}
                </button>
                <button type="button" disabled={busy || !dirty} onClick={() => void run("save", () => api.saveLayer(id, text, { source }))}
                  className="rounded-md bg-ink px-4 py-1.5 text-[13px] font-medium text-white hover:bg-ink-soft disabled:bg-zinc-300">
                  {t(busy ? "Contrôle contre la base…" : "Enregistrer")}
                </button>
                {failedSave && dirty && (
                  <button type="button" disabled={busy} onClick={() => void run("save", () => api.saveLayer(id, text, { source, force: true }))}
                    className="rounded-md border border-amber-400 bg-amber-50 px-3 py-1.5 text-[13px] text-amber-900 hover:border-amber-600"
                    title={t("Par exemple quand un droit SELECT est en attente : les références manquantes seront ignorées")}>
                    {t("Enregistrer malgré les problèmes")}
                  </button>
                )}
                {dirty && (
                  <button type="button" className={BUTTON} disabled={busy} onClick={() => { setText(saved ?? ""); setSource("editor"); setOutcome(null); }}>
                    {t("Annuler les modifications")}
                  </button>
                )}
                <span className="ml-auto" />
                <input ref={file} type="file" accept=".yaml,.yml,text/yaml,application/yaml" className="hidden" onChange={(e) => void importFile(e.target.files?.[0])} />
                <button type="button" className={BUTTON} onClick={() => file.current?.click()}>{t("Importer un fichier…")}</button>
                <button type="button" className={BUTTON} disabled={!text} onClick={() => exportText(text)}>{t("Exporter")}</button>
              </div>
              {source === "import" && dirty && <p className="text-[12px] text-sky-800">{t("Fichier importé dans l’éditeur : vérifiez puis enregistrez.")}</p>}
              <textarea value={text} onChange={(e) => setText(e.target.value)} onKeyDown={onKeyDown} spellCheck={false}
                aria-label={t("Couche sémantique (YAML)")} placeholder={saved === null ? t("Chargement…") : "version: 1\nreporting:\n  language: fr\ntables:\n  …"}
                className="h-[65vh] w-full resize-y rounded-lg border border-line bg-white p-3 font-mono text-[12.5px] leading-5 outline-none focus:border-zinc-400" />
              <p className="text-[11.5px] text-zinc-400">{t("{n} lignes", { n: text.split("\n").length })}{dirty ? t(" · modifié, non enregistré") : ""}</p>
            </>
          )}
        </section>

        <aside className="space-y-2">
          <h2 className="text-[13px] font-semibold">{t("Versions")}</h2>
          {versions.length === 0 ? (
            <p className="text-[12px] text-zinc-500">{t("Aucune version : la première est gardée au premier enregistrement.")}</p>
          ) : (
            <ul className="max-h-[70vh] overflow-auto rounded-lg border border-line bg-white">
              {versions.map((v, index) => (
                <li key={v.id}>
                  <button type="button" onClick={() => void showVersion(v.id)}
                    className={cn("block w-full border-t border-line px-3 py-2 text-left text-[12px] first:border-0 hover:bg-zinc-50", preview?.id === v.id && "bg-sky-50")}>
                    <span className="font-medium">{t("n° {n}", { n: v.id })}</span>{index === 0 && <span className="ml-1.5 rounded bg-emerald-50 px-1 text-[10.5px] text-emerald-700">{t("en service")}</span>}
                    <span className="block text-zinc-500">{when(v.created_at)}{v.author ? ` · ${v.author}` : ""}</span>
                    <span className="block text-zinc-400">{sourceLabel(v.source)} · {t("{n} lignes", { n: v.lines })}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </aside>
      </div>
    </div>
  );
}
