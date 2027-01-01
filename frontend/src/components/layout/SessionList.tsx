import { sessionTitle } from "@/lib/presentation/sessionTitle";
import { userError } from "@/lib/presentation/errors";
import { memo, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { Archive, Pin, PinOff, Pencil } from "lucide-react";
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
  const [renameTarget, setRenameTarget] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");

  const changePlacement = async (sid: string, action: "pin" | "unpin" | "archive") => {
    if (pendingSessionActions.current.has(sid)) return;
    pendingSessionActions.current.add(sid);
    try {
      const store = useSessionsStore.getState();
      if (action === "archive") {
        await store.archive(sid, true);
        toast.success(t("settings.chatArchived"));
      } else {
        await store.pin(sid, action === "pin");
      }
    } catch {
      toast.error(t(action === "archive" ? "settings.archiveError" : "shell.pinError"));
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
  const groups: Record<"pinned" | "today" | "yesterday" | "previous7Days" | "earlier", SessionItem[]> = {
    pinned: [], today: [], yesterday: [], previous7Days: [], earlier: [],
  };
  for (const session of sessions) {
    const date = sessionDate(session).getTime();
    const key = session.pinned_at ? "pinned" : date >= today ? "today" : date >= yesterday ? "yesterday" : date >= week ? "previous7Days" : "earlier";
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
          const pinned = !!s.pinned_at;
          const pinLabel = t(pinned ? "shell.unpin" : "shell.pin");
          const isRenaming = renameTarget === s.session_id;
          const displayTitle = sessionTitle(s.title, t("scheduled.listTitle")) || t("shell.untitled");
          const startRename = () => {
            setRenameTarget(s.session_id);
            setRenameValue(s.title ? displayTitle : "");
          };
          return (
            <div key={s.session_id} ref={isActive ? selectedRef : undefined}
              onKeyDown={event => {
                if (event.nativeEvent.isComposing || event.keyCode === 229) return;
                if (isRenaming && event.key === "Escape") {
                  event.preventDefault();
                  event.stopPropagation();
                  const row = event.currentTarget;
                  setRenameTarget(null);
                  queueMicrotask(() => row.querySelector("a")?.focus({ preventScroll: true }));
                } else if (!isRenaming && event.key === "F2") {
                  event.preventDefault();
                  startRename();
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
                  aria-keyshortcuts="F2"
                  onContextMenu={event => { event.preventDefault(); startRename(); }}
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
              {!isRenaming && <div className="session-actions">
                <button type="button" title={t("layout.rename")} aria-label={t("layout.rename")}
                  aria-description={displayTitle} className="touch-rename" onClick={startRename}>
                  <Pencil aria-hidden />
                </button>
                <button type="button" title={pinLabel} aria-label={pinLabel} aria-description={displayTitle}
                  disabled={streamingSessionId === s.session_id}
                  onClick={() => void changePlacement(s.session_id, pinned ? "unpin" : "pin")}>
                  {pinned ? <PinOff aria-hidden /> : <Pin aria-hidden />}
                </button>
                <button type="button" title={t("projects.archive")} aria-label={t("projects.archive")}
                  aria-description={displayTitle} disabled={streamingSessionId === s.session_id}
                  onClick={() => void changePlacement(s.session_id, "archive")}>
                  <Archive aria-hidden />
                </button>
              </div>}
            </div>
          );
        })}
      </section>)}</div>;
});
