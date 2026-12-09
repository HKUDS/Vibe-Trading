import type { IdeaRunLink, NoteExport } from "@/lib/api";

/** Save a note or comparison export the backend rendered, under its own filename. */
export function downloadExport(exported: NoteExport): void {
  const url = URL.createObjectURL(new Blob([exported.content], { type: exported.media_type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = exported.filename;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/** Today as YYYY-MM-DD in the browser's zone: the default "data as of" of a new note. */
export function todayIso(now = new Date()): string {
  return [now.getFullYear(), String(now.getMonth() + 1).padStart(2, "0"), String(now.getDate()).padStart(2, "0")].join("-");
}

/** One evidence record per non-empty line, the line being its source URI. */
export function evidenceFromText(text: string): Array<Record<string, unknown>> {
  return text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean).map((source_uri) => ({ source_uri }));
}

/**
 * How a linked run is named, and its id when it lives under the runs root
 * (only those open in the run detail page).
 */
export function runReference(run: IdeaRunLink["run"]): { label: string; runId?: string } {
  if (typeof run === "string") return { label: run };
  const path = String(run.path ?? "");
  const root = String(run.root ?? "");
  const name = path.split(/[/\\]/).filter(Boolean).pop() ?? path;
  if (root === "runs" && name && !path.includes("/")) return { label: name, runId: name };
  return { label: root && root !== "abs" ? `${root}/${path}` : path };
}

/** Numeric entries of a metrics snapshot; anything else is not a metric to format. */
export function numericMetrics(metrics: Record<string, unknown> | undefined): Record<string, number> {
  return Object.fromEntries(
    Object.entries(metrics ?? {}).filter((entry): entry is [string, number] => typeof entry[1] === "number" && Number.isFinite(entry[1])),
  );
}

export function errorText(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}
