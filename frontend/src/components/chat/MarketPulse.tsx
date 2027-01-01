import { useIndexRefresh } from "../IndexRefreshToggle";
import { Headlines } from "./Headlines";
import { MarketSources } from "./MarketSources";
import { CloseLine } from "./LiveObservations";
import { lazy, Suspense, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ChevronDown, Globe2, Newspaper, RefreshCw, TrendingUp } from "lucide-react";
import indices from "@/config/marketPulse.json";
import { OpenChart, dailyCloses, type Curve } from "./workspacePrices";
import { useMarketRefresh } from "./marketReads";

const Globe = lazy(async () => ({ default: (await import("./MarketGlobe")).MarketGlobe }));

type Snapshot = Record<string, Curve>;

export function MarketPulse({ onAsk, overview = false }: { overview?: boolean; onAsk?: (prompt: string) => void }) {
  const { t, i18n } = useTranslation();
  const openChart = useContext(OpenChart);
  const container = useRef<HTMLElement>(null);
  const [compact, setCompact] = useState<boolean | null>(overview ? null : false);
  const [tab, setTab] = useState<"news" | "indices">("news");
  const [expanded, setOpen] = useState(overview);
  const open = compact === null ? false : compact ? tab === "indices" : expanded;
  useLayoutEffect(() => {
    if (!overview || !container.current) return;
    const measure = (width: number) => setCompact(width > 0 && width < 660);
    measure(container.current.clientWidth);
    const observer = new ResizeObserver(([entry]) => measure(entry.contentRect.width));
    observer.observe(container.current);
    return () => observer.disconnect();
  }, [overview]);
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [loading, setLoading] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => {
    if (open) void load();
    return () => pending.current?.abort();
  }, [open]);

  const [market, focus] = useState("a_share");
  const [details, expand] = useState(false);
  const auto = useIndexRefresh();
  useMarketRefresh(open && auto && !loading, () => void load(true));
  async function load(force = false) {
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true);

    try {
      const next = await dailyCloses(Object.keys(indices), 30, controller.signal, force ? "refresh" : "overview");
      if (!controller.signal.aborted) setSnapshot(next);
    } catch {
      if (!controller.signal.aborted) setSnapshot(undefined);
      // The gateway may include provider diagnostics. Show only the localized failure below.
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  const price = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const percent = new Intl.NumberFormat(i18n.language, { style: "percent", signDisplay: "exceptZero", minimumFractionDigits: 2 });
  return <section ref={container} className="market-pulse border-t pt-3 text-[.82rem]" data-compact={compact}>
    {compact && <div className="pulse-tabs">
      <button type="button" aria-pressed={!open} onClick={() => setTab("news")}><Newspaper size={15}/>{t("layout.news")}</button>
      <button type="button" aria-pressed={open} onClick={() => setTab("indices")}><TrendingUp size={15}/>{t("home.marketPulse")}</button>
    </div>}
    {overview && <Headlines hidden={!!compact && open}/>}
    {(compact === false || open) && <div className="pulse-indices">
      <div className="flex flex-wrap items-center gap-1 text-muted-foreground">
        {!compact && <button type="button" aria-expanded={open} className="me-auto flex items-center gap-1.5 py-2 font-medium text-foreground"
          onClick={() => setOpen(!open)}>
          <TrendingUp size={16}/>{t("home.marketPulse")}
          <ChevronDown className={open ? "size-3.5 rotate-180" : "size-3.5"} />
        </button>}
        {open && <>
          <button type="button" disabled={loading} onClick={() => void load(true)} title={t("runtime.refresh")}
            aria-label={t("runtime.refresh")} className="rounded-lg p-2 hover:bg-accent hover:text-foreground">
            <RefreshCw className={loading ? "size-3.5 animate-spin" : "size-3.5"}/>
          </button>
          <button type="button" aria-expanded={details} onClick={() => expand(!details)}
            className="flex items-center gap-1.5 rounded-lg p-2 text-xs hover:bg-accent hover:text-foreground aria-expanded:bg-accent"
            title={t("studio.details")} aria-label={t("studio.details")}>
            <Globe2 size={16}/><span className="pulse-tools-label">{t("studio.details")}</span>
          </button>
        </>}
      </div>
      {open && <div role="status" aria-busy={loading} className="pulse-board">
        {loading && !snapshot ? t("desk.loading") : !snapshot ? t("home.priceUnavailable") :
          Object.entries(indices).map(([code, { label, venue }]) => {
            const bars = snapshot[code]?.bars;
            const row = bars?.[bars.length - 1];
            const previous = bars?.[bars.length - 2];
            const change = row && previous ? row.close / previous.close - 1 : undefined;
            const tone = !change ? "text-muted-foreground" : change > 0 ? "text-[#28765c] dark:text-emerald-400" : "text-[#b34c42] dark:text-rose-400";
            const name = t(label, { defaultValue: code });
            const dates = row && (previous ? previous.trade_date + " → " : "") + row.trade_date;
            return <div key={code} onPointerEnter={() => focus(venue)} onFocus={() => focus(venue)}
              className="pulse-row tabular-nums">
              <div className="pulse-name">
                {row && openChart ? <button type="button" className="text-start font-medium hover:underline"
                  aria-label={name + " · " + t("home.workspace")} title={t("home.workspace")} onClick={() => openChart(snapshot[code])}>
                  {name}
                </button> : name}
                {row && <bdi dir="ltr" title={dates} className="text-[11px] text-muted-foreground">
                  <span className="sr-only">{dates}</span><span aria-hidden="true">{row.trade_date}</span>
                </bdi>}
              </div>
              {!row ? <span className="text-xs text-muted-foreground">{t("home.noCloses")}</span> : <>
                <div className="pulse-quote">
                  <bdi className="font-medium">{price.format(row.close)}</bdi>
                  <bdi className={"text-xs " + tone}>
                    {change !== undefined && Number.isFinite(change) ? percent.format(change) : "—"}
                  </bdi>
                </div>
                {onAsk && bars.length > 1 && <button type="button"
                  className={"pulse-line rounded-md hover:bg-accent [&>svg]:text-current " + tone}
                  title={t("paper.askAgent") + " · " + bars[0].trade_date + " → " + row.trade_date}
                  aria-label={t("paper.askAgent") + " · " + code}
                  onClick={() => onAsk(t("home.researchSymbol", { symbol: code }) + "\n" +
                    [bars[0], row].map(bar => bar.trade_date + " · " + bar.close).join(" → "))}>
                  <IndexCandles bars={bars}/>
                </button>}
              </>}
            </div>;
          })}
      </div>}
    </div>}
    {open && details && <div className="pulse-tools">
      <Suspense fallback={<div className="pulse-globe"/>}><Globe market={market}/></Suspense>
      <MarketSources showSessions/>
    </div>}
  </section>;
}

