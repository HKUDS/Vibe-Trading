import { useEffect, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { MonitorSmartphone, Grid2X2, Info, Languages, Moon, PanelLeftClose, PanelLeftOpen, Search, SquarePen, Sun, X } from "lucide-react";
import { Link, useLocation } from "react-router";
import { useTranslation } from "react-i18next";
import { SUPPORTED_LANGUAGES } from "@/i18n";
import { useDarkMode } from "@/hooks/useDarkMode";
import { BrandMark } from "@/components/common/BrandMark";
import { FoldMark } from "@/components/ui/FoldMark";
import { isNavigationActive, NAVIGATION_ITEMS, type NavigationItem } from "./navigation";

interface Props {
  children?: ReactNode;
  help?: ReactNode;
  onClose?: () => void;
  expanded: boolean;
  drawerOpen: boolean;
  onToggleColumn: () => void;
  onSearch: () => void;
}

export function SidebarNavigation({ expanded, drawerOpen, onToggleColumn, onSearch, onClose, children, help }: Props) {
  const { t, i18n } = useTranslation();
  const { pathname } = useLocation();
  const { dark, toggle } = useDarkMode();
  const railPath = pathname.startsWith("/runs/") || pathname === "/compare" ? "/reports"
    : pathname === "/history-storage" ? "/settings" : pathname;
  const [hint, setHint] = useState<{ text:string; x:number; y:number; rtl:boolean }>();
  function explain(item: HTMLElement) {
    if (expanded && !item.closest("footer")) return;
    const box = item.getBoundingClientRect();
    const rtl = document.dir === "rtl";
    setHint({text:item.getAttribute("aria-label") ?? "", rtl,
      x:rtl ? window.innerWidth - box.left + 8 : box.right + 8,
      y:Math.max(24,Math.min(window.innerHeight-24,box.top+box.height/2))});
  }
  useEffect(()=>setHint(undefined),[expanded,pathname]);
  const link = ({ id, to, icon: Icon }: NavigationItem) => (
    <Link key={id} data-tool={id} to={to} className="rail-control" aria-label={t(id === "desk" ? "desk.title" : `layout.${id}`)}
      onMouseEnter={e => {explain(e.currentTarget);}} onMouseLeave={()=>{setHint(undefined);}}
      onFocus={e => {if(e.currentTarget.matches(":focus-visible")) explain(e.currentTarget);}}
      onBlur={()=>{setHint(undefined);}} onKeyDown={e=>{if(e.key==="Escape") setHint(undefined);}}
      aria-description={t(id === "desk" ? "desk.description" : `navigation.descriptions.${id}`)}
      title={hint?.text !== t(id === "desk" ? "desk.title" : `layout.${id}`) ? `${t(id === "desk" ? "desk.title" : `layout.${id}`)} — ${t(id === "desk" ? "desk.description" : `navigation.descriptions.${id}`)}` : undefined}
      aria-current={isNavigationActive(to, railPath) ? "page" : undefined}>
      <Icon aria-hidden="true" />
      <span className="rail-name">{t(id === "desk" ? "desk.title" : `layout.${id}`)}</span>
    </Link>
  );
  const toggleLabel = t(expanded ? "layout.collapse" : "layout.expand");
  const primary = NAVIGATION_ITEMS.filter(item => ["projects", "news", "portfolio", "scheduled"].includes(item.id));
  const extra = NAVIGATION_ITEMS.filter(item => !primary.includes(item) && item.id !== "settings");
  const [showFeatures, setShowFeatures] = useState(false);
  const inFeatures = extra.some(item => isNavigationActive(item.to, railPath));
  useEffect(() => { if (inFeatures && pathname !== "/" && pathname !== "/agent") setShowFeatures(true); }, [inFeatures, pathname]);
  return <nav aria-label={t("layout.mainNavigation")} className="feature-rail desktop-sidebar"
    data-expanded={expanded} data-drawer={drawerOpen} onScrollCapture={()=>setHint(undefined)}>
    {hint && createPortal(<div aria-hidden className="rail-hint" style={{top:hint.y, [hint.rtl?"right":"left"]:hint.x}}>{hint.text}</div>,document.body)}
    <header>
      {expanded && <Link to="/" aria-label="Vibe-Trading" className="sidebar-brand flex items-center gap-2 text-sm font-semibold">
        <BrandMark className="size-5" />Vibe-Trading
      </Link>}
      {drawerOpen ? <button type="button" aria-label={t("shell.close")} onClick={onClose} className="rail-control"><X /></button>
        : <button type="button" onClick={onToggleColumn} className="rail-control"
          aria-expanded={expanded} aria-controls={expanded ? "sidebar-sessions" : undefined}
          aria-label={toggleLabel} title={toggleLabel + " (⌘B / Ctrl+B)"} aria-keyshortcuts="Meta+B Control+B">
          {expanded ? <PanelLeftClose /> : <PanelLeftOpen />}
        </button>}
    </header>
    <div className="rail-actions">
      <Link to="/agent" className="rail-control new-chat-pill" title={t("layout.newChat")} aria-label={t("layout.newChat")}>
        <SquarePen />{expanded && <span className="rail-name">{t("layout.newChat")}</span>}
      </Link>
      <button type="button" onClick={onSearch} className="rail-control" aria-label={t("shell.palette")}
        title={t("shell.palette") + " (⌘K / Ctrl+K)"} aria-keyshortcuts="Meta+K Control+K"><Search /></button>
    </div>
    <div className="rail-body sidebar-scroll">
      <div className="rail-links" role="group" aria-label={t("layout.mainNavigation")}>
        {primary.map(link)}
        {window.vibeDesktop?.devices && <button className="rail-control" type="button" title={t("layout.devices")}
          aria-label={t("layout.devices")} onClick={() => void window.vibeDesktop?.devices?.()}>
          <MonitorSmartphone aria-hidden /><span className="rail-name">{t("layout.devices")}</span>
        </button>}
      </div>
      {expanded && <button type="button" className="rail-group sidebar-browse" aria-controls="rail-features"
        aria-expanded={showFeatures} onClick={() => setShowFeatures(!showFeatures)}>
        <Grid2X2 aria-hidden="true" />{t("navigation.menu")}
        <FoldMark className="ms-auto" />
      </button>}
      <div id="rail-features" className="rail-links sidebar-features" hidden={expanded && !showFeatures}>{extra.map(link)}</div>
      {children}
    </div>
    <footer>
      {NAVIGATION_ITEMS.filter(item => item.id === "settings").map(link)}
      <label className="rail-control relative focus-within:ring-2 focus-within:ring-primary/40" title={t("layout.language")}>
        <Languages aria-hidden="true" />
        <select aria-label={t("layout.language")} value={i18n.resolvedLanguage || i18n.language}
          onChange={event => { void i18n.changeLanguage(event.target.value).catch(console.error); }}
          className="absolute inset-0 w-full cursor-pointer opacity-0">
          {SUPPORTED_LANGUAGES.map(lang => <option key={lang.code} value={lang.code}>{lang.label}</option>)}
        </select>
      </label>
      <button type="button" onClick={toggle} className="rail-control" title={t(dark ? "layout.light" : "layout.dark")}>
        {dark ? <Sun /> : <Moon />}
      </button>
      <Link to="/about" className="rail-control" title={t("layout.about")} aria-label={t("layout.about")}><Info aria-hidden="true" /></Link>
      {help}
    </footer>
  </nav>;
}

export function PhonePreferences() {
  const { t, i18n } = useTranslation();
  const { dark, toggle } = useDarkMode();
  return <>
    <Link to="/about" className="me-auto">{t("layout.about")}</Link>
    <button type="button" onClick={toggle} aria-label={t(dark ? "layout.light" : "layout.dark")}>
      {dark ? <Sun size={18} /> : <Moon size={18} />}
    </button>
    <label className="relative p-3">
      <Languages size={18} />
      <select className="absolute inset-0 w-full opacity-0" aria-label={t("layout.language")} value={i18n.language}
        onChange={event => void i18n.changeLanguage(event.target.value)}>
        {SUPPORTED_LANGUAGES.map(lang => <option key={lang.code} value={lang.code}>{lang.label}</option>)}
      </select>
    </label>
  </>;
}
