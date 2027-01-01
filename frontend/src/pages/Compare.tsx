import { deskPage } from "@/components/desk/ui";
import { reportNumber } from "@/lib/tearsheet";
import { useSearchParams } from "react-router";
import { userError } from "@/lib/presentation/errors";
import { ResearchObject } from "@/components/ui/ResearchObject";
import i18n from '@/i18n';
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { GitCompare, ArrowLeftRight } from "lucide-react";
import { cn } from "@/lib/utils";
import { api, type RunDetailParams, type RunListItem, type RunData, type EquityPoint } from "@/lib/api";
import { useChartLifecycle } from "@/hooks/useChartLifecycle";
import { crosshairTooltip, getChartTheme } from "@/lib/chart-theme";
import { escapeHtml } from "@/lib/escapeHtml";
import { compareEquity, windowChange, type PairedEquity } from "@/lib/compareEquity";
import { formatBarTime, useBarTimeMode } from "@/lib/barTime";
import { SkeletonChart, SkeletonMetrics } from "@/components/common/Skeleton";

type CompareMetricLabelKey =
  | "compare.totalReturn"
  | "compare.annualizedReturn"
  | "compare.sharpeRatio"
  | "compare.calmarRatio"
  | "compare.sortinoRatio"
  | "compare.maxDrawdown"
  | "compare.volatility"
  | "compare.winRate"
  | "compare.profitFactor"
  | "compare.profitLossRatio"
  | "compare.trades"
  | "compare.maxConsecLosses"
  | "compare.avgHoldingPeriod";

interface MetricDef {
  key: string;
  labelKey: CompareMetricLabelKey;
  type: "pct" | "num" | "int" | "days";
  higherIsBetter: boolean;
}

function fmt(v: unknown, type: "pct" | "num" | "int" | "days" = "num"): string {
  const n = Number(v);
  if (!Number.isFinite(n)) return "\u2014";
  if (type === "pct") return (n * 100).toFixed(2) + "%";
  if (type === "int") return n.toFixed(0);
  if (type === "days") return n.toFixed(1);
  return n.toFixed(3);
}

type DiffPresentation = {
  className: string;
  verdict: "better" | "worse" | null;
  glyph: "\u2191" | "\u2193" | null;
};

function diffClass(a: unknown, b: unknown, higherIsBetter: boolean): DiffPresentation {
  const na = Number(a), nb = Number(b);
  if (!Number.isFinite(na) || !Number.isFinite(nb)) {
    return { className: "", verdict: null, glyph: null };
  }
  const better = higherIsBetter ? nb > na : nb < na;
  const worse = higherIsBetter ? nb < na : nb > na;
  if (better) {
    return { className: "text-green-600 dark:text-green-400", verdict: "better", glyph: "\u2191" };
  }
  if (worse) {
    return { className: "text-red-600 dark:text-red-400", verdict: "worse", glyph: "\u2193" };
  }
  return { className: "", verdict: null, glyph: null };
}

function diffStr(a: unknown, b: unknown, type: "pct" | "num" | "int" | "days"): string {
  const na = Number(a), nb = Number(b);
  if (!Number.isFinite(na) || !Number.isFinite(nb)) return "\u2014";
  const d = nb - na;
  return (d > 0 ? "+" : "") + fmt(d, type);
}

function truncatePrompt(prompt: string | undefined, maxLen = 40): string {
  if (!prompt) return "";
  const trimmed = prompt.replace(/\n/g, " ").trim();
  return trimmed.length > maxLen ? trimmed.slice(0, maxLen) + "\u2026" : trimmed;
}

function runLabel(r: RunListItem): string {
  const summary = truncatePrompt(r.prompt);
  if (summary) return summary;
  return r.run_id;
}

