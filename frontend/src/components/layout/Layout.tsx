import { MobileHeader, useMobileLayout } from "./MobileHeader";
import { useSSE } from "@/hooks/useSSE";
import { desktopLayout as inDesktop } from "@/lib/desktopLayout";
import type { ReadingPosition } from "@/components/chat/reading";
import "./desktop.css";
import { sessionTitle } from "@/lib/presentation/sessionTitle";
import { NewsPlayer } from "@/components/chat/NewsPlayer";
import "./sidebar.css";
import { userError } from "@/lib/presentation/errors";
import { ComposerDrafts } from "@/components/chat/ComposerDrafts";
import { useOverlayPresence } from "@/hooks/useOverlayPresence";
import { useTranslation } from "react-i18next";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, Outlet, useLocation, useSearchParams, useNavigate } from "react-router";
import { Menu } from "lucide-react";
import { cn } from "@/lib/utils";
import { safeGet, safeSet } from "@/lib/storage";
import { useAgentStore } from "@/stores/agent";
import { useSessionsStore } from "@/stores/sessions";
import { ConnectionBanner } from "@/components/layout/ConnectionBanner";
import { CommandPalette } from "@/components/command/CommandPalette";
import { useDialogFocus } from "@/components/command/useDialogFocus";
import { SessionList } from "./SessionList";
import { SessionSearch } from "./SessionSearch";
import { SidebarNavigation, PhonePreferences } from "./SidebarNavigation";
import { PageHelp } from "./PageHelp";
import { isNavigationActive, NAVIGATION_ITEMS } from "./navigation";