// Never synthesize open, high or low from a previous close.
function IndexCandles({ bars }: { bars: Curve["bars"] }) {
  if (bars.some(bar => !bar.candle)) return <CloseLine closes={bars.map(b => b.close)}/>;
  const min = Math.min(...bars.map(b => b.candle!.low));
  const max = Math.max(...bars.map(b => b.candle!.high));
  const y = (v: number) => max === min ? 28 : 2 + (max - v) * 52 / (max - min);
  return <svg viewBox={`0 0 ${bars.length * 10} 56`} preserveAspectRatio="none" aria-hidden="true">
    {bars.map(({ trade_date, close, candle }, i) => {
      const { low, high, open } = candle!;
      const color = close === open ? "text-muted-foreground" : close > open ? "text-[#28765c] dark:text-emerald-400" : "text-[#b34c42] dark:text-rose-400";
      return <g key={trade_date} transform={`translate(${10 * i + 5} 0)`} className={color}>
        <title>{trade_date} · O {open} · H {high} · L {low} · C {close}</title>
        <line x1="0" x2="0" y1={y(high)} y2={y(low)} stroke="currentColor" vectorEffect="non-scaling-stroke"/>
        <rect x="-3.1" width="6.2" y={y(Math.max(open, close))} height={Math.max(1.2, Math.abs(y(open) - y(close)))} fill="currentColor"/>
      </g>;
    })}
  </svg>;
}