const METRICS: MetricDef[] = [
  { key: "total_return",           labelKey: "compare.totalReturn",      type: "pct", higherIsBetter: true },
  { key: "annualized_return",      labelKey: "compare.annualizedReturn", type: "pct", higherIsBetter: true },
  { key: "sharpe",                 labelKey: "compare.sharpeRatio",      type: "num", higherIsBetter: true },
  { key: "calmar_ratio",           labelKey: "compare.calmarRatio",      type: "num", higherIsBetter: true },
  { key: "sortino_ratio",          labelKey: "compare.sortinoRatio",     type: "num", higherIsBetter: true },
  // Backtest artifacts store drawdown as a signed loss, not its magnitude.
  { key: "max_drawdown",           labelKey: "compare.maxDrawdown",      type: "pct", higherIsBetter: true },
  { key: "volatility",             labelKey: "compare.volatility",       type: "pct", higherIsBetter: false },
  { key: "win_rate",               labelKey: "compare.winRate",          type: "pct", higherIsBetter: true },
  { key: "profit_factor",          labelKey: "compare.profitFactor",     type: "num", higherIsBetter: true },
  { key: "profit_loss_ratio",      labelKey: "compare.profitLossRatio",  type: "num", higherIsBetter: true },
  { key: "trade_count",            labelKey: "compare.trades",           type: "int", higherIsBetter: true },
  { key: "max_consecutive_losses", labelKey: "compare.maxConsecLosses",  type: "int", higherIsBetter: false },
  { key: "avg_holding_period",     labelKey: "compare.avgHoldingPeriod", type: "days", higherIsBetter: false },
];

// Also accept backend aliases
const METRIC_ALIASES: Record<string, string> = {
  annual_return: "annualized_return",
  calmar: "calmar_ratio",
  sortino: "sortino_ratio",
  max_consec_loss: "max_consecutive_losses",
  max_consecutive_loss: "max_consecutive_losses",
  avg_hold_days: "avg_holding_period",
  avg_holding_days: "avg_holding_period",
  risk_xray_annualized_vol: "volatility",
};

function resolveMetric(metrics: Record<string, number | null | undefined> | null, key: string): number | undefined {
  if (!metrics) return undefined;
  if (metrics[key] !== undefined) return reportNumber(metrics[key]) ?? undefined;
  // Check if any alias maps to this key
  for (const [alias, canonical] of Object.entries(METRIC_ALIASES)) {
    if (canonical === key && metrics[alias] !== undefined) return reportNumber(metrics[alias]) ?? undefined;
  }
  return undefined;
}

interface EquityChartOverlayProps {
  chart: ReturnType<typeof compareEquity>;
  leftLabel: string;
  rightLabel: string;
  /** Rebase both curves to 100 at their first bar — runs with different
   * initial capital are only comparable on an indexed scale. */
  rebase: boolean;
}

