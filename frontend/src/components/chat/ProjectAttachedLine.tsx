import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { FolderKanban } from "lucide-react";
import type { ThreadDisplayItem } from "@/lib/api";

/** A `project.attached` stream frame: the agent's save or attach changed the session's project. */
export interface ProjectAttachedEvent {
  from: string | null;
  to: string | null;
  pinned: boolean;
  reason: "save" | "attach" | "detach" | string;
  name: string | null;
  turn_id?: string | null;
}

export function parseProjectAttached(data: Record<string, unknown>): ProjectAttachedEvent | null {
  if (typeof data.reason !== "string") return null;
  const id = (value: unknown) => (typeof value === "string" && value ? value : null);
  return {
    from: id(data.from),
    to: id(data.to),
    pinned: data.pinned === true,
    reason: data.reason,
    name: id(data.name),
    turn_id: id(data.turn_id),
  };
}

/** The same change twice: the live frame and the history item of one tool result. */
export function sameProjectChange(a: ProjectAttachedEvent, b: ProjectAttachedEvent): boolean {
  const turnsAgree = !a.turn_id || !b.turn_id || a.turn_id === b.turn_id;
  return turnsAgree && a.reason === b.reason && a.from === b.from && a.to === b.to;
}

/** Rebuild the chat lines of a loaded thread from its `project_write` results, timed like the live frame. */
export function projectChangesFromThread(items: ThreadDisplayItem[]): Array<{ timestamp: number; event: ProjectAttachedEvent }> {
  const lines: Array<{ timestamp: number; event: ProjectAttachedEvent }> = [];
  for (const item of items) {
    if (item.type !== "tool_result" || !item.project_change) continue;
    const event = parseProjectAttached({ ...item.project_change, turn_id: item.turn_id });
    if (event) lines.push({ timestamp: item.ts * 1000 + 0.5, event });
  }
  return lines;
}

/** The inline chat line for an attach change; the text is built here, never the server's English message. */
export function ProjectAttachedLine({ event }: { event: ProjectAttachedEvent }) {
  const { t } = useTranslation();
  const name = event.name?.trim() || event.to || "";
  const key = !event.to ? "projects.line.detached"
    : event.reason === "save" ? "projects.line.saved"
      : event.from ? "projects.line.switched" : "projects.line.attached";
  return (
    <p className="flex min-w-0 items-center justify-center gap-1.5 text-xs text-muted-foreground">
      <FolderKanban className="h-3.5 w-3.5" aria-hidden />
      {event.to ? (
        <Link to={`/projects/${encodeURIComponent(event.to)}`} className="min-w-0 [overflow-wrap:anywhere] hover:text-foreground hover:underline">{t(key, { name })}</Link>
      ) : (
        <span>{t(key)}</span>
      )}
    </p>
  );
}
