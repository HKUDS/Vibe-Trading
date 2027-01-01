import { useEffect, useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { api } from "@/lib/api";
import { deskButton, deskErrorKey, type DeskErrorKey } from "./ui";
import type { DeskLeadRun } from "./types";

export const leadStatusKeys = {
  pending: "deskRun.status.pending",
  running: "deskRun.status.running",
  complete: "deskRun.status.completed",
  partial: "desk.leadPartial",
  failed: "deskRun.status.failed",
} as const;

export function RequiredProgress({ progress }: { progress: DeskLeadRun["required_progress"] }) {
  const { t, i18n } = useTranslation();
  if (!progress || progress.total <= 0) return null;
  const format = new Intl.NumberFormat(i18n.resolvedLanguage);
  return <div className="flex items-center gap-3 text-sm text-muted-foreground">
    <progress aria-label={t("desk.leadRequiredProgress")} max={progress.total} value={progress.completed}
      className="h-2 flex-1 accent-primary" />
    <bdi className="tabular-nums">{format.format(progress.completed)} / {format.format(progress.total)}</bdi>
  </div>;
}

export function DeskLeadCard({ runId, title }: { runId: string; title?: string }) {
  const { t } = useTranslation();
  const continuationKey = `swarm-continuation:${runId}`;
  const [activeId, setActiveId] = useState(() => {
    try { return localStorage.getItem(continuationKey) || runId; } catch { return runId; }
  });
  const [run, setRun] = useState<DeskLeadRun>();
  const [terminalStatus, setTerminalStatus] = useState<"failed" | "cancelled">();
  const [retrying, setRetrying] = useState(false);
  const [capabilities, setCapabilities] = useState({ resume: true, retry: true });
  const [retryError, setRetryError] = useState<DeskErrorKey>();

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const detail = await api.getDeskRun(encodeURIComponent(activeId));
        if (!active) return;
        setCapabilities({ resume: detail.can_resume !== false, retry: detail.can_retry !== false });
        const next = detail.lead as DeskLeadRun | undefined;
        if (next) {
          setRun(next);
          if (next.status !== "pending" && next.status !== "running") return;
        }
        if (detail.status === "failed" || detail.status === "cancelled") {
          setTerminalStatus(detail.status);
          return;
        }
      } catch {
        // A stream frame can arrive just before the run becomes readable.
      }
      if (active) timer = setTimeout(refresh, 2000);
    }
    void refresh();
    return () => { active = false; clearTimeout(timer); };
  }, [activeId]);

  async function retry(resume: boolean) {
    setRetrying(true);
    setRetryError(undefined);
    try {
      const next = await api.retryDeskRun(encodeURIComponent(activeId), resume);
      try { localStorage.setItem(continuationKey, next.id); } catch { /* Storage may be unavailable. */ }
      setRun(undefined);
      setTerminalStatus(undefined);
      setActiveId(next.id);
    } catch (error) { setRetryError(deskErrorKey(error)); }
    finally { setRetrying(false); }
  }

  const state = run?.status ?? terminalStatus ?? "pending";
  const progress = run?.required_progress;
  return <article className="space-y-3 rounded-xl border bg-card p-4">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <Link className="font-medium text-primary underline underline-offset-4"
        to={`/desk/runs/${encodeURIComponent(activeId)}`}>
        <bdi>{run?.title || title || t("desk.runTitle")}</bdi>
      </Link>
      <span className="text-sm text-muted-foreground" role="status">{t(state === "cancelled" ? "deskRun.status.cancelled" : leadStatusKeys[state])}</span>
    </div>
    {progress && (state === "pending" || state === "running") &&
      <RequiredProgress progress={progress} />}
    {run?.summary && <p className="break-words text-sm text-muted-foreground" dir="auto">{run.summary}</p>}
    {state === "failed" && run?.error && <p className="break-words text-sm text-muted-foreground" dir="auto">{run.error}</p>}
    {["failed", "partial", "cancelled"].includes(state) && <div className="flex flex-wrap gap-2">
      {capabilities.resume && <button type="button" className={deskButton} disabled={retrying} onClick={() => void retry(true)}>{t("desk.resumeRun")}</button>}
      {capabilities.retry && <button type="button" className={deskButton} disabled={retrying} onClick={() => void retry(false)}>{t("desk.restartRun")}</button>}
    </div>}
    {retryError && <p className="text-sm text-destructive" role="alert">{t(retryError)}</p>}
  </article>;
}