function EquityChartOverlay({ chart, leftLabel, rightLabel, rebase }: EquityChartOverlayProps) {
  const ref = useRef<HTMLDivElement>(null);
  const timeMode = useBarTimeMode();

  useChartLifecycle(ref, () => {
    const t = getChartTheme();

    const { dates, leftData, rightData, connectLeft, connectRight } = chart;
    const barLabel = (value: string) => formatBarTime(String(value), timeMode);

    const PRIMARY_COLOR = getComputedStyle(document.documentElement).getPropertyValue("--chart-compare-a").trim() || "#3b82f6";
    const SECONDARY_COLOR = getComputedStyle(document.documentElement).getPropertyValue("--chart-compare-b").trim() || "#f59e0b";

    return {
      backgroundColor: "transparent",
      tooltip: {
        ...crosshairTooltip(t),
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        formatter: (params: any) => {
          if (!Array.isArray(params) || !params.length) return "";
          let html = `<b>${escapeHtml(barLabel(params[0].axisValue))}</b>`;
          for (const p of params) {
            if (p.value == null) continue;
            const value = rebase ? Number(p.value).toFixed(2) : Number(p.value).toLocaleString();
            html += `<br/>${p.marker} ${escapeHtml(String(p.seriesName))}: <b>${value}</b>`;
          }
          return html;
        },
      },
      legend: {
        data: [leftLabel, rightLabel],
        textStyle: { color: t.textColor, fontSize: 11 },
        right: 8,
        top: 4,
      },
      grid: { left: 8, right: 8, top: 36, bottom: 40, containLabel: true },
      xAxis: {
        type: "category",
        data: dates,
        axisLine: { lineStyle: { color: t.axisColor } },
        axisLabel: { color: t.textColor, fontSize: 10, formatter: barLabel },
        axisPointer: { label: { formatter: (p: { value: string }) => barLabel(p.value) } },
      },
      yAxis: {
        type: "value",
        splitLine: { lineStyle: { color: t.gridColor } },
        axisLabel: { color: t.textColor, fontSize: 10 },
      },
      dataZoom: [{ type: "inside" }, { type: "slider", height: 20, bottom: 4 }],
      series: [
        {
          name: leftLabel,
          type: "line",
          data: leftData,
          smooth: false,
          symbol: "none",
          lineStyle: { color: PRIMARY_COLOR, width: 2 },
          connectNulls: connectLeft,
        },
        {
          name: rightLabel,
          type: "line",
          data: rightData,
          smooth: false,
          symbol: "none",
          lineStyle: { color: SECONDARY_COLOR, width: 2 },
          connectNulls: connectRight,
        },
      ],
    };
  }, [chart, leftLabel, rightLabel, rebase, timeMode]);

  return <div ref={ref} style={{ height: 320 }} />;
}

function SharedWindow({ pairs }: { pairs: PairedEquity[] }) {
  const { t, i18n } = useTranslation();
  const mode = useBarTimeMode();
  const [from, setFrom] = useState(0);
  const [to, setTo] = useState(pairs.length - 1);
  if (pairs.length < 2) return <p className="text-sm text-muted-foreground">{t("compare.noOverlap")}</p>;
  const change = windowChange(pairs[from], pairs[to]);
  const options = { signDisplay: "exceptZero", minimumFractionDigits: 2, maximumFractionDigits: 2 } as const;
  const number = new Intl.NumberFormat(i18n.language, options);
  const percent = new Intl.NumberFormat(i18n.language, { ...options, style: "percent" });
  const start = formatBarTime(pairs[from].time, mode);
  const end = formatBarTime(pairs[to].time, mode);
  return <section className="mt-2 space-y-2 border-t pt-3 text-sm">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-medium">{t("compare.periodChange")}</h3>
      <button type="button" className="rounded-md px-2 py-2 hover:bg-muted disabled:opacity-50"
        disabled={from === 0 && to === pairs.length - 1}
        onClick={() => { setFrom(0); setTo(pairs.length - 1); }}>{t("compare.fullPeriod")}</button>
    </div>
    <div className="grid gap-3 sm:grid-cols-2">
      <label>{t("reports.startDate")} · <bdi>{start}</bdi>
        <input className="block h-8 w-full accent-primary" type="range" aria-label={t("reports.startDate")}
          min={0} max={to - 1} value={from} aria-valuetext={start} onChange={e => setFrom(e.target.valueAsNumber)} />
      </label>
      <label>{t("reports.endDate")} · <bdi>{end}</bdi>
        <input className="block h-8 w-full accent-primary" type="range" aria-label={t("reports.endDate")}
          min={from + 1} max={pairs.length - 1} value={to} aria-valuetext={end} onChange={e => setTo(e.target.valueAsNumber)} />
      </label>
    </div>
    <output className="block space-y-2">
      <span className="text-xs text-muted-foreground">{t("analysis.coverage", { count: to - from + 1, start, end })}</span>
      <span className="flex flex-wrap gap-x-6 gap-y-2 tabular-nums">
        <span>{t("compare.baselineCol")} <bdi>{change ? percent.format(change.a) : "—"}</bdi></span>
        <span>{t("compare.compareCol")} <bdi>{change ? percent.format(change.b) : "—"}</bdi></span>
        <span>{t("paper.gap")} <bdi>{change ? number.format(change.gap) : "—"}</bdi></span>
      </span>
    </output>
  </section>;
}

