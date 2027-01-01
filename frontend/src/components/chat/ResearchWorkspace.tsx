import { safeGet, safeSet } from "@/lib/storage";
import { useMarketRefresh } from "./marketReads";
import { Evidence, type Entry } from "../research/Evidence";
import { SectorPanel } from "../research/Sectors";
import { VoiceChart } from "./VoiceChart";
import { lazy, Suspense, useLayoutEffect, useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ArrowDown, ArrowUp, ChevronDown, Columns2, GripVertical, PanelsTopLeft, X } from "lucide-react";
import { api, type PortfolioSnapshot } from "@/lib/api";
import { MarketSources } from "./MarketSources";
import { WorkspaceChart, type Selection } from "./WorkspaceChart";
import { dailyCloses, OpenChart, type Curve } from "./workspacePrices";

// Keep the notebook and its portfolio/review editors out of an unopened sidebar.
const WorkspaceBook = lazy(() => import("../projects/ResearchBook").then(m => ({ default: m.WorkspaceBook })));

const titles = { chart: "runDetail.chart", holdings: "portfolio.holdings.title", news: "layout.news" } as const;
type Panel = keyof typeof titles;
type Layout = { order: Panel[]; folded: Panel[]; width: number; pair?: 0 | 1 };
const defaults: Layout = { order: ["chart", "holdings", "news"], folded: ["holdings"], width: 42 };
const storageKey = "research-workspace-layout";
function readLayout(): Layout {
  try {
    const value = JSON.parse(safeGet(storageKey) ?? "null");
    const valid = (items: unknown): items is Panel[] => Array.isArray(items) &&
      items.every(p => typeof p === "string" && Object.keys(titles).includes(p)) && new Set(items).size === items.length;
    if (valid(value?.order) && value.order.length === defaults.order.length && valid(value.folded) &&
        Number.isInteger(value.width) && value.width >= 32 && value.width <= 56) {
      return { width: value.width, order: value.order, folded: value.folded,
        pair: value.pair === 0 || value.pair === 1 ? value.pair : undefined };
    }
  } catch { /* Storage can be disabled. */ }
  return defaults;
}

type Drop = { target: Panel; side: "top" | "bottom" | "left" | "right" };
const marker = {
  top: "border-t-4 border-t-orange-500", bottom: "border-b-4 border-b-orange-500",
  left: "border-l-4 border-l-orange-500", right: "border-r-4 border-r-orange-500",
};

function Holdings({ load }: { load: (symbol: string) => void }) {
  const { t } = useTranslation();
  const [snapshot, show] = useState<PortfolioSnapshot | null>();
  const [error, fail] = useState(false);
  useEffect(() => {
    let active = true;
    api.getPortfolio().then(r => { if (active) show(r.snapshot); }).catch(() => { if (active) fail(true); });
    return () => { active = false; };
  }, []);
  if (error) return <p role="alert">{t("portfolio.page.errorLoad")}</p>;
  if (!snapshot) return <p>{snapshot === null ? t("portfolio.page.emptyTitle") : t("desk.loading")}</p>;
  return <>
    <div className="mb-2 flex flex-wrap gap-2 text-muted-foreground">
      <bdi>{snapshot.created_at}</bdi>
      {!snapshot.complete && <strong className="text-warning">{t("automation.partial")}</strong>}
      {snapshot.includes_test_data && <strong>{t("portfolio.notices.injected")}</strong>}
    </div>
    <div className="max-h-48 divide-y overflow-auto">
      {!snapshot.positions.length && t("portfolio.holdings.empty")}
      {snapshot.positions.map((p, i) => <button key={i} type="button" disabled={!p.listing_symbol}
        onClick={() => p.listing_symbol && load(p.listing_symbol)}
        className="flex w-full flex-wrap items-center gap-2 py-2 text-start enabled:hover:bg-muted disabled:text-muted-foreground">
        <bdi className="font-semibold">{p.listing_symbol || p.symbol}</bdi>
        <bdi>{p.source_label || p.broker}</bdi>
        <bdi className="ms-auto">{p.quantity} × {p.priced && p.market_price != null ? p.market_price : "—"} {p.currency}</bdi>
      </button>)}
    </div>
  </>;
}

