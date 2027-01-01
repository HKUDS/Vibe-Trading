import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { FileText, History, LayoutGrid, MessageCircle, SquarePen, WalletCards, X } from "lucide-react";
import { Link, useLocation } from "react-router";
import { useTranslation } from "react-i18next";
import { PageHelp } from "./PageHelp";
import { NAVIGATION_ITEMS } from "./navigation";
import { usePhoneLayout } from "@/hooks/usePhoneLayout";
import { isNavigationActive } from "./navigation";
import "./mobile.css";

export function useMobileLayout(shell: RefObject<HTMLDivElement | null>) {
  const mobile = usePhoneLayout();
  useLayoutEffect(() => {
    const viewport = window.visualViewport;
    const node = shell.current;
    if (!mobile || !viewport || !node) return;
    // iOS pans the visual viewport to the focused field without resizing
    // the layout viewport. Follow the keyboard, but leave pinch zoom alone.
    const sync = () => {
      if (viewport.scale !== 1) return;
      node.style.setProperty("--phone-height", viewport.height + "px");
      node.style.setProperty("--phone-top", viewport.offsetTop + "px");
      node.toggleAttribute("data-keyboard", window.innerHeight - viewport.height > 110);
    };
    sync();
    viewport.addEventListener("resize", sync);
    viewport.addEventListener("scroll", sync);
    return () => {
      viewport.removeEventListener("resize", sync);
      viewport.removeEventListener("scroll", sync);
      node.style.removeProperty("--phone-height");
      node.style.removeProperty("--phone-top");
      node.removeAttribute("data-keyboard");
    };
  }, [mobile, shell]);
  return mobile;
}

type Panel = "menu" | "sessions";

const tabs = [
  { path: "/", label: "mobile.chat", icon: MessageCircle },
  { path: "/reports", label: "layout.reports", icon: FileText },
  { path: "/portfolio", label: "mobile.portfolio", icon: WalletCards },
] as const;

export function MobileHeader({ title, resumeChat, historyList, refresh, footer }: {
  title?: string;
  resumeChat: string;
  historyList: ReactNode;
  refresh: () => void;
  footer: ReactNode;
}) {
  const { t } = useTranslation();
  const location = useLocation();
  const activePage = location.pathname.startsWith("/runs/") || location.pathname === "/compare"
    ? "/reports" : location.pathname;
  const [panel, setPanel] = useState<Panel | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);

  useEffect(() => { setPanel(null); }, [location.key]);
  useLayoutEffect(() => {
    const node = dialog.current;
    if (!panel || !node) return;
    node.showModal();
    return () => node.close();
  }, [panel]);

  return (
    <>
      <header className="flex h-[52px] shrink-0 items-center gap-1 ps-5 pe-2">
        <span className="flex-1 truncate text-base font-semibold tracking-tight">
          <bdi>{title || "Vibe-Trading"}</bdi>
        </span>
        <PageHelp />
        <button type="button" aria-label={t("layout.sessions")} aria-haspopup="dialog"
          aria-expanded={panel === "sessions"} onClick={() => { setPanel("sessions"); refresh(); }}>
          <History size={21} />
        </button>
        <Link to="/agent" aria-label={t("layout.newChat")}>
          <SquarePen size={20} />
        </Link>
      </header>
      <nav className="phone-tabs" aria-label={t("layout.mainNavigation")}>
        {tabs.map(({path, label, icon: Icon}) => (
          <Link key={path} to={path === "/" ? resumeChat : path}
            aria-current={isNavigationActive(path, activePage) ? "page" : undefined}>
            <Icon aria-hidden="true" />
            <span>{t(label)}</span>
          </Link>
        ))}
        <button type="button" aria-label={t("navigation.menu")} aria-haspopup="dialog"
          aria-expanded={panel === "menu"} onClick={() => setPanel("menu")}
          data-current={!tabs.some(tab => isNavigationActive(tab.path, activePage)) || undefined}>
          <LayoutGrid aria-hidden="true" />
          <span>{t("mobile.more")}</span>
        </button>
      </nav>
      {panel && (
        <dialog ref={dialog} aria-labelledby="mobile-panel-heading" data-panel={panel} className="phone-panel bg-card text-foreground"
          onCancel={() => setPanel(null)}
          onClick={event => { if (event.target === event.currentTarget) setPanel(null); }}>
          <div className="flex h-full min-h-0 flex-col">
            <div className="mb-2 flex shrink-0 items-center justify-between border-b border-border/60 py-1 ps-4 pe-1">
              <h2 className="text-base font-semibold" id="mobile-panel-heading">
                {t(panel === "menu" ? "navigation.menu" : "layout.sessions")}
              </h2>
              <button type="button" aria-label={t("navigation.close")} onClick={() => setPanel(null)}>
                <X size={20} />
              </button>
            </div>
            {panel === "menu" ? (
              <>
                <nav aria-label={t("layout.mainNavigation")} className="flex-1 space-y-3 overflow-y-auto overscroll-contain px-2 pb-2">
                  {NAVIGATION_ITEMS.map(({id, to, icon: Icon}) => (
                    <Link key={to} to={to === "/" ? resumeChat : to} onClick={() => setPanel(null)}
                      className="flex min-h-11 items-center gap-3 px-3" aria-current={isNavigationActive(to, activePage) ? "page" : undefined}>
                      <Icon className="size-5" />{t(id === "desk" ? "desk.title" : `layout.${id}`)}
                    </Link>
                  ))}
                </nav>
                <footer className="flex shrink-0 items-center border-t border-border/60 px-3 py-1 text-sm text-muted-foreground">
                  {footer}
                </footer>
              </>
            ) : historyList}
          </div>
        </dialog>
      )}
    </>
  );
}