const emptyCurve: EquityPoint[] = [];

function useComparedRun(runId: string, scope?: RunDetailParams) {
  const [report, setReport] = useState<{ data: Record<string, number | null> | null; curve: EquityPoint[] }>();
  const [loading, setLoading] = useState(false);
  const requestGeneration = useRef(0);

  useEffect(() => {
    const generation = ++requestGeneration.current;
    setReport(undefined);

    if (!runId) {
      setLoading(false);
      return;
    }

    setLoading(true);
    api.getRun(runId, scope).then((d: RunData) => {
      if (requestGeneration.current === generation) {
        const metrics = d.metrics ?? null;
        const curve = d.equity_curve ?? [];
        setReport({
          data: METRICS.some(({ key }) => resolveMetric(metrics, key) !== undefined) ? metrics : null,
          curve: curve.some(point => point.time?.trim() && reportNumber(point.equity) !== null) ? curve : [],
        });
      }
    }).catch((error) => {
      if (requestGeneration.current === generation) {
        toast.error(userError(error, i18n.t("compare.loadError")));
      }
    }).finally(() => {
      if (requestGeneration.current === generation) setLoading(false);
    });

    return () => {
      if (requestGeneration.current === generation) requestGeneration.current += 1;
    };
  }, [runId, scope]);

  const data = report?.data ?? null;
  const curve = report?.curve ?? emptyCurve;
  return { data, curve, loading, missing: !!report && !data && !curve.length };
}

export function Compare() {
  const [params] = useSearchParams();
  const id = params.get("baseline") ?? "";
  const baseline = /^[a-zA-Z0-9_-][a-zA-Z0-9._-]*$/.test(id) ? id : "";
  const scope = useMemo(() => ({
    version: params.get("version") ?? undefined,
    report_sha256: params.get("report_sha256") ?? undefined,
  }), [params]);
  return <Comparison key={params.toString()} baseline={baseline} scope={scope} />;
}

