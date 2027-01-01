import { sessionTitle } from "@/lib/presentation/sessionTitle";
import { userError } from "@/lib/presentation/errors";
import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { Archive, Ellipsis, Pencil, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { useSessionsStore } from "@/stores/sessions";
import { cn } from "@/lib/utils";
import type { SessionItem } from "@/lib/api";
import { SessionRow, sessionDate } from "./SessionRow";

export const SessionList = memo(function SessionList({ sessions, activeSessionId, streamingSessionId, onNavigate }: {
  sessions: SessionItem[]; activeSessionId: string | null; streamingSessionId: string | null; onNavigate: () => void;
}) {
  const { t, i18n } = useTranslation();
  const pendingSessionActions = useRef(new Set<string>());
  const [menuTarget, setMenuTarget] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const [renameTarget, setRenameTarget] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");

  const archiveSession = async (sid: string) => {
    if (pendingSessionActions.current.has(sid)) return;
    pendingSessionActions.current.add(sid);
    try {
      await useSessionsStore.getState().archive(sid, true);
      setMenuTarget(null);
      toast.success(t("settings.chatArchived"));
    } catch {
      toast.error(t("settings.archiveError"));
    } finally {
      pendingSessionActions.current.delete(sid);
    }
  };

  const deleteSession = async (sid: string) => {
    if (pendingSessionActions.current.has(sid)) return;
    pendingSessionActions.current.add(sid);
    try {
      await useSessionsStore.getState().remove(sid);
      setDeleteTarget(null);
    } catch (error) {
      toast.error(userError(error, t("topbar.deleteFailed")));
    } finally {
      pendingSessionActions.current.delete(sid);
    }
  };

  const renameSession = async (sid: string) => {
    if (!renameValue.trim()) { setRenameTarget(null); return; }
    if (pendingSessionActions.current.has(sid)) return;
    pendingSessionActions.current.add(sid);
    const title = renameValue.trim();
    try {
      await useSessionsStore.getState().rename(sid, title);
      setRenameTarget(null);
    } catch (error) {
      toast.error(userError(error, t("topbar.renameFailed")));
    } finally {
      pendingSessionActions.current.delete(sid);
    }
  };

  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!menuTarget) return;

    const dismiss = (event: Event) => {
      if (!(event.target instanceof Element) || !event.target.closest('[data-session-actions-open="true"]')) {
        setMenuTarget(null);
        setDeleteTarget(null);
      }
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
    };
  }, [menuTarget]);

  const selectedRef = useRef<HTMLDivElement>(null);
  const highlightRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const list = listRef.current;
    const row = selectedRef.current;
    const highlight = highlightRef.current;
    if (!list || !row || !highlight) return;
    const place = () => {
      const rect = row.getBoundingClientRect();
      highlight.style.height = `${rect.height}px`;
      highlight.style.transform = `translateY(${rect.top - list.getBoundingClientRect().top}px)`;
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(list);
    observer.observe(row);
    return () => observer.disconnect();
  }, [activeSessionId, sessions, i18n.language, renameTarget]);

  // Local calendar boundaries also cover 23- and 25-hour days.
  const midnight = new Date();
  midnight.setHours(0, 0, 0, 0);
  const today = midnight.getTime();
  const yesterday = midnight.setDate(midnight.getDate() - 1);
  const week = midnight.setDate(midnight.getDate() - 6);
  const groups: Record<"today" | "yesterday" | "previous7Days" | "earlier", SessionItem[]> = {
    today: [], yesterday: [], previous7Days: [], earlier: [],
  };
  for (const session of sessions) {
    const date = sessionDate(session).getTime();
    const key = date >= today ? "today" : date >= yesterday ? "yesterday" : date >= week ? "previous7Days" : "earlier";
    groups[key].push(session);
  }
  return <div className="relative" ref={listRef}>
    {sessions.some(session => session.session_id === activeSessionId) &&
      <div ref={highlightRef} aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-0 rounded-lg bg-background shadow-[0_0_0_1px_hsl(var(--foreground)/0.05),0_1px_2px_hsl(var(--foreground)/0.05)] motion-safe:transition-transform motion-safe:duration-150" />}
    {(Object.keys(groups) as (keyof typeof groups)[]).map(key => groups[key].length > 0 &&
      <section key={key} aria-label={t(`shell.${key}`)}>
        <h3 className="px-3 pb-1 pt-3 text-[11px] font-medium text-muted-foreground">{t(`shell.${key}`)}</h3>
        {groups[key].map((s) => {
          const isActive = s.session_id === activeSessionId;
          const isDeleting = deleteTarget === s.session_id;
          const isRenaming = renameTarget === s.session_id;
          const displayTitle = sessionTitle(s.title, t("scheduled.listTitle")) || t("shell.untitled");
          const menuOpen = menuTarget === s.session_id;
          return (
            <div key={s.session_id} ref={isActive ? selectedRef : undefined} data-session-actions-open={menuOpen || undefined}
              onKeyDown={event => {
                if ((!isRenaming && !menuOpen) || event.key !== "Escape" ||
                    event.nativeEvent.isComposing || event.keyCode === 229) return;
                event.preventDefault();
                event.stopPropagation();
                const row = event.currentTarget;
                if (isRenaming) {
                  setRenameTarget(null);
                  queueMicrotask(() => row.querySelector<HTMLButtonElement>("button")?.focus({ preventScroll: true }));
                } else {
                  setMenuTarget(null);
                  setDeleteTarget(null);
                  row.querySelector<HTMLButtonElement>("button")?.focus({ preventScroll: true });
                }
              }}
              className="session-entry group relative flex min-h-8 flex-wrap items-center">
              {isRenaming ? (
                <input
                  autoFocus
                  value={renameValue}
                  onChange={(e) => setRenameValue(e.target.value)}
                  onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing && e.keyCode !== 229) renameSession(s.session_id); }}
                  onBlur={() => renameSession(s.session_id)}
                  aria-label={`${t('layout.rename')}: ${displayTitle}`}
                  className="flex-1 min-w-0 ps-3 pe-2 py-1.5 rounded-md text-xs [@media(hover:none)]:min-h-11 [@media(hover:none)]:text-base border border-primary bg-background outline-none focus:ring-2 focus:ring-primary/40"
                />
              ) : (
                <Link
                  to={`/agent?session=${encodeURIComponent(s.session_id)}`}
                  onClick={onNavigate}
                  aria-current={isActive ? "page" : undefined}
                  className={cn(
                    "block min-w-0 flex-1 rounded-lg py-1.5 ps-3 pe-2 text-[13px] transition-colors",
                    isActive
                      ? "font-medium text-foreground"
                      : "text-foreground/80 hover:bg-background/60 hover:text-foreground"
                  )}
                  title={displayTitle}
                >
                  <SessionRow session={s} streamingSessionId={streamingSessionId} title={displayTitle} />
                </Link>
              )}
              {!isRenaming && <>
                <div className={cn(
                  "session-actions absolute end-1 top-0 flex shrink-0 items-center rounded-md",
                  !menuOpen && "pointer-events-none opacity-0 group-hover:pointer-events-auto group-hover:opacity-100 group-focus-within:pointer-events-auto group-focus-within:opacity-100 [@media(hover:none)]:pointer-events-auto [@media(hover:none)]:opacity-100"
                )}>
                  <button type="button" aria-label={`${t("topbar.actions")} · ${displayTitle}`}
                    title={t("topbar.actions")} aria-expanded={menuOpen}
                    onClick={() => { setMenuTarget(menuOpen ? null : s.session_id); setDeleteTarget(null); }}
                    className="rounded-md p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground">
                    <Ellipsis className="h-4 w-4" />
                  </button>
                </div>
                {menuOpen && <div role="group" aria-label={displayTitle}
                  className="mb-2 mt-1 w-full basis-full rounded-lg border bg-background p-2 shadow-sm">
                  <p className="break-words px-1 pb-2 text-xs leading-relaxed text-foreground">{displayTitle}</p>
                  <div className="flex flex-wrap gap-1">
                    {isDeleting ? <>
                      <button type="button" title={t("layout.confirm")} aria-label={t("layout.confirm") + " · " + t("layout.delete")}
                        aria-description={displayTitle} onClick={() => deleteSession(s.session_id)}
                        className="min-h-11 rounded-md px-3 text-xs font-medium text-danger hover:bg-danger/10">{t("layout.delete")}</button>
                      <button type="button" title={t("layout.cancel")} onClick={() => setDeleteTarget(null)} className="min-h-11 rounded-md px-3 text-xs text-muted-foreground hover:bg-muted">{t("layout.cancel")}</button>
                    </> : <>
                      <button type="button" onClick={() => { setMenuTarget(null); setRenameTarget(s.session_id); setRenameValue(s.title ? displayTitle : ""); }}
                        className="flex min-h-11 items-center gap-2 rounded-md px-3 text-xs hover:bg-muted"><Pencil className="h-3.5 w-3.5" />{t("layout.rename")}</button>
                      <button type="button" disabled={streamingSessionId === s.session_id} onClick={() => void archiveSession(s.session_id)}
                        className="flex min-h-11 items-center gap-2 rounded-md px-3 text-xs hover:bg-muted disabled:opacity-50"><Archive className="h-3.5 w-3.5" />{t("projects.archive")}</button>
                      <button type="button" onClick={event => { event.currentTarget.focus({ preventScroll: true }); setDeleteTarget(s.session_id); }}
                        className="flex min-h-11 items-center gap-2 rounded-md px-3 text-xs text-danger hover:bg-danger/10"><Trash2 className="h-3.5 w-3.5" />{t("layout.delete")}</button>
                    </>}
                  </div>
                </div>}
              </>}
            </div>
          );
        })}
      </section>)}</div>;
});
