import { useEffect, useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { api } from "@/lib/api";
import type { DeskLeadRun } from "./types";

export const leadStatusKeys = {
  pending: "swarm.status.pending",
  running: "swarm.status.running",
  complete: "swarm.status.completed",
  partial: "desk.leadPartial",
  failed: "swarm.status.failed",
} as const;

export function DeskLeadCard({ runId, title }: { runId: string; title?: string }) {
  const { t, i18n } = useTranslation();
  const [run, setRun] = useState<DeskLeadRun>();

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const detail = await api.getSwarmRun(encodeURIComponent(runId));
        if (!active) return;
        const next = detail.lead as DeskLeadRun | undefined;
        if (next) {
          setRun(next);
          if (next.status !== "pending" && next.status !== "running") return;
        }
      } catch {
        // A stream frame can arrive just before the run becomes readable.
      }
      if (active) timer = setTimeout(refresh, 2000);
    }
    void refresh();
    return () => { active = false; clearTimeout(timer); };
  }, [runId]);

  const state = run?.status ?? "pending";
  const progress = run?.required_progress;
  const format = new Intl.NumberFormat(i18n.resolvedLanguage);
  return <article className="space-y-3 rounded-xl border bg-card p-4">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <Link className="font-medium text-primary underline underline-offset-4"
        to={`/desk/runs/${encodeURIComponent(runId)}`}>
        <bdi>{run?.title || title || t("desk.runTitle")}</bdi>
      </Link>
      <span className="text-sm text-muted-foreground" role="status">{t(leadStatusKeys[state])}</span>
    </div>
    {progress && (state === "pending" || state === "running") && progress.total > 0 &&
      <div className="flex items-center gap-3 text-sm text-muted-foreground">
        <progress aria-label={t("desk.leadRequiredProgress")} max={progress.total} value={progress.completed}
          className="h-2 flex-1 accent-primary" />
        <bdi className="tabular-nums">{format.format(progress.completed)} / {format.format(progress.total)}</bdi>
      </div>}
    {run?.summary && <p className="break-words text-sm text-muted-foreground" dir="auto">{run.summary}</p>}
    {state === "failed" && run?.error && <p className="break-words text-sm text-muted-foreground" dir="auto">{run.error}</p>}
  </article>;
}
