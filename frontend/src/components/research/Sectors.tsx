import { useMarketRefresh } from "../chat/marketReads";
import { useContext, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Grid2X2, RefreshCw } from "lucide-react";
import funds from "@/config/sectorFunds.json";
import { dailyCloses, OpenChart, type Curve } from "../chat/workspacePrices";

const codes = funds.map(f => f + ".US");

// Select the most widely observed pair of closing dates, breaking ties by recency.
export function aligned(curves: Curve[]) {
  const groups = new Map<string, Map<string, Curve>>();
  for (const curve of curves) {
    const [prev, last] = curve.bars.slice(-2);
    if (!last || !codes.includes(curve.symbol) || last.trade_date <= prev.trade_date ||
        !(prev.close > 0 && last.close > 0) || !Number.isFinite(last.close / prev.close)) continue;
    const pair = last.trade_date + " " + prev.trade_date;
    if (!groups.has(pair)) groups.set(pair, new Map());
    groups.get(pair)!.set(curve.symbol, curve);
  }
  return [...groups].sort(([a, l], [b, r]) => r.size - l.size || b.localeCompare(a))[0]?.[1] ?? new Map<string, Curve>();
}

export function volatility(curve: Curve) {
  const bars = curve.bars.slice(-21);
  if (bars.length < 21 || bars.some((bar, i) => !(bar.close > 0) || (i && bar.trade_date <= bars[i-1].trade_date))) return;
  const log = bars.slice(1).map((bar, i) => Math.log(bar.close / bars[i].close));
  const mean = log.reduce((a, b) => a + b) / 20;
  const result = Math.sqrt(log.reduce((sum, r) => sum + (r - mean) ** 2, 0) * 252 / 19);
  return Number.isFinite(result) ? result : undefined;
}

export function Sectors() {
  const { t, i18n } = useTranslation();
  const reveal = useContext(OpenChart);
  const [rows, show] = useState<Map<string, Curve>>();
  const [auto, poll] = useState(false);
  const [version, refresh] = useState(0);
  const [busy, wait] = useState(true);
  useEffect(() => {
    const controller = new AbortController();
    wait(true);
    // The gateway accepts eight codes per read. A failed batch stays excluded.
    Promise.resolve().then(() => Promise.allSettled(controller.signal.aborted ? [] :
      [codes.slice(0, 6), codes.slice(6)].map(batch => dailyCloses(batch, 45, controller.signal))))
      .then(results => {
        if (controller.signal.aborted) return;
        show(aligned(results.flatMap(r => r.status === "fulfilled" ? Object.values(r.value) : [])));
        wait(false);
      });
    return () => controller.abort();
  }, [version]);
  useMarketRefresh(auto && !busy, () => refresh(v => v + 1));
  const pct = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 2, signDisplay: "exceptZero" });
  const items = codes.map(code => {
    const curve = rows?.get(code);
    if (!curve) return;
    const [prev, last] = curve.bars.slice(-2);
    return { curve, change: last.close / prev.close - 1, vol: volatility(curve) };
  });
  const up = items.filter(r => r && r.change > 0).length;
  const down = items.filter(r => r && r.change < 0).length;
  const dates = items.find(Boolean)?.curve.bars.slice(-2);
  return <div className="space-y-2 text-xs tabular-nums" aria-busy={busy}>
    <div className="flex flex-wrap items-center gap-2">
      <bdi>{dates?.map(b => b.trade_date).join(" → ")}</bdi>
      <span>{t("studio.sectorCoverage", { shown: rows?.size ?? 0, total: codes.length })}</span>
      <label className="ms-auto flex gap-1"><input type="checkbox" checked={auto} onChange={e => poll(e.target.checked)}/>
        {t("runtime.refresh")} · 60 s</label>
      <button type="button" disabled={busy} aria-label={t("runtime.refresh")} onClick={() => refresh(v => v + 1)}>
        <RefreshCw size={14} className={busy ? "motion-safe:animate-spin" : ""}/>
      </button>
    </div>
    {rows?.size ? <>
      <p>{t("studio.sectorDirection", { up, down, flat: rows.size - up - down })}</p>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(7rem,100%),1fr))] gap-1.5">
        {items.map((item, i) => <button key={codes[i]} type="button" disabled={!item}
          onClick={() => item && reveal?.(item.curve)}
          className={"grid gap-1 rounded-lg border p-2 text-start hover:border-foreground " +
            (!item || !item.change ? "bg-muted/30" : item.change > 0 ? "bg-emerald-500/10" : "bg-rose-500/10")}>
          <span>{t("studio.funds." + i, { defaultValue: funds[i] })}</span>
          <strong className="text-base">{item ? pct.format(item.change) : "—"}</strong>
          <bdi className="text-muted-foreground">{funds[i]} · σ {item?.vol == null ? "—" : item.vol.toLocaleString(i18n.language, { style: "percent", maximumFractionDigits: 1 })}</bdi>
        </button>)}
      </div>
      <p className="text-muted-foreground">{t("studio.breadth")}</p>
    </> : <p role="status">{t(busy ? "desk.loading" : "home.priceUnavailable")}</p>}
  </div>;
}

export function SectorPanel() {
  const { t } = useTranslation();
  const [open, toggle] = useState(false);
  return <details className="rounded-xl border bg-card p-3" onToggle={e => toggle(e.currentTarget.open)}>
    <summary className="flex cursor-pointer items-center gap-2 text-sm font-medium"><Grid2X2 size={15}/>{t("studio.sectors")}</summary>
    {open && <div className="mt-3"><Sectors/></div>}
  </details>;
}
