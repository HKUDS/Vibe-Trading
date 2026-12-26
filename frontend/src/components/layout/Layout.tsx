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
import { SidebarNavigation } from "./SidebarNavigation";
import { PageHelp } from "./PageHelp";
import { isNavigationActive, NAVIGATION_ITEMS } from "./navigation";

export function Layout() {
  const { t } = useTranslation();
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
  const previousRoute = useRef<{ isAgentPage: boolean; sessionId: string | null } | null>(null);
  useEffect(() => {
    const previous = previousRoute.current;
    previousRoute.current = { isAgentPage, sessionId: activeSessionId };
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
    window.addEventListener("focus", loadSessions);
    return () => window.removeEventListener("focus", loadSessions);
  }, [loadSessions]);

  return (
    <div className="app-shell flex h-dvh bg-background">
      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />
      {drawerPresent && <div inert={!drawerOpen} className="overlay-shade fixed inset-0 z-40 bg-scrim/30" onClick={() => setDrawerOpen(false)} />}
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:start-4 focus:top-4 focus:z-[70] focus:rounded-md focus:bg-background focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-foreground focus:shadow-lg focus:outline-none focus:ring-2 focus:ring-primary/40"
      >
        {t('layout.skipToMain', { defaultValue: 'Skip to main content' })}
      </a>
      {/* Sidebar */}
      <aside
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
        {columnOpen && <section id="sidebar-sessions" aria-label={t("layout.sessions")}>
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
      </aside>

      {/* Main */}
      <div className="relative min-h-0 min-w-0 flex-1 flex flex-col overflow-clip" inert={drawerOpen || paletteOpen ? true : undefined}>
        <header className="flex h-12 shrink-0 items-center gap-1 border-b border-border/60 bg-background px-1.5 md:hidden">
          <button type="button" aria-label={t("shell.openNavigation")} aria-expanded={drawerOpen} aria-controls="shell-sidebar" onClick={openDrawer} className="rounded-md p-3 hover:bg-muted"><Menu className="h-4 w-4" /></button>
          <span className="truncate text-sm font-medium">{pageTitle}</span>
          {!desktopLayout && <PageHelp />}
        </header>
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
        <main id="main" className="flex-1 min-h-0 overflow-auto"
          style={{ "--empty-date": JSON.stringify(t("reports.chooseDate")) } as React.CSSProperties}>
            <ComposerDrafts><Outlet /></ComposerDrafts>
        </main>
        <NewsPlayer/>
      </div>
    </div>
  );
}