export function Layout() {
  const { t } = useTranslation();
  const shellRef = useRef<HTMLDivElement>(null);
  const reading = useRef<ReadingPosition | null>(null);
  const mobile = useMobileLayout(shellRef);
  const { pathname, search, hash } = useLocation();
  const activeItem = NAVIGATION_ITEMS.find((entry) => isNavigationActive(entry.to, pathname));
  const pageTitle = activeItem ? t(activeItem.id === "desk" ? "desk.title" : `layout.${activeItem.id}`)
    : pathname.startsWith("/runs/") ? t("layout.reports")
    : pathname === "/compare" ? t("compare.title")
    : pathname === "/history-storage" ? t("history.title")
    : pathname === "/about" ? t("layout.about")
    : "Vibe-Trading";
  const navigate = useNavigate();
  useEffect(() => {
    if (/^#\/settings(?:\?|$)/.test(hash)) navigate(hash.slice(1), { replace: true });
  }, [hash, navigate]);
  const [searchParams] = useSearchParams();
  const sessions = useSessionsStore(s => s.sessions);
  const sessionsPhase = useSessionsStore(s => s.phase);
  const sessionsError = useSessionsStore(s => s.error);
  const refreshSessions = useSessionsStore(s => s.refresh);
  const sessionsLoading = sessionsPhase !== "settled";
  const sseStatus = useAgentStore(s => s.sseStatus);
  const sseRetryAttempt = useAgentStore(s => s.sseRetryAttempt);
  const [desktopLayout, setDesktopLayout] = useState(() => window.matchMedia("(min-width: 768px)").matches);
  const [desktopCollapsed, setCollapsed] = useState(() => safeGet("qa-sidebar") === "collapsed");
  const [drawerOpen, setDrawerOpen] = useState(false);
  // Remember focus before React makes the underlying pane inert. Drawer → palette
  // is one overlay visit and must return to the original, still visible trigger.
  const opener = useRef<HTMLElement | null>(null);
  const rememberFocus = useCallback(() => {
    if (!opener.current && document.activeElement instanceof HTMLElement) opener.current = document.activeElement;
  }, []);
  const closeDrawer = useCallback(() => setDrawerOpen(false), []);
  const openDrawer = useCallback(() => {
    rememberFocus();
    setDrawerOpen(true);
  }, [rememberFocus]);
  const [paletteOpen, setPaletteOpen] = useState(false);
  useEffect(() => {
    if (drawerOpen || paletteOpen) return;
    if (opener.current?.isConnected) opener.current.focus({ preventScroll: true });
    opener.current = null;
  }, [drawerOpen, paletteOpen]);
  const sidebarRef = useRef<HTMLElement>(null);
  const drawerPresent = useOverlayPresence(drawerOpen, sidebarRef);
  const columnOpen = drawerPresent || !desktopCollapsed;
  useDialogFocus(drawerOpen, sidebarRef, () => setDrawerOpen(false));
  useEffect(() => { setDrawerOpen(false); }, [pathname, search]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey || event.defaultPrevented || event.isComposing) return;
      if (!drawerOpen && !paletteOpen && document.querySelector('[aria-modal="true"]:not([inert], [inert] *)')) return;
      if (event.key.toLowerCase() === "b" && !drawerOpen && !paletteOpen
        && !window.matchMedia("(max-width: 767px)").matches) {
        event.preventDefault();
        if (!event.repeat) setCollapsed(value => !value);
      }
      if (event.key.toLowerCase() === "k") {
        event.preventDefault(); rememberFocus(); setDrawerOpen(false); setPaletteOpen(open => !open);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [drawerOpen, paletteOpen, rememberFocus]);
  const activeSessionId = searchParams.get("session");
  const streamingSessionId = useAgentStore(s => s.streamingSessionId);

  const previousStreaming = useRef(streamingSessionId);
  useEffect(() => {
    if (previousStreaming.current && previousStreaming.current !== streamingSessionId) void refreshSessions();
    previousStreaming.current = streamingSessionId;
  }, [streamingSessionId, refreshSessions]);

  useEffect(() => {
    const desktop = window.matchMedia("(min-width: 768px)");
    const closeOnDesktop = () => {
      setDesktopLayout(desktop.matches);
      if (desktop.matches) setDrawerOpen(false);
    };
    desktop.addEventListener("change", closeOnDesktop);
    return () => desktop.removeEventListener("change", closeOnDesktop);
  }, []);

  useEffect(() => {
    safeSet("qa-sidebar", desktopCollapsed ? "collapsed" : "expanded");
  }, [desktopCollapsed]);

  useEffect(() => {
    const syncSidebarPreference = (event: StorageEvent) => {
      if (event.key !== null && event.key !== "qa-sidebar") return;
      setCollapsed(safeGet("qa-sidebar") === "collapsed");
    };
    window.addEventListener("storage", syncSidebarPreference);
    return () => window.removeEventListener("storage", syncSidebarPreference);
  }, []);

  const loadSessions = useCallback(() => { void refreshSessions(); }, [refreshSessions]);

  const isAgentPage = pathname === "/" || pathname.startsWith("/agent");
  const openChatId = useAgentStore(s => s.sessionId);
  const returnId = isAgentPage ? activeSessionId : openChatId;
  const resumeChat = returnId && (isAgentPage || sessions.some(s => s.session_id === returnId))
    ? `/agent?session=${encodeURIComponent(returnId)}` : "/agent";
  const listedTitle = isAgentPage && activeSessionId
    ? sessions.find(session => session.session_id === activeSessionId)?.title : null;
  const browserTitle = sessionTitle(listedTitle, t("scheduled.listTitle")) || (isAgentPage && !activeSessionId ? t("layout.newChat") : pageTitle);
  useEffect(() => {
    const apply = () => {
      if (!(document.hidden && document.title.startsWith("● ")))
        document.title = `${browserTitle} · Vibe-Trading`;
    };
    apply();
    // The chat restores a completion notification on this same event. The
    // microtask ensures a newly visited route wins over its saved old title.
    const visible = () => { if (!document.hidden) queueMicrotask(apply); };
    document.addEventListener("visibilitychange", visible);
    return () => document.removeEventListener("visibilitychange", visible);
  }, [browserTitle]);
  // The local list stream always invalidates after installing its listener.
  // Use that first snapshot instead of racing it with another full disk scan.
  const initialStream = useRef(Boolean(window.vibeDesktop?.onAvailability
    && typeof EventSource !== "undefined" && !document.hidden));
  useEffect(() => {
    let disposed = false;
    void window.vibeDesktop?.initialHistory?.().then(rows => {
      if (!disposed && rows) useSessionsStore.getState().preview(rows);
    }).catch(() => { /* The regular HTTP refresh still runs. */ });
    return () => { disposed = true; };
  }, []);
  const previousRoute = useRef<{ isAgentPage: boolean; sessionId: string | null } | null>(null);
  useEffect(() => {
    const previous = previousRoute.current;
    previousRoute.current = { isAgentPage, sessionId: activeSessionId };
    if (!previous && initialStream.current) return;
    // The initial list also covers a direct link to a session. Later route
    // changes fetch only for a different page or an unlisted session.
    if (previous?.isAgentPage !== isAgentPage || (
      activeSessionId && previous?.sessionId !== activeSessionId
      && !useSessionsStore.getState().has(activeSessionId)
    )) {
      loadSessions();
    }
  }, [isAgentPage, activeSessionId, loadSessions]);

  useEffect(() => {
    // On mobile the page can be restored without a focus event. Coalesce
    // visibility + focus + online when the browser sends them together.
    let pending = false;
    const resume = () => {
      if (document.hidden || pending) return;
      pending = true;
      loadSessions();
      queueMicrotask(() => { pending = false; });
    };
    window.addEventListener("focus", resume);
    window.addEventListener("online", resume);
    document.addEventListener("visibilitychange", resume);
    return () => {
      window.removeEventListener("focus", resume);
      window.removeEventListener("online", resume);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [loadSessions]);

  // The session stream only covers the open thread. Listen for list changes
  // separately, using the same ticket refresh and reconnect logic.
  const { connect: watchList, disconnect: unwatchList } = useSSE();
  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    let pending: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;
    const refresh = async (attempt = 0) => {
      pending = undefined;
      if (document.hidden || disposed) return;
      await refreshSessions();
      // The notification contains no snapshot. If that read timed out,
      // retry just the read without waiting for someone to edit again.
      const { phase, error } = useSessionsStore.getState();
      if (error && phase === "settled" && !disposed && !document.hidden && pending === undefined && attempt < 2) {
        pending = setTimeout(() => void refresh(attempt + 1), 1500 * (attempt + 1));
      }
    };
    let fallback: ReturnType<typeof setTimeout> | undefined;
    const initialRead = () => {
      if (!initialStream.current) return;
      initialStream.current = false;
      clearTimeout(fallback);
      void refresh();
    };
    // Keep history usable if the event stream is unavailable. Start the
    // timeout only once the local API is available, including after a retry.
    const unsubscribe = initialStream.current && window.vibeDesktop?.onAvailability?.(online => {
      clearTimeout(fallback);
      if (online && initialStream.current) fallback = setTimeout(initialRead, 1000);
    });
    const invalidate = () => {
      if (initialStream.current) return initialRead();
      if (pending !== undefined || document.hidden) return;
      pending = setTimeout(() => void refresh(), 150);
    };
    const subscribe = () => {
      if (document.hidden) unwatchList();
      else watchList("/sessions/list/changes", { "sessions.changed": invalidate });
    };
    subscribe();
    document.addEventListener("visibilitychange", subscribe);
    return () => {
      disposed = true;
      if (unsubscribe) unsubscribe();
      clearTimeout(fallback);
      clearTimeout(pending);
      document.removeEventListener("visibilitychange", subscribe);
      unwatchList();
    };
  }, [watchList, unwatchList, refreshSessions]);

  return (
    <div ref={shellRef} data-inset={window.vibeDesktop?.insetWindowControls || undefined}
      className={cn("app-shell flex bg-background", mobile ? "phone-shell" : "h-dvh", inDesktop() && "desktop-shell")}>
      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />
      {drawerPresent && <div inert={!drawerOpen} className="overlay-shade fixed inset-0 z-40 bg-scrim/30" onClick={() => setDrawerOpen(false)} />}
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:start-4 focus:top-4 focus:z-[70] focus:rounded-md focus:bg-background focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-foreground focus:shadow-lg focus:outline-none focus:ring-2 focus:ring-primary/40"
      >
        {t('layout.skipToMain', { defaultValue: 'Skip to main content' })}
      </a>
      {/* Sidebar */}
      {mobile ? <MobileHeader resumeChat={resumeChat} title={listedTitle ?? undefined} refresh={loadSessions}
        historyList={<div className="flex-1 overflow-y-auto">
          <SessionSearch onNavigate={closeDrawer} />
          <SessionList sessions={sessions} activeSessionId={activeSessionId} streamingSessionId={streamingSessionId} onNavigate={closeDrawer} />
        </div>}
        footer={<PhonePreferences />}
      /> : <aside
        ref={sidebarRef}
        onClick={event => { if ((event.target as HTMLElement).closest("a[href]")) setDrawerOpen(false); }}
        role={drawerOpen ? "dialog" : undefined}
        aria-modal={drawerOpen || undefined}
        inert={paletteOpen || (drawerPresent && !drawerOpen) || undefined}
        id="shell-sidebar"
        aria-label={t('layout.sidebar', { defaultValue: 'Vibe-Trading sidebar' })}
        className={cn(
          "flex shrink-0 border-e border-border/60 bg-sidebar",
          drawerPresent ? "overlay-drawer liquid-glass-modal fixed inset-y-0 start-0 z-50 w-[min(21rem,calc(100vw-1.5rem))] flex-col" : "max-md:hidden"
        )}
      >
        <SidebarNavigation help={desktopLayout && <PageHelp rail />} expanded={columnOpen} drawerOpen={drawerPresent}
          onClose={() => setDrawerOpen(false)}
          onToggleColumn={() => setCollapsed(value => !value)}
          onSearch={() => { rememberFocus(); setDrawerOpen(false); setPaletteOpen(true); }}>
        {columnOpen && <section id="sidebar-sessions" data-phase={sessionsPhase} aria-label={t("layout.sessions")}>
          <p className="sidebar-history-label">{t("layout.sessions")}</p>
          <div className="px-1">
            <SessionSearch onNavigate={closeDrawer} />
          </div>
          <div className="mt-1 pb-3">
            {sessionsPhase === "initial" ? (
              <div className="space-y-1.5 px-2 py-1" aria-busy="true">
                {[1, 2, 3].map(i => <div key={i} className="h-7 rounded-md bg-muted/50 motion-safe:animate-pulse" />)}
              </div>
            ) : sessionsError && drawerOpen ? (
              <button onClick={loadSessions} disabled={sessionsLoading} className="p-2 text-xs underline">
                {t("layout.sessionsLoadFailed")} · {t("connection.retry")}
              </button>
            ) : !sessionsError && sessions.length === 0 ? (
              <p className="px-3 py-2 text-xs text-muted-foreground">{t("layout.noSessions")}</p>
            ) : null}
            <SessionList sessions={sessions} activeSessionId={isAgentPage ? activeSessionId : null}
              streamingSessionId={streamingSessionId} onNavigate={closeDrawer} />
          </div>
        </section>}
        </SidebarNavigation>
      </aside>}

      {/* Main */}
      <div className="relative min-h-0 min-w-0 flex-1 flex flex-col overflow-clip" inert={drawerOpen || paletteOpen ? true : undefined}>
        {!mobile && <header className="flex h-12 shrink-0 items-center gap-1 border-b border-border/60 bg-background px-1.5 md:hidden">
          <button type="button" aria-label={t("shell.openNavigation")} aria-expanded={drawerOpen} aria-controls="shell-sidebar" onClick={openDrawer} className="rounded-md p-3 hover:bg-muted"><Menu className="h-4 w-4" /></button>
          <span className="truncate text-sm font-medium">{pageTitle}</span>
          {!desktopLayout && <PageHelp />}
        </header>}
        {sessionsError ? (
          <div role="alert" className="flex flex-wrap items-center gap-2 border-b border-warning/30 bg-warning/10 px-4 py-2 text-xs">
            <span className="font-medium">{t("layout.sessionsLoadFailed")}</span>
            <span className="text-muted-foreground">{userError(sessionsError, "")}</span>
            <button type="button" onClick={loadSessions} disabled={sessionsLoading} className="ms-auto rounded-md border px-2 py-1 disabled:opacity-50">
              {sessionsLoading ? t("settings.loading") : t("connection.retry")}
            </button>
            <Link to="/settings" className="text-primary underline">{t("layout.settings")}</Link>
          </div>
        ) : <ConnectionBanner status={sseStatus} retryAttempt={sseRetryAttempt} />}
        <main id="main" data-phone-page={mobile && !isAgentPage ? pathname.split("/")[1] : undefined} className="flex-1 min-h-0 overflow-auto"
          style={{ "--empty-date": JSON.stringify(t("reports.chooseDate")) } as React.CSSProperties}>
            <ComposerDrafts><Outlet context={reading} /></ComposerDrafts>
        </main>
        <NewsPlayer/>
      </div>
    </div>
  );
}
