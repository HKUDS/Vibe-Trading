import { sessionTitle } from "@/lib/presentation/sessionTitle";
import { useContentHeight } from "@/hooks/useContentHeight";
import { useOverlayPresence } from "@/hooks/useOverlayPresence";
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router";
import { Search, X, Info, Archive, Delete, SquarePen, MessageSquare, CornerDownLeft } from "lucide-react";
import { useTranslation } from "react-i18next";
import { SessionRow } from "@/components/layout/SessionRow";
import { useAgentStore } from "@/stores/agent";
import { NAVIGATION_ITEMS } from "@/components/layout/navigation";
import { useDialogFocus } from "./useDialogFocus";
import { useSessionSearch } from "./useSessionSearch";

export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const shade = useRef<HTMLDivElement>(null);
  const present = useOverlayPresence(open, shade);
  return present ? createPortal(
    <div ref={shade} inert={!open} aria-hidden={!open}
      className="overlay-shade fixed inset-0 z-[80] bg-scrim/30 p-3 pt-[10dvh]"
      onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
      <Palette open={open} onClose={onClose} />
    </div>, document.body,
  ) : null;
}

function Palette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const content = useContentHeight(true);
  const panel = useRef<HTMLDivElement>(null);
  useDialogFocus(open, panel, onClose);
  const streamingSessionId = useAgentStore(state => state.streamingSessionId);
  const { results: matches, failed, loading } = useSessionSearch(query);
  const term = query.trim().toLocaleLowerCase();
  const pages = [
    { id: "new", icon: SquarePen, label: t("layout.newChat"), to: "/agent" },
    ...NAVIGATION_ITEMS.map(item => ({ id: item.to, icon: item.icon, label: t(item.id === "desk" ? "desk.title" : `layout.${item.id}`), to: item.to })),
    { id: "about", icon: Info, label: t("layout.about"), to: "/about" },
  ].filter(page => page.label.toLocaleLowerCase().includes(term) ||
    (page.to === "/news" && t("desk.modes.news").toLocaleLowerCase().includes(term)) ||
    (term.length > 1 && page.to.slice(1).includes(term)));
  const settingsTitle = t("settings.title");
  const settings = [
    { id: "storage", icon: Archive, label: t("history.title"), to: "/history-storage" },
  ].filter(command => command.label.toLocaleLowerCase().includes(term));
  const untitled = t("shell.untitled");
  const sessions = useMemo(() => matches.map(session => ({
    icon: MessageSquare, id: `session-${session.session_id}`,
    label: <SessionRow session={session} title={sessionTitle(session.title, t("scheduled.listTitle")) || untitled} streamingSessionId={streamingSessionId} />,
    to: `/agent?session=${encodeURIComponent(session.session_id)}`,
  })), [matches, streamingSessionId, untitled, t]);
  const count = pages.length + settings.length + sessions.length;
  const groups = [
    { name: t("layout.mainNavigation"), rows: pages, offset: 0 },
    { name: settingsTitle, rows: settings, offset: pages.length },
    { name: t("layout.sessions"), rows: sessions, offset: pages.length + settings.length },
  ];
  const selected = Math.min(active, Math.max(0, count - 1));
  useEffect(() => { panel.current?.querySelector('[aria-selected="true"]')?.scrollIntoView?.({ block: "nearest" }); }, [selected, query]);
  const choose = (to: string) => { onClose(); navigate(to); };
  return (
    <div ref={panel} role="dialog" aria-modal="true" aria-label={t("shell.palette")} className="overlay-sheet mx-auto flex max-h-[75dvh] w-full max-w-xl flex-col liquid-glass-modal command-panel overflow-hidden rounded-2xl">
      <div className="flex items-center gap-3 border-b px-4 py-2 focus-within:border-primary/40">
        <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        <input ref={input} role="combobox" aria-label={t("shell.paletteSearch")} aria-expanded="true" aria-autocomplete="list" aria-controls="shell-command-results"
          aria-activedescendant={count ? `shell-command-${selected}` : undefined}
          value={query} onChange={event => { setQuery(event.target.value); setActive(0); }} placeholder={t("shell.paletteSearch")}
          className="min-w-0 flex-1 bg-transparent py-2 text-base outline-none"
          onKeyDown={event => {
            if (event.nativeEvent.isComposing) return;
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault(); setActive((selected + (event.key === "ArrowDown" ? 1 : -1) + count) % Math.max(1, count));
            } else if (event.key === "Enter" && count) {
              event.preventDefault();
              const group = groups.find(({ offset, rows }) => selected >= offset && selected < offset + rows.length);
              if (group) choose(group.rows[selected - group.offset].to);
            }
          }} />
        {query && <button type="button" aria-label={t("shell.clearSearch")} onClick={() => {
          setQuery(""); setActive(0); input.current?.focus();
        }} className="rounded-lg p-3 text-muted-foreground hover:bg-muted hover:text-foreground">
          <Delete aria-hidden className="size-4 rtl:-scale-x-100" />
        </button>}
        <button type="button" aria-label={t("shell.close")} onClick={onClose} className="rounded-md p-3 hover:bg-muted"><X className="h-4 w-4" /></button>
      </div>
      <div className="min-h-0 overflow-y-auto overscroll-contain motion-safe:transition-[height]">
        <div ref={content}>
          <div id="shell-command-results" role="listbox" aria-label={t("shell.palette")} className="p-2">
            {groups.map(({ name, rows, offset }) => rows.length > 0 && (
              <div key={name} role="group" aria-label={name} className="command-group">
                <div aria-hidden className="px-3 pb-1 pt-2 text-xs font-medium text-muted-foreground">{name}</div>
                {rows.map((result, position) => {
                  const index = offset + position;
                  return <div key={result.id} id={`shell-command-${index}`} role="option" aria-selected={selected === index}
                    onMouseMove={() => { if (selected !== index) setActive(index); }} onClick={() => choose(result.to)}
                    className="command-option flex cursor-pointer items-center gap-3 rounded-lg px-3 text-sm">
                    <result.icon aria-hidden className="size-[18px] shrink-0" />
                    <span className="min-w-0 flex-1 break-words">{result.label}</span>
                    {selected === index && <CornerDownLeft aria-hidden className="command-return size-4 shrink-0 rtl:-scale-x-100" />}
                  </div>;
                })}
              </div>
            ))}
          </div>
        </div>
      </div>
      <div role="status" className="shrink-0 border-t px-5 py-3 text-xs text-muted-foreground">
        {failed ? t("shell.searchFailed") : loading ? t("shell.searching") : count === 0 ? t("shell.noResults") :
          t("shell.paletteHint").split(/(↑|↓|Enter|Esc)/).map((part, i) =>
            /^(↑|↓|Enter|Esc)$/.test(part) ? <kbd key={i} dir="ltr">{part}</kbd> : part)}
      </div>
    </div>
  );
}