function Comparison({ baseline, scope }: { baseline: string; scope: RunDetailParams }) {
  const { t } = useTranslation();
  const [runs, setRuns] = useState<RunListItem[]>([]);
  const [leftId, setLeftId] = useState(baseline);
  const [rightId, setRightId] = useState("");
  const { data: leftData, curve: leftCurve, loading: leftLoading, missing: leftMissing } = useComparedRun(leftId, leftId === baseline ? scope : undefined);
  const { data: rightData, curve: rightCurve, loading: rightLoading, missing: rightMissing } = useComparedRun(rightId, rightId === baseline ? scope : undefined);
  const [rebase, setRebase] = useState(true);
  const chart = useMemo(() => compareEquity(leftCurve, rightCurve, rebase), [leftCurve, rightCurve, rebase]);

  useEffect(() => {
    let active = true;
    api.listRuns().then((items) => {
      if (!active || !Array.isArray(items)) return;
      setRuns(items);
      // Prefer measured results, but keep legacy reports with no summary selectable.
      const complete = items.filter(run => ["success", "completed", "complete", "done"].includes(run.status));
      const measured = complete.filter(run => Number.isFinite(run.total_return) || Number.isFinite(run.sharpe));
      if (baseline) {
        const other = (run: RunListItem) => run.run_id !== baseline;
        setRightId((measured.find(other) ?? complete.find(other))?.run_id ?? "");
        return;
      }
      const defaults = measured.length >= 2 ? measured : complete;
      if (defaults.length) setLeftId((defaults[1] ?? defaults[0]).run_id);
      if (defaults.length >= 2) setRightId(defaults[0].run_id);
    }).catch((error) => {
      if (active) toast.error(userError(error, i18n.t("compare.loadError")));
    });
    return () => { active = false; };
  }, [baseline]);

  const choices = <>
    <option value="">{t("compare.select")}</option>
    {baseline && !runs.some(r => r.run_id === baseline) && <option value={baseline}>{baseline}</option>}
    {runs.map(r => <option key={r.run_id} value={r.run_id}>{runLabel(r)} ({r.status})</option>)}
  </>;
  const leftRun = runs.find((r) => r.run_id === leftId);
  const rightRun = runs.find((r) => r.run_id === rightId);
  const loading = leftLoading || rightLoading;
  const hasData = Boolean(leftData || rightData || leftCurve.length || rightCurve.length);
  const partial = (leftData || leftCurve.length > 0) && (rightData || rightCurve.length > 0)
    && (!leftData || !rightData || !leftCurve.length || !rightCurve.length);

  return (
    <div className={deskPage}>
      <h1 className="flex items-center gap-2 text-2xl font-semibold">
        <GitCompare className="h-5 w-5" aria-hidden="true" /> {t("compare.title")}
      </h1>

      {/* Selectors */}
      <div className="flex flex-col gap-2 sm:flex-row sm:gap-4 sm:items-end rounded-xl border border-border/60 bg-card p-4 shadow-sm">
        <div className="min-w-0 flex-1">
          <label htmlFor="compare-left" className="text-xs text-muted-foreground block mb-1">{i18n.t("compare.baseline")}</label>
          <select id="compare-left" value={leftId} onChange={(e) => setLeftId(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30" title={leftRun?.prompt || leftId}>
            {choices}
          </select>
          {leftMissing && <p role="status" className="mt-1 text-sm text-muted-foreground">{t("compare.noResults")}</p>}
        </div>
        <button
          type="button"
          onClick={() => { setLeftId(rightId); setRightId(leftId); }}
          title={i18n.t("compare.swapRuns")}
          className="self-center sm:self-end sm:mb-1 shrink-0 rounded-md border border-border/60 p-2 text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground"
        >
          <ArrowLeftRight className="h-4 w-4 rotate-90 sm:rotate-0" aria-hidden="true" />
          <span className="sr-only">{i18n.t("compare.swapRuns")}</span>
        </button>
        <div className="min-w-0 flex-1">
          <label htmlFor="compare-right" className="text-xs text-muted-foreground block mb-1">{i18n.t("compare.compare")}</label>
          <select id="compare-right" value={rightId} onChange={(e) => setRightId(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30" title={rightRun?.prompt || rightId}>
            {choices}
          </select>
          {rightMissing && <p role="status" className="mt-1 text-sm text-muted-foreground">{t("compare.noResults")}</p>}
        </div>
      </div>

      {partial && <p role="status" className="text-sm text-muted-foreground">{t("compare.partialResults")}</p>}

      {/* Loading state — show skeletons while a selected run's data is in flight */}
      {loading && !hasData && (
        <div className="space-y-6">
          <div className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
            <h2 className="text-sm font-semibold text-muted-foreground mb-2">{i18n.t("compare.equityDrawdown")}</h2>
            <SkeletonChart height={320} />
          </div>
          <div className="overflow-hidden rounded-xl border border-border/60 bg-card shadow-sm">
            <SkeletonMetrics />
          </div>
        </div>
      )}

      {/* Equity curve overlay */}
      {(leftCurve.length > 0 || rightCurve.length > 0) && (
        <div className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-muted-foreground">{i18n.t("compare.equityOverlay")}</h2>
            <div className="flex gap-1 text-xs" role="group">
              {[
                { id: true, label: i18n.t("compare.rebasedMode") },
                { id: false, label: i18n.t("compare.rawMode") },
              ].map((mode) => (
                <button
                  key={String(mode.id)}
                  type="button"
                  onClick={() => setRebase(mode.id)}
                  className={cn(
                    "rounded-full border px-2.5 py-1 transition-colors",
                    rebase === mode.id
                      ? "border-primary/30 bg-primary/10 font-medium text-primary"
                      : "border-border/60 text-muted-foreground hover:bg-muted/60",
                  )}
                >
                  {mode.label}
                </button>
              ))}
            </div>
          </div>
          <EquityChartOverlay
            chart={chart}
            leftLabel={leftRun ? truncatePrompt(leftRun.prompt, 20) || t("compare.baseline") : t("compare.baseline")}
            rightLabel={rightRun ? truncatePrompt(rightRun.prompt, 20) || t("compare.compare") : t("compare.compare")}
            rebase={rebase}
          />
          {!loading && leftCurve.length > 0 && rightCurve.length > 0 &&
            <SharedWindow key={JSON.stringify([leftId, rightId])} pairs={chart.pairs} />}
        </div>
      )}

      {/* Metrics table */}
      {(leftData || rightData) && (
        <div className="overflow-x-auto rounded-xl border border-border/60 bg-card shadow-sm">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b bg-muted/40 text-[11px] uppercase tracking-wide text-muted-foreground [&_th]:font-medium">
                <th className="text-left px-4 py-2.5 font-medium">{i18n.t("compare.metric")}</th>
                <th className="text-right px-4 py-2.5 font-medium">{i18n.t("compare.baselineCol")}</th>
                <th className="text-right px-4 py-2.5 font-medium">{i18n.t("compare.compareCol")}</th>
                <th className="text-right px-4 py-2.5 font-medium">{i18n.t("compare.delta")}</th>
              </tr>
            </thead>
            <tbody>
              {METRICS.map(({ key, labelKey, type, higherIsBetter }) => {
                const lv = resolveMetric(leftData, key);
                const rv = resolveMetric(rightData, key);
                const diff = diffClass(lv, rv, higherIsBetter);
                // Proportional in-cell bars (colored to match the chart legend)
                // make the winner readable at a glance without parsing numbers.
                const la = Number.isFinite(Number(lv)) ? Math.abs(Number(lv)) : null;
                const ra = Number.isFinite(Number(rv)) ? Math.abs(Number(rv)) : null;
                const maxAbs = Math.max(la ?? 0, ra ?? 0);
                const shareL = la != null && maxAbs > 0 ? la / maxAbs : 0;
                const shareR = ra != null && maxAbs > 0 ? ra / maxAbs : 0;
                const leftWins = diff.verdict === "worse";
                const rightWins = diff.verdict === "better";
                return (
                  <tr key={key} className="border-b last:border-0 hover:bg-muted/40">
                    <td className="px-4 py-2.5 font-medium">{t(labelKey)}</td>
                    <td className="relative px-4 py-2.5 text-right font-mono tabular-nums">
                      {shareL > 0 && (
                        <span
                          aria-hidden="true"
                          className="absolute inset-y-1.5 end-2 rounded-sm"
                          style={{ width: `${shareL * 55}%`, backgroundColor: "var(--chart-compare-a)", opacity: 0.14 }}
                        />
                      )}
                      <span className={cn("relative", leftWins && "font-semibold")}>{fmt(lv, type)}</span>
                    </td>
                    <td className="relative px-4 py-2.5 text-right font-mono tabular-nums">
                      {shareR > 0 && (
                        <span
                          aria-hidden="true"
                          className="absolute inset-y-1.5 end-2 rounded-sm"
                          style={{ width: `${shareR * 55}%`, backgroundColor: "var(--chart-compare-b)", opacity: 0.14 }}
                        />
                      )}
                      <span className={cn("relative", rightWins && "font-semibold")}>{fmt(rv, type)}</span>
                    </td>
                    <td className={cn("px-4 py-2.5 text-right font-mono tabular-nums font-semibold", diff.className)}>
                      {diff.verdict && (
                        <>
                          <span aria-hidden="true">{diff.glyph} </span>
                          <span className="sr-only">
                            {t(`compare.${diff.verdict}`)}
                            {": "}
                          </span>
                        </>
                      )}
                      {diffStr(lv, rv, type)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {!hasData && !loading && !leftId && !rightId && (
        <div className="text-center py-16 text-muted-foreground">
          <ResearchObject shape="compare" />
          <p className="text-sm">{i18n.t("compare.selectTwoRuns")}</p>
        </div>
      )}
    </div>
  );
}
