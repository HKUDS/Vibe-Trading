import { useTranslation } from "react-i18next";
import { deskButton, deskField } from "./ui";
import type { DeskExecution, DeskHandoff, DeskNode } from "./types";

const numericFields = ["max_iterations", "timeout_seconds", "max_retries"] as const;

function relativePath(value: string) {
  return Boolean(value.trim()) && !value.startsWith("/") && !/^[a-zA-Z]:/.test(value) &&
    !value.includes("\\") && !value.split("/").some((part) => part === ".." || part === "~");
}

export function validStepSettings(node: DeskNode, sources: DeskNode[]) {
  return numericFields.every((key) => node.execution?.[key] == null ||
    Number.isSafeInteger(node.execution[key]) && node.execution[key]! >= (key === "max_retries" ? 0 : 1)) &&
    (!node.execution?.model_name || Boolean(node.execution.model_name.trim())) &&
    (node.handoffs ?? []).every((file) => sources.some((source) => source.node_id === file.source) &&
      (file.path === "*" || relativePath(file.path)) && relativePath(file.copy_to));
}

interface Props {
  node: DeskNode;
  sources: DeskNode[];
  label: (node: DeskNode) => string;
  allowHandoffs?: boolean;
  change: (changes: Partial<DeskNode>) => void;
}

export function DeskStepSettings({ node, sources, label, change, allowHandoffs = true }: Props) {
  const { t } = useTranslation();
  const execution = node.execution ?? {};
  const files = node.handoffs ?? [];
  function setExecution(key: keyof DeskExecution, value: string) {
    const next = { ...execution };
    if (!value) delete next[key];
    else if (key === "model_name") next.model_name = value;
    else next[key] = Number(value);
    change({ execution: Object.keys(next).length ? next : undefined });
  }
  function setFile(index: number, patch: Partial<DeskHandoff>) {
    change({ handoffs: files.map((file, at) => at === index ? { ...file, ...patch } : file) });
  }
  return <>
    <details className="space-y-2">
      <summary className="cursor-pointer text-sm font-medium">{t("desk.execution.title")}</summary>
      <p className="text-xs text-muted-foreground">{t("desk.execution.hint")}</p>
      <label className="grid gap-1 text-sm">{t("desk.execution.model_name")}
        <input className={deskField} dir="ltr" value={execution.model_name ?? ""}
          placeholder={t("desk.default")} onChange={(event) => setExecution("model_name", event.target.value)} />
      </label>
      {numericFields.map((key) => <label key={key} className="grid gap-1 text-sm">{t(`desk.execution.${key}`)}
        <input className={deskField} type="number" min={key === "max_retries" ? 0 : 1} step="1"
          value={execution[key] ?? ""} placeholder={t("desk.default")}
          onChange={(event) => setExecution(key, event.target.value)} />
      </label>)}
    </details>
    {(allowHandoffs || files.length > 0) && <details className="space-y-2" open={files.length > 0}>
      <summary className="cursor-pointer text-sm font-medium">{t("desk.handoffs.title")}</summary>
      <p className="text-xs text-muted-foreground">{t("desk.handoffs.hint")}</p>
      {files.map((file, index) => <fieldset key={index} className="min-w-0 space-y-2 rounded border p-2">
        <legend className="px-1 text-xs">{t("desk.handoffs.file", { number: index + 1 })}</legend>
        <label className="grid gap-1 text-sm">{t("desk.handoffs.source")}
          <select className={deskField} value={file.source} onChange={(event) => setFile(index, { source: event.target.value })}>
            {!sources.some((source) => source.node_id === file.source) && <option value={file.source}>{file.source}</option>}
            {sources.map((source) => <option key={source.node_id} value={source.node_id}>{label(source)}</option>)}
          </select>
        </label>
        {(["path", "copy_to"] as const).map((key) => <label key={key} className="grid gap-1 text-sm">{t(`desk.handoffs.${key}`)}
          <input className={deskField} dir="ltr" required value={file[key]}
            onChange={(event) => setFile(index, { [key]: event.target.value })} />
        </label>)}
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" checked={file.execution} onChange={(event) => setFile(index, { execution: event.target.checked })} />
          {t("desk.handoffs.execution")}
        </label>
        <button type="button" className={deskButton} onClick={() => change({ handoffs: files.filter((_, at) => at !== index) })}>
          {t("desk.handoffs.remove", { number: index + 1 })}
        </button>
      </fieldset>)}
      <button type="button" className={deskButton} disabled={!sources.length}
        onClick={() => change({ handoffs: [...files, { source: sources[0].node_id, path: "", copy_to: "", execution: false }] })}>
        {t("desk.handoffs.add")}
      </button>
      {!sources.length && <p className="text-xs text-muted-foreground">{t("desk.handoffs.noSources")}</p>}
    </details>}
  </>;
}
