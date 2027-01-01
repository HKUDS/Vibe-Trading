import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { FolderKanban, Loader2, Pin, Unlink } from "lucide-react";
import { ApiError, api, type ProjectSummary, type SessionProject } from "@/lib/api";
import { errorText } from "@/lib/projects";

/**
 * The research project a chat session works in (#2518): shows it, attaches
 * one of the active projects (a user attach is pinned) or detaches it.
 * `refreshKey` changes when the stream reports an attach change.
 */
export function ProjectAttachControl({ sessionId, refreshKey }: { sessionId: string; refreshKey: number }) {
  const { t } = useTranslation();
  const [attached, setAttached] = useState<SessionProject | null | "loading" | "failed">("loading");
  const [projects, setProjects] = useState<ProjectSummary[] | null | "loading">(null);
  const [choice, setChoice] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const request = useRef(0);
  const picker = useRef(0);

  const load = useCallback(() => {
    setAttached("loading");
    const id = ++request.current;
    Promise.resolve()
      .then(() => api.getSessionProject(sessionId))
      .then((result) => { if (request.current === id) setAttached(result.project ?? null); })
      .catch(() => { if (request.current === id) setAttached("failed"); });
  }, [sessionId]);

  useEffect(() => {
    setError(null);
    setProjects(null);
    setChoice("");
    setBusy(false);
    load();
    return () => { picker.current++; };
  }, [load, refreshKey]);

  function openPicker() {
    const id = ++picker.current;
    setError(null);
    setProjects("loading");
    Promise.resolve()
      .then(() => api.listProjects("active"))
      .then((result) => { if (picker.current === id) setProjects(result.projects); })
      .catch(() => {
        if (picker.current !== id) return;
        setProjects(null);
        setError(t("projects.loadError"));
      });
  }

  async function change(projectId: string | null) {
    const id = ++request.current;
    setBusy(true);
    setError(null);
    try {
      const result = await api.setSessionProject(sessionId, projectId);
      if (request.current !== id) return;
      setAttached(result.project ?? null);
      setProjects(null);
      setChoice("");
    } catch (err) {
      if (request.current !== id) return;
      setError(err instanceof ApiError && err.status === 409 ? t("projects.attach.busy") : errorText(err, t("projects.attach.error")));
    } finally {
      if (request.current === id) setBusy(false);
    }
  }

  if (attached === "loading") return <Loader2 role="status" aria-label={t("settings.loading")} className="h-3.5 w-3.5 animate-spin" />;
  if (attached === "failed") return (
    <span role="alert" className="text-xs text-muted-foreground">
      {t("projects.loadError")} <button type="button" className="underline" onClick={load}>{t("runtime.retry")}</button>
    </span>
  );

  const name = attached ? attached.name ?? attached.project_id : null;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
      <FolderKanban className="h-3.5 w-3.5 shrink-0" aria-hidden />
      <span className="sr-only">{t("projects.attach.label")}</span>
      {attached ? (
        <>
          <Link to={`/projects/${encodeURIComponent(attached.project_id)}`} className="max-w-[16rem] truncate font-medium text-foreground hover:text-primary hover:underline"
            title={t("projects.attach.open")}>{name}</Link>
          {attached.status !== "active" && <span>· {t(attached.status === "archived" ? "projects.status_archived" : "projects.attach.missing")}</span>}
          <span className="inline-flex items-center gap-0.5" title={t(attached.pinned ? "projects.attach.pinnedHint" : "projects.attach.autoHint")}>
            {attached.pinned && <Pin className="h-3 w-3" aria-hidden />}
            {t(attached.pinned ? "projects.attach.pinned" : "projects.attach.auto")}
          </span>
          <button type="button" disabled={busy} onClick={() => void change(null)}
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 hover:bg-muted disabled:opacity-50">
            <Unlink className="h-3 w-3" aria-hidden />{t("projects.attach.detach")}
          </button>
        </>
      ) : (
        <span>{t("projects.attach.none")}</span>
      )}
      {projects === null ? (
        <button type="button" disabled={busy} onClick={openPicker} className="rounded px-1.5 py-0.5 hover:bg-muted disabled:opacity-50">
          {t(attached ? "projects.attach.change" : "projects.attach.choose")}
        </button>
      ) : (
        <span className="inline-flex items-center gap-1">
          {projects === "loading" ? <Loader2 role="status" aria-label={t("settings.loading")} className="h-3 w-3 animate-spin" /> : <select aria-label={t("projects.attach.choose")} value={choice} onChange={(event) => setChoice(event.target.value)}
            className="max-w-[14rem] rounded border bg-background px-1.5 py-0.5 text-[11px] text-foreground">
            <option value="">{projects.length ? t("projects.attach.pick") : t("projects.attach.noActive")}</option>
            {projects.filter((project) => project.project_id !== attached?.project_id).map((project) => (
              <option key={project.project_id} value={project.project_id}>{project.name}</option>
            ))}
          </select>}
          <button type="button" disabled={busy || !choice} onClick={() => void change(choice)}
            className="rounded border px-1.5 py-0.5 hover:bg-muted disabled:opacity-50">
            {busy ? <Loader2 className="h-3 w-3 animate-spin" aria-hidden /> : t("projects.attach.attach")}
          </button>
          <button type="button" onClick={() => { picker.current++; setProjects(null); setChoice(""); }} className="rounded px-1.5 py-0.5 hover:bg-muted">
            {t("projects.cancel")}
          </button>
        </span>
      )}
      {error && <span role="alert" className="basis-full text-danger">{error}</span>}
    </div>
  );
}