type Scene = { symbol: string; curve?: Curve; entries: Entry[]; selection?: Selection };

export function ResearchWorkspace({ children, ask, session }: {
  children: ReactNode; ask: (prompt: string) => void; session?: string | null;
}) {
  const { t } = useTranslation();
  const scenes = useRef(new Map<string, Scene>());
  const [watch, monitor] = useState(false);
  const [selection, setSelection] = useState<Selection>();
  const [entries, change] = useState<Entry[]>([]);
  const [layout, arrange] = useState(readLayout);
  const [drop, mark] = useState<Drop>();
  const [open, toggle] = useState(false);
  const [symbol, edit] = useState("");
  const [curve, display] = useState<Curve>();
  const [status, setStatus] = useState<"loading" | "error" | "empty">();
  const pending = useRef<AbortController | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const chart = useRef<HTMLDivElement>(null);
  // Restore the same observed bars as the selection, never indices into a fresh quote.
  // Keep unnamed drafts out of the session history.
  useLayoutEffect(() => {
    const saved = session ? scenes.current.get(session) : undefined;
    monitor(false);
    display(saved?.curve);
    setSelection(saved?.selection);
    change(saved?.entries ?? []);
    edit(saved?.symbol ?? "");
    setStatus(undefined);
    return () => pending.current?.abort();
  }, [session]);
  useLayoutEffect(() => {
    if (!session) return;
    const history = scenes.current;
    return () => {
      history.delete(session);
      history.set(session, { symbol, curve, selection, entries });
      if (history.size > 20) history.delete(history.keys().next().value!);
    };
  }, [session, symbol, curve, selection, entries]);
  useEffect(() => {
    safeSet(storageKey, JSON.stringify(layout));
  }, [layout]);

  function reveal(code: string, data?: Curve) {
    pending.current?.abort();
    setSelection(undefined);
    monitor(false);
    edit(code);
    display(data);
    setStatus(data ? undefined : "loading");
    toggle(true);
    arrange(prev => ({ ...prev, folded: prev.folded.filter(p => p !== "chart") }));
    requestAnimationFrame(() => chart.current?.scrollIntoView?.({ block: "nearest" }));
  }
  async function load(code: string) {
    reveal(code);
    const controller = new AbortController();
    pending.current = controller;
    try {
      const found = (await dailyCloses([code], 90, controller.signal))[code];
      if (controller.signal.aborted) return;
      display(found);
      setStatus(found ? undefined : "empty");
    } catch { if (!controller.signal.aborted) setStatus("error"); }
  }
  // Pinned and historical observations must not move under a user's question.
  useMarketRefresh(watch && open && !!curve?.refreshDays && !selection && !layout.folded.includes("chart"), async () => {
    if (!curve?.refreshDays || status === "loading") return;
    const controller = new AbortController();
    pending.current = controller;
    setStatus("loading");
    try {
      const next = (await dailyCloses([curve.symbol], curve.refreshDays, controller.signal))[curve.symbol];
      if (controller.signal.aborted) return;
      if (!next || next.bars[next.bars.length - 1].trade_date < curve.bars[curve.bars.length - 1].trade_date ||
        next.currency !== curve.currency || next.adjustment !== curve.adjustment) {
        setStatus("error");
      } else {
        display(next);
        setStatus(undefined);
      }
    } catch { if (!controller.signal.aborted) setStatus("error"); }
  });
  function close() {
    pending.current?.abort();
    mark(undefined);
    monitor(false);
    toggle(false);
    setStatus(undefined);
    trigger.current?.focus();
  }
  function move(i: number, by: number) {
    const order = [...layout.order];
    [order[i], order[i + by]] = [order[i + by], order[i]];
    arrange({ ...layout, order });
  }
  function place(panel: Panel, rtl: boolean) {
    mark(undefined);
    if (!drop || drop.target === panel) return;
    const order = layout.order.filter(p => p !== panel);
    const i = order.indexOf(drop.target);
    const beside = drop.side === "left" || drop.side === "right";
    const after = beside ? (drop.side === "right") !== rtl : drop.side === "bottom";
    order.splice(i + Number(after), 0, panel);
    arrange({ ...layout, order, pair: beside ? (i === 0 ? 0 : 1) : undefined });
  }
  const panelBody = {
    chart: <>
      <form className="flex gap-2" onSubmit={e => { e.preventDefault(); if (symbol) void load(symbol); }}>
        <input className="min-w-0 flex-1 rounded-lg border bg-background px-3 py-2" dir="ltr" aria-label={t("paper.symbol")}
          placeholder="AAPL.US · 600519.SH" maxLength={64} value={symbol}
          onChange={e => {
            pending.current?.abort();
            display(undefined);
            setSelection(undefined);
            setStatus(undefined);
            monitor(false);
            edit(e.target.value.trim().toUpperCase());
          }}/>
        <button type="submit" disabled={!symbol} className="rounded-lg border px-3 hover:bg-muted disabled:opacity-50">{t("options.chain.load")}</button>
      </form>
      {!layout.folded.includes("chart") && <VoiceChart key={session} load={load} />}
      {status && <p role="status">{t(status === "loading" ? "desk.loading" : status === "error" ? "home.priceUnavailable" : "home.noCloses")}</p>}
      {curve?.refreshDays && !selection && <label className="flex items-center gap-2">
        <input type="checkbox" checked={watch} onChange={e => {
          if (!e.target.checked) {
            pending.current?.abort();
            setStatus(undefined);
          }
          monitor(e.target.checked);
        }}/>{t("studio.auto")}
      </label>}
      {curve && <WorkspaceChart key={curve.symbol + curve.bars[0].trade_date + curve.bars.length} curve={curve} ask={ask} selection={selection} set={value => {
        pending.current?.abort();
        setStatus(undefined);
        monitor(false);
        setSelection(value);
      }} />}
    </>,
    holdings: <Holdings key={session} load={load}/>,
    news: <MarketSources key={JSON.stringify([session, curve?.symbol])} initialSymbol={curve?.symbol}/>,
  };
  return <OpenChart.Provider value={data => reveal(data.symbol, data)}>
    <div className="flex h-full min-h-0 min-w-0 flex-1 flex-col" onKeyDown={e => {
      if (open && e.key === "Escape" && !e.repeat && !e.nativeEvent.isComposing && !e.defaultPrevented) { e.preventDefault(); close(); }
    }}>
      <div className="flex justify-end px-3 py-1">
        <button type="button" aria-pressed={!open} onClick={() => { if (open) close(); }}
          className="rounded-lg px-3 py-2 text-xs text-muted-foreground hover:bg-muted aria-pressed:bg-muted">{t("studio.chat")}</button>
        <button ref={trigger} type="button" aria-expanded={open} aria-pressed={open} onClick={() => open ? close() : toggle(true)}
          className="flex items-center gap-2 rounded-lg px-3 py-2 text-xs text-muted-foreground hover:bg-muted aria-expanded:bg-muted">
          <PanelsTopLeft size={15}/>{t("home.workspace")}
        </button>
      </div>
      <div className="flex min-h-0 min-w-0 flex-1 flex-col lg:flex-row">
        {children}
        {open && <div aria-hidden="true" className="hidden w-1 shrink-0 cursor-col-resize touch-none bg-border/50 hover:bg-primary lg:block"
          onDoubleClick={() => arrange({ ...layout, width: defaults.width })}
          onPointerDown={e => { if (e.isPrimary && !e.button) e.currentTarget.setPointerCapture(e.pointerId); }}
          onPointerMove={e => {
            if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
            const bounds = e.currentTarget.parentElement!.getBoundingClientRect();
            const width = getComputedStyle(e.currentTarget).direction === "rtl" ? e.clientX - bounds.left : bounds.right - e.clientX;
            if (bounds.width) arrange({ ...layout, width: Math.min(56, Math.max(32, Math.round(100 * width / bounds.width))) });
          }}/>}
        {open && <aside aria-label={t("home.workspace")}
          style={{ "--workspace-width": layout.width + "%" } as CSSProperties}
          className="[container-type:inline-size] order-first h-[56%] min-w-0 shrink-0 space-y-3 overflow-auto overscroll-contain border-b bg-muted/30 px-3 pb-4 text-xs lg:order-last lg:h-full lg:w-[var(--workspace-width)] lg:border-s lg:border-b-0">
          <div className="flex items-center gap-3 pt-3">
            <label className="hidden flex-1 items-center gap-2 lg:flex">{t("home.panelWidth")}
              <input type="range" min={32} max={56} value={layout.width} className="min-w-0 flex-1 accent-primary"
                onChange={e => arrange({ ...layout, width: e.target.valueAsNumber })}/>{layout.width}%
            </label>
            <button type="button" className="workspace-columns rounded p-2 hover:bg-muted"
              title={t("home.grid")} aria-label={t("home.grid")} aria-pressed={layout.pair !== undefined}
              onClick={() => arrange({ ...layout, pair: layout.pair === undefined ? 1 : layout.pair === 1 ? 0 : undefined })}>
              <Columns2 size={15}/>
            </button>
            <button type="button" className="ms-auto hover:underline" onClick={() => arrange(defaults)}>{t("options.reset")}</button>
            <button type="button" aria-label={t("shell.close")} className="rounded p-2 hover:bg-muted" onClick={close}><X size={15}/></button>
          </div>
          <Evidence entries={entries} change={change} ask={ask}>
          <div className="workspace-grid grid items-start gap-3">
          {layout.order.map((panel, i) => {
            const title = t(titles[panel]);
            const folded = layout.folded.includes(panel);
            const wide = layout.pair === undefined || i < layout.pair || i > layout.pair + 1;
            return <div ref={panel === "chart" ? chart : undefined} key={panel} data-panel={panel}
              className={"min-w-0 rounded-xl border bg-card px-3 " + (wide ? "col-span-full " : "") +
                (drop?.target === panel ? marker[drop.side] : "")}>
              <div className="flex items-center">
                <span title={t("home.dragPanel")} className="-ms-2 cursor-grab touch-none select-none p-2 text-muted-foreground active:cursor-grabbing"
                  onPointerDown={e => { if (e.isPrimary && !e.button) e.currentTarget.setPointerCapture(e.pointerId); }}
                  onPointerMove={e => {
                    if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
                    const el = document.elementFromPoint(e.clientX, e.clientY)?.closest<HTMLElement>("[data-panel]");
                    const target = el?.dataset.panel as Panel;
                    if (!el || !layout.order.includes(target) || target === panel) return mark(undefined);
                    const r = el.getBoundingClientRect();
                    const x = (e.clientX - r.left) / r.width;
                    const y = (e.clientY - r.top) / r.height;
                    const split = getComputedStyle(el.parentElement!).gridTemplateColumns.split(" ").length > 1 && y > .2 && y < .8;
                    mark({ target, side: split && x < .33 ? "left" : split && x > .67 ? "right" : y < .5 ? "top" : "bottom" });
                  }}
                  onPointerUp={e => { if (e.currentTarget.hasPointerCapture(e.pointerId)) place(panel, getComputedStyle(e.currentTarget).direction === "rtl"); }}
                  onLostPointerCapture={() => mark(undefined)}>
                  <GripVertical size={15} className="pointer-events-none"/>
                </span>
                <button type="button" className="flex min-w-0 flex-1 items-center gap-1 break-words py-3 text-start text-sm font-medium" aria-expanded={!folded}
                  onClick={() => arrange({ ...layout, folded: folded ? layout.folded.filter(p => p !== panel) : [...layout.folded, panel] })}>
                  <ChevronDown size={14} className={folded ? "-rotate-90" : ""}/>{title}
                </button>
                {[-1, 1].map(by => <button key={by} type="button" disabled={!layout.order[i + by]} onClick={() => move(i, by)}
                  aria-label={title + " · " + t(by < 0 ? "portfolio.editor.moveUp" : "portfolio.editor.moveDown")}
                  className="rounded p-2 hover:bg-muted disabled:opacity-25">{by < 0 ? <ArrowUp size={14}/> : <ArrowDown size={14}/>}</button>)}
              </div>
              {(!folded || panel === "chart") && <div hidden={folded} className="space-y-3 pb-3">{panelBody[panel]}</div>}
            </div>;
          })}
          </div>
          <SectorPanel/>
            <Suspense fallback={<p role="status">{t("desk.loading")}</p>}>
              <WorkspaceBook entries={entries} />
            </Suspense>
          </Evidence>
        </aside>}
      </div>
    </div>
  </OpenChart.Provider>;
}
