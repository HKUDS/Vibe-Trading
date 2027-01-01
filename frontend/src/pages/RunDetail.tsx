import { NoMatchingRecords } from "@/components/NoMatchingRecords";
import { AlphaExecution } from "./AlphaStrategyBuilder";
import { downloadBlob } from "@/lib/download";
import i18n from '@/i18n';
import { userError } from "@/lib/presentation/errors";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { usePhoneLayout } from "@/hooks/usePhoneLayout";
import { formatMetricVal, getMetricLabel } from "@/lib/formatters";
import "./mobile-reports.css";
import { useTranslation } from "react-i18next";
import { compareBarTimes, formatBarTime, formatReportTime, useBarTimeMode } from "@/lib/barTime";
import { useLocation, useParams, useNavigate, useSearchParams } from "react-router";
import {
  AlertTriangle,
  ArrowDown,
  ArrowLeft,
  ArrowLeftRight,
  ArrowUp,
  BarChart3,
  Braces,
  CalendarRange,
  CheckCircle2,
  ChevronDown,
  Code2,
  Coins,
  Copy,
  Database,
  Download,
  FileCheck2,
  Fingerprint,
  Gauge,
  List,
  LayoutDashboard,
  Loader2,
  PieChart,
  ShieldCheck,
  Sigma,
  XCircle,
  CircleSlash,
} from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { api, type BacktestMetrics, type EquityPoint, type RebalanceNotesPayload, type RiskXRayPayload, type RunCard, type RunData, type RunDetailParams, type ValidationData } from "@/lib/api";
import {
  annualisationBasis,
  computeAnnualReturns,
  computeMonthlyReturns,
  computeTopDrawdowns,
  initialCapital,
  normalizeEquitySeries,
  reportMetrics,
  reportNumber,
  toDrawdownZones,
} from "@/lib/tearsheet";
import ReactMarkdown from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import { AnnualReturnsChart } from "@/components/charts/AnnualReturnsChart";
import { CandlestickChart } from "@/components/charts/CandlestickChart";
import { EquityChart } from "@/components/charts/EquityChart";
import { MonthlyReturnsHeatmap } from "@/components/charts/MonthlyReturnsHeatmap";
import { TopDrawdownsPanel } from "@/components/charts/TopDrawdownsPanel";
import { RiskDrawdownPanel } from "@/components/charts/RiskDrawdownPanel";
import { LinkedProjects } from "@/components/projects/LinkedProjects";
import { MetricsCard } from "@/components/chat/MetricsCard";
import { ValidationPanel } from "@/components/charts/ValidationPanel";
import { Skeleton, SkeletonMetrics, SkeletonChart } from "@/components/common/Skeleton";
import { ErrorBoundary } from "@/components/common/ErrorBoundary";
import { getStrategyReportIdentity, StrategyResearchDashboard } from "@/components/charts/StrategyResearchDashboard";
import { FactorResearchPanel } from "@/components/charts/FactorResearchPanel";
import { AttributionTab } from "@/components/charts/AttributionTab";
import { LlmUsagePanel } from "@/components/run/LlmUsagePanel";
import { PositionsTab } from "@/components/run/PositionsTab";
import { KeyValueTable, RunCardPanel, RunCardStat, formatRunCardValue } from "@/components/run/RunCard";
import { isDateColumn } from "@/lib/positions";
import { personalMarketLabel, runTrades, useReportStatus } from "@/lib/runReports";

const rehypePlugins = [rehypeHighlight];

type Tab = "dashboard" | "chart" | "tearsheet" | "trades" | "positions" | "attribution" | "runCard" | "llmUsage" | "code" | "validation" | "studio" | "factor";
type ChartPayload = Pick<RunData, "price_series" | "indicator_series" | "trade_markers">;
type ChartCache = Record<string, ChartPayload>;
type ChartLoadProgress = { done: number; total: number };

function downloadCsv(filename: string, csvContent: string) {
  const blob = new Blob(["\uFEFF" + csvContent], { type: "text/csv;charset=utf-8;" });
  downloadBlob(blob, filename);
}

function escapeCsvField(value: unknown): string {
  const str = String(value ?? "");
  if (str.includes(",") || str.includes('"') || str.includes("\n")) {
    return `"${str.replace(/"/g, '""')}"`;
  }
  return str;
}

function buildTradesCsv(trades: Array<Record<string, string>>): string {
  if (trades.length === 0) return "";
  const keys = [...new Set(trades.flatMap(Object.keys))];
  const header = keys.map(escapeCsvField).join(",");
  const rows = trades.map(tr => keys.map(k => escapeCsvField(tr[k])).join(","));
  return [header, ...rows].join("\n");
}

function buildMetricsCsv(metrics: BacktestMetrics): string {
  const header = "metric,value";
  const rows = Object.entries(metrics).map(([k, v]) => `${escapeCsvField(k)},${escapeCsvField(v)}`);
  return [header, ...rows].join("\n");
}

function cacheFromRun(run: RunData | null, requestedSymbol?: string): ChartCache {
  if (!run?.price_series) return {};
  const cache: ChartCache = {};
  const markerRows = run.trade_markers || [];
  for (const [symbol, bars] of Object.entries(run.price_series)) {
    cache[symbol] = {
      price_series: { [symbol]: bars },
      indicator_series: run.indicator_series?.[symbol] ? { [symbol]: run.indicator_series[symbol] } : {},
      trade_markers: markerRows.filter((marker) => !marker.code || marker.code === symbol),
    };
  }
  if (requestedSymbol && !cache[requestedSymbol]) {
    cache[requestedSymbol] = { price_series: {}, indicator_series: {}, trade_markers: [] };
  }
  return cache;
}

function yieldToBrowser(): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, 0);
  });
}

export function RunDetail() {
  const phoneLayout = usePhoneLayout();
  const { runId } = useParams<{ runId: string }>();
  const [searchParams] = useSearchParams();
  const version = searchParams.get("version") ?? undefined;
  const variant = searchParams.get("variant") ?? undefined;
  const scope = useMemo(() => version != null || variant ? {version, variant} : undefined, [version, variant]);
  const reportPin = searchParams.get("report_sha256") ?? undefined;
  const tabScope = useMemo(
    () => reportPin == null ? scope : { ...scope, report_sha256: reportPin },
    [scope, reportPin],
  );
  const requestedInitialTab: Tab = searchParams.get("view")==="tearsheet"?"tearsheet":searchParams.get("view") === "dashboard" ? "dashboard" : "chart";
  const navigate = useNavigate();
  const { key } = useLocation();
  function goBack() {
    if (key === "default") void navigate("/reports", { replace: true });
    else void navigate(-1);
  }
  const { t } = useTranslation();
  const reportStatus = useReportStatus();
  const [run, setRun] = useState<RunData | null>(null);
  const [failure, setFailure] = useState<{ cause: unknown }>();
  const [reload, setReload] = useState(0);
  const code = usePanelRead(useCallback(() => {
    if (!runId) return Promise.resolve({});
    return scope ? api.getRunCode(runId, reportPin, scope) : api.getRunCode(runId, reportPin);
  }, [runId, reportPin, scope]));
  // The prompt header sits above the scrollable body (flex-1 min-h-0
  // overflow-auto), so an unclamped multi-paragraph prompt eats most of the
  // viewport and leaves almost no room for the tabs/dashboard below it.
  const [promptExpanded, setPromptExpanded] = useState(false);
  const [tab, setTab] = useState<Tab>(requestedInitialTab);
  const [loading, setLoading] = useState(true);
  const [selectedSymbol, setSelectedSymbol] = useState("");
  const [chartPickerSymbol, setChartPickerSymbol] = useState("");
  const [selectedSymbols, setSelectedSymbols] = useState<string[]>([]);
  const [chartCache, setChartCache] = useState<ChartCache>({});
  const [chartLoadingSymbols, setChartLoadingSymbols] = useState<Record<string, boolean>>({});
  const [bulkChartLoading, setBulkChartLoading] = useState(false);
  const [bulkChartProgress, setBulkChartProgress] = useState<ChartLoadProgress>({ done: 0, total: 0 });
  const chartCacheRef = useRef<ChartCache>({});
  const cancelBulkChartLoadRef = useRef(false);
  const runGenerationRef = useRef(0);

  const hasValidation = !!run?.validation;
  const displayedMetrics = useMemo(() => run && reportMetrics(run), [run]);
  const observations = run?.artifacts_equity_csv?.length ?? 0;
  const basis = run && annualisationBasis(run);
  const shortSample = !basis || observations < basis;
  const hasRunCard = !!run?.run_card;
  const hasStudio = !!run?.risk_xray || !!run?.rebalance_notes;
  const hasTearsheet = (run?.artifacts_equity_csv?.length ?? 0) > 0 || (run?.equity_curve?.length ?? 0) > 0;
  const hasFactor = !!run?.has_factor_artifacts;
  const hasAttribution = (run?.artifacts_equity_csv?.length ?? 0) > 0;
  const hasPositions = !!run?.artifacts_positions_csv?.some(
    (row) => Object.keys(row).some((key) => !isDateColumn(key)),
  );
  const hasLlmUsage = !!run?.llm_usage?.totals;
  const TABS: { id: Tab; label: string; icon: typeof BarChart3; hidden?: boolean }[] = [
    { id: "dashboard", label: i18n.t("runDetail.dashboard"), icon: LayoutDashboard },
    { id: "chart", label: i18n.t("runDetail.chart"), icon: BarChart3 },
    { id: "tearsheet", label: i18n.t("runDetail.tearsheet"), icon: CalendarRange, hidden: !hasTearsheet },
    { id: "trades", label: i18n.t("runDetail.trades"), icon: List },
    { id: "positions", label: i18n.t("runDetail.positions.tab"), icon: PieChart, hidden: !hasPositions },
    { id: "attribution", label: i18n.t("runDetail.attribution"), icon: ArrowLeftRight, hidden: !hasAttribution },
    { id: "factor", label: i18n.t("runDetail.factor"), icon: Sigma, hidden: !hasFactor },
    { id: "studio", label: i18n.t("runDetail.studio"), icon: Gauge, hidden: !hasStudio },
    { id: "validation", label: i18n.t("runDetail.validation"), icon: ShieldCheck, hidden: !hasValidation },
    { id: "runCard", label: i18n.t("runDetail.runCard"), icon: FileCheck2, hidden: !hasRunCard },
    { id: "llmUsage", label: i18n.t("runDetail.llmUsage.tab"), icon: Coins, hidden: !hasLlmUsage },
    { id: "code", label: i18n.t("runDetail.code"), icon: Code2 },
  ];

  useEffect(() => {
    const generation = ++runGenerationRef.current;
    cancelBulkChartLoadRef.current = true;
    setRun(null);
    setFailure(undefined);
    setPromptExpanded(false);
    setTab(requestedInitialTab);
    setLoading(true);
    setSelectedSymbol("");
    setChartPickerSymbol("");
    setSelectedSymbols([]);
    chartCacheRef.current = {};
    setChartCache({});
    setChartLoadingSymbols({});
    setBulkChartLoading(false);
    setBulkChartProgress({ done: 0, total: 0 });

    if (!runId) {
      setLoading(false);
      return;
    }

    const requestedRunId = runId;
    api.getRun(requestedRunId, { chart_payload: "summary", report_sha256: reportPin, ...scope }).then(r => {
      if (runGenerationRef.current !== generation) return;
      setRun(r);
      if (r?.run_card?.schema_version === "personal-v1" && requestedInitialTab === "chart") {
        setTab("runCard");
      }
      const firstSymbol = r?.chart_symbols?.[0] || Object.keys(r?.price_series || {})[0] || "";
      setSelectedSymbol(firstSymbol);
      setChartPickerSymbol(firstSymbol);
      setSelectedSymbols(firstSymbol ? [firstSymbol] : []);
      const initialCache = cacheFromRun(r, firstSymbol);
      chartCacheRef.current = initialCache;
      setChartCache(initialCache);
      if (firstSymbol && !initialCache[firstSymbol]?.price_series?.[firstSymbol]?.length) {
        void loadChartSymbol(firstSymbol, requestedRunId, generation);
      }
    }).catch((cause: unknown) => {
      if (runGenerationRef.current === generation) setFailure({ cause });
    }).finally(() => {
      if (runGenerationRef.current === generation) setLoading(false);
    });

    return () => {
      cancelBulkChartLoadRef.current = true;
      if (runGenerationRef.current === generation) runGenerationRef.current += 1;
    };
  }, [runId, requestedInitialTab, reportPin, scope, reload]);

  if (loading) {
    return (
      <div className="report-detail-loading p-8 space-y-4">
        <Skeleton className="h-6 w-48" />
        <SkeletonMetrics />
        <SkeletonChart height={400} />
      </div>
    );
  }
  if (!run) {
    const cause = failure?.cause;
    const status = cause instanceof Error && "status" in cause ? cause.status : undefined;
    const stale = (reportPin != null || scope) && (status === 404 || status === 409);
    const message = stale ? t("projects.changedEvidence")
      : !failure || status === 404 ? t("runDetail.runNotFound") : t("compare.loadError");
    return <div className="p-8 space-y-2">
      <ReadFailure message={userError(cause, message)} retry={() => setReload(n => n + 1)} />
      <button
        onClick={goBack}
        className="text-sm text-primary hover:underline inline-flex items-center gap-1.5"
      >
        <ArrowLeft className="h-3.5 w-3.5 rtl:rotate-180" /> {i18n.t("runDetail.goBack")}
      </button>
    </div>;
  }

  const ok = ["success", "done", "completed", "complete"].includes(run.status);
  const cancelled = run.status === "cancelled";
  const reportIdentity = getStrategyReportIdentity(run);
  const allTrades = runTrades(run);

  async function loadChartSymbol(
    symbol: string,
    requestedRunId = runId,
    generation = runGenerationRef.current,
  ) {
    if (!requestedRunId || !symbol || runGenerationRef.current !== generation) return;
    if (chartCacheRef.current[symbol]?.price_series?.[symbol]?.length) return;
    setChartLoadingSymbols((prev) => ({ ...prev, [symbol]: true }));
    try {
      const nextRun = await api.getRun(requestedRunId, { chart_symbol: symbol, report_sha256: reportPin, ...scope });
      if (runGenerationRef.current !== generation) return;
      const nextCache = cacheFromRun(nextRun, symbol);
      const mergedCache = { ...chartCacheRef.current, ...nextCache };
      chartCacheRef.current = mergedCache;
      setChartCache(mergedCache);
      setRun((prev) => prev ? {
        ...prev,
        chart_symbols: nextRun.chart_symbols?.length ? nextRun.chart_symbols : prev.chart_symbols,
        equity_curve: nextRun.equity_curve?.length ? nextRun.equity_curve : prev.equity_curve,
        trade_log: nextRun.trade_log?.length ? nextRun.trade_log : prev.trade_log,
      } : nextRun);
    } catch (error) {
      if (reportPin == null && !scope) throw error;
      if (runGenerationRef.current === generation) setRun(null);
    } finally {
      if (runGenerationRef.current === generation) {
        setChartLoadingSymbols((prev) => {
          const next = { ...prev };
          delete next[symbol];
          return next;
        });
      }
    }
  }

  async function handleAddChartSymbol(symbol: string) {
    if (!symbol) return;
    setSelectedSymbol(symbol);
    setChartPickerSymbol(symbol);
    setSelectedSymbols((prev) => prev.includes(symbol) ? prev : [...prev, symbol]);
    await loadChartSymbol(symbol);
  }

  async function handleCurrentChartOnly(symbol: string) {
    if (!symbol) return;
    setSelectedSymbol(symbol);
    setChartPickerSymbol(symbol);
    setSelectedSymbols([symbol]);
    await loadChartSymbol(symbol);
  }

  function handleRemoveChartSymbol(symbol: string) {
    const nextSymbols = selectedSymbols.filter((item) => item !== symbol);
    setSelectedSymbols(nextSymbols);
    if (selectedSymbol === symbol) {
      const fallback = nextSymbols[0] || run?.chart_symbols?.[0] || "";
      setSelectedSymbol(fallback);
      setChartPickerSymbol(fallback);
    }
  }

  async function handleLoadAllChartSymbols() {
    const symbols = run?.chart_symbols || [];
    if (symbols.length === 0 || bulkChartLoading) return;
    const generation = runGenerationRef.current;
    const requestedRunId = runId;
    cancelBulkChartLoadRef.current = false;
    setBulkChartLoading(true);
    setBulkChartProgress({ done: 0, total: symbols.length });
    try {
      for (let index = 0; index < symbols.length; index += 1) {
        if (cancelBulkChartLoadRef.current || runGenerationRef.current !== generation) break;
        const symbol = symbols[index];
        setSelectedSymbol(symbol);
        setChartPickerSymbol(symbol);
        setSelectedSymbols((prev) => prev.includes(symbol) ? prev : [...prev, symbol]);
        await loadChartSymbol(symbol, requestedRunId, generation);
        if (runGenerationRef.current !== generation) break;
        setBulkChartProgress({ done: index + 1, total: symbols.length });
        await yieldToBrowser();
      }
    } finally {
      if (runGenerationRef.current === generation) setBulkChartLoading(false);
    }
  }

  function handleCancelLoadAllCharts() {
    cancelBulkChartLoadRef.current = true;
  }

  const contextControls = <>
        {run.prompt && (
          <div>
            <p className={cn("text-sm text-muted-foreground whitespace-pre-wrap", !promptExpanded && "line-clamp-3")}>
              {run.prompt}
            </p>
            <button
              type="button"
              aria-expanded={promptExpanded}
              onClick={() => setPromptExpanded((v) => !v)}
              className="mt-1 text-xs text-primary hover:underline"
            >
              {promptExpanded ? t("runDetail.showLessPrompt") : t("runDetail.showFullPrompt")}
            </button>
          </div>
        )}
        {!variant && runId && run.run_card?.alpha_portfolio && (
          <AlphaExecution portfolio={run.run_card.alpha_portfolio}
            onStudy={() => navigate(`/research-lab?run=${encodeURIComponent(runId)}${reportPin ? "&report_sha256=" + encodeURIComponent(reportPin) : ""}`)} />
        )}
        {!variant && runId && (run.metrics || run.run_card?.schema_version === "personal-v1") && (
          <button type="button" className="text-sm font-medium text-primary hover:underline"
            onClick={() => navigate(`/paper-trading?run=${encodeURIComponent(runId)}${reportPin ? "&report_sha256=" + encodeURIComponent(reportPin) : ""}`)}>
            {t("paper.fromRun")}
          </button>
        )}
        {!scope && runId && reportPin && <Compatibility run={runId} report={reportPin} />}
        {!variant && runId && <LinkedProjects runId={runId} allowLink reportPin={reportPin} />}
  </>;
  const sampleNote = <>
        {displayedMetrics && observations > 0 && (
          <p className={cn("text-xs", shortSample ? "text-warning" : "text-muted-foreground")}>
            {t("reports.sample", {count: observations})}
            {basis ? " · " + t("reports.basis", {count: basis}) : ""}
            {shortSample && " · " + t("reports.short")}
          </p>
        )}
  </>;
  const tabNavigation = (
          <div role="tablist" className={phoneLayout ? "report-detail-tabs" : "flex flex-wrap items-center gap-1"}>
            {TABS.filter(tabItem => !tabItem.hidden).map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                role="tab"
                aria-selected={tab === id}
                onClick={() => setTab(id)}
                className={cn(
                  "flex items-center gap-1.5 px-3 py-1.5 rounded-md text-sm transition-colors",
                  tab === id ? "bg-primary/10 text-primary font-medium" : "text-muted-foreground hover:bg-muted/60"
                )}
              >
                <Icon className="h-3.5 w-3.5" aria-hidden="true" /> {label}
              </button>
            ))}
          </div>
  );
  const downloads = (
          <div className={phoneLayout ? "report-detail-downloads" : "ml-auto flex flex-wrap gap-1"}>
            {allTrades.length > 0 && (
              <button
                onClick={() => downloadCsv(`trades_${runId}.csv`, buildTradesCsv(allTrades))}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs text-muted-foreground hover:bg-muted/60 transition-colors"
                title={i18n.t("runDetail.downloadTradesCsv")}
              >
                <Download className="h-3.5 w-3.5" /> {i18n.t("runDetail.downloadTradesCsv")}
              </button>
            )}
            {run.metrics && (
              <button
                onClick={() => downloadCsv(`metrics_summary_${runId}.csv`, buildMetricsCsv(run.metrics!))}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs text-muted-foreground hover:bg-muted/60 transition-colors"
                title={i18n.t("runDetail.downloadMetricsCsv")}
              >
                <Download className="h-3.5 w-3.5" /> {i18n.t("runDetail.downloadMetricsCsv")}
              </button>
            )}
          </div>
  );
  const primaryMetrics = displayedMetrics ? ["total_return", "max_drawdown", "sharpe", "annual_return", "win_rate", "trade_count", "final_value"]
    .flatMap(key => {
      const value = displayedMetrics[key];
      return value == null ? [] : [{ key, value }];
    }).slice(0, 3) : [];

  return (
    <div className={cn("report-detail flex flex-col", phoneLayout ? "min-h-full" : "h-full")}>
      {phoneLayout ? <header className="report-detail-header">
        <div className="report-detail-heading">
          <button type="button" onClick={() => navigate(-1)} aria-label={t("runDetail.goBack")} className="report-back">
            <ArrowLeft className="size-5 rtl:rotate-180" aria-hidden />
          </button>
          <div className="min-w-0 flex-1">
            <h1>{reportIdentity.title}</h1>
            <p className={cn("report-detail-status", ok && "text-success")}>
              {ok && <CheckCircle2 className="size-3.5" aria-hidden />}
              {reportStatus(run.status)}
              {reportIdentity.strategyInferred && <span>{t("runDashboard.strategyInferred")}</span>}
            </p>
          </div>
        </div>
        {sampleNote}
        {primaryMetrics.length > 0 && <dl className="report-primary-metrics">
          {primaryMetrics.map(({ key, value }) => <div key={key}>
            <dt>{getMetricLabel(key)}</dt><dd>{formatMetricVal(key, value)}</dd>
          </div>)}
        </dl>}
        <details className="report-detail-options">
          <summary>{t("agent.moreOptions")}<ChevronDown className="size-3.5" aria-hidden /></summary>
          <div className="report-detail-context">
            <p className="break-all font-mono text-xs text-muted-foreground"><bdi>{runId}{variant && " / " + variant}</bdi>
              {run.elapsed_seconds != null && run.elapsed_seconds > 0 && <span className="ms-2">{run.elapsed_seconds.toFixed(1)}s</span>}
            </p>
            {contextControls}
            {displayedMetrics && <MetricsCard neutral={shortSample || !run.metrics} metrics={displayedMetrics} />}
            {downloads}
          </div>
        </details>
        {tabNavigation}
      </header> : <div className="border-b border-border/60 p-4 space-y-3">
        <div className="flex items-center gap-3">
          <button
            onClick={goBack}
            className="p-1 rounded-md hover:bg-muted/60 transition-colors text-muted-foreground hover:text-foreground"
            title={i18n.t("runDetail.goBack")}
          >
            <ArrowLeft className="h-4 w-4" />
          </button>
          {ok ? (
            <>
              <CheckCircle2 className="h-5 w-5 text-success" aria-hidden="true" />
              <span className="sr-only">{t("deskRun.status.completed")}</span>
            </>
          ) : cancelled ? (
            <>
              <CircleSlash className="h-5 w-5 text-muted-foreground" aria-hidden="true" />
              <span className="sr-only">{t("deskRun.status.cancelled")}</span>
            </>
          ) : ["failed", "error"].includes(run.status) ? (
            <>
              <XCircle className="h-5 w-5 text-danger" aria-hidden="true" />
              <span className="sr-only">{t("deskRun.status.failed")}</span>
            </>
          ) : (
            <span className="rounded border px-2 py-1 text-xs text-muted-foreground">
              {reportStatus(run.status)}
            </span>
          )}
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="truncate text-xl font-semibold tracking-tight">{reportIdentity.title}</h1>
              {reportIdentity.strategyInferred && (
                <span className="inline-flex items-center gap-1 rounded-full border border-[#ff8a3d]/30 bg-[#ff8a3d]/10 px-2 py-0.5 text-[11px] text-[#c25a14]">
                  {t("runDashboard.strategyInferred")}
                </span>
              )}
            </div>
            <p className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.12em] text-muted-foreground">RUN {runId}{variant && " / " + variant}</p>
          </div>
          {run.elapsed_seconds != null && run.elapsed_seconds > 0 && <span className="text-xs text-muted-foreground">{run.elapsed_seconds.toFixed(1)}s</span>}
        </div>
        {contextControls}
        {sampleNote}
        {displayedMetrics && <MetricsCard neutral={shortSample || !run.metrics} metrics={displayedMetrics} />}

        <div className="flex flex-wrap items-center gap-1">
          {tabNavigation}

          {downloads}
        </div>
      </div>}

      <div className={phoneLayout ? "report-detail-content" : "flex-1 overflow-auto"}>
        <ErrorBoundary>
          {tab === "dashboard" && <div className="p-4"><StrategyResearchDashboard run={run} /></div>}
          {tab === "chart" && (
            <ChartTab
              run={run}
              chartPickerSymbol={chartPickerSymbol}
              selectedSymbols={selectedSymbols}
              chartCache={chartCache}
              loadingSymbols={chartLoadingSymbols}
              bulkLoading={bulkChartLoading}
              bulkProgress={bulkChartProgress}
              onPickSymbol={setChartPickerSymbol}
              onAddSymbol={handleAddChartSymbol}
              onCurrentOnly={handleCurrentChartOnly}
              onRemoveSymbol={handleRemoveChartSymbol}
              onLoadAll={handleLoadAllChartSymbols}
              onCancelLoadAll={handleCancelLoadAllCharts}
            />
          )}
          {tab === "tearsheet" && hasTearsheet && <TearsheetTab run={run} />}
          {tab === "trades" && <TradesTab key={run.run_id} run={run} />}
          {tab === "positions" && hasPositions && <PositionsTab run={run} scope={tabScope} />}
          {tab === "attribution" && hasAttribution && runId && <AttributionTab scope={tabScope} runId={runId} run={run} />}
          {tab === "factor" && run.has_factor_artifacts && runId && <FactorTab scope={tabScope} runId={runId} />}
          {tab === "validation" && run.validation && <ValidationPanel data={run.validation} />}
          {tab === "studio" && hasStudio && (
            <StudioTab xray={run.risk_xray} notes={run.rebalance_notes} />
          )}
          {tab === "runCard" && run.run_card && <RunCardTab card={run.run_card} />}
          {tab === "llmUsage" && run.llm_usage && <LlmUsagePanel usage={run.llm_usage} />}
          {tab === "code" && (code.error ? <ReadFailure message={code.error} retry={code.retry} />
            : code.data ? <CodeTab code={code.data} /> : <SkeletonChart height={200} />)}
        </ErrorBoundary>
      </div>
    </div>
  );
}

function RunCardTab({ card }: { card: RunCard }) {
  const { t } = useTranslation();
  const backtest = card.backtest || {};
  const reproducibility = card.reproducibility || {};
  const metrics = card.metrics || {};
  // Rendered as JSON: a dict or list value would otherwise collapse - an empty
  // list formats as a blank cell, which reads as "missing" rather than "none".
  const structuredMetrics = Object.fromEntries(
    Object.entries(card.structured_metrics || {}).map(([key, value]) => [key, JSON.stringify(value)]),
  );
  const artifacts = card.artifacts || [];
  const warnings = card.warnings || [];
  const dataSources = card.data_sources || [];

  return (
    <div className="p-4 space-y-4">
      <div className="grid gap-3 md:grid-cols-4">
        <RunCardStat label={i18n.t("runDetail.schema")} value={card.schema_version || i18n.t("runDetail.unknown" as any)} />
        <RunCardStat label={i18n.t("runDetail.generated")} value={formatRunCardValue(card.generated_at)} />
        <RunCardStat label={i18n.t("runDetail.dataSources")} value={dataSources.length ? dataSources.join(", ") : i18n.t("runDetail.noneRecorded" as any)} />
        <RunCardStat label={i18n.t("runDetail.warnings")} value={String(warnings.length)} tone={warnings.length ? "warning" : "normal"} />
      </div>

      {warnings.length > 0 && (
        <section className="rounded-xl border border-warning/25 bg-warning/5 p-4 shadow-sm">
          <div className="mb-2 flex items-center gap-2 text-sm font-medium text-warning">
            <AlertTriangle className="h-4 w-4" />
            {i18n.t("runDetail.warnings")}
          </div>
          <ul className="space-y-1 text-xs text-muted-foreground">
            {warnings.map((warning, index) => <li key={index}>{warning}</li>)}
          </ul>
        </section>
      )}

      <div className="grid gap-4 xl:grid-cols-2">
        <RunCardPanel title={i18n.t("runDetail.backtestSummary")} icon={Database}>
          <KeyValueTable data={backtest} empty={i18n.t("runDetail.noBacktestSummary")} />
        </RunCardPanel>
        <RunCardPanel title={i18n.t("runDetail.reproducibility")} icon={Fingerprint}>
          <KeyValueTable data={reproducibility} empty={i18n.t("runDetail.noReproducibilityHashes")} monospaceValues />
        </RunCardPanel>
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <RunCardPanel title={i18n.t("runDetail.metrics")} icon={BarChart3}>
          <KeyValueTable data={metrics} empty={i18n.t("runDetail.noScalarMetrics")} />
        </RunCardPanel>
        <RunCardPanel title={i18n.t("runDetail.validationPayload")} icon={ShieldCheck}>
          {card.validation ? (
            hasStructuredValidation(card.validation) ? (
              <ValidationPanel data={card.validation as unknown as ValidationData} compact />
            ) : (
              <pre className="max-h-80 overflow-auto rounded-md bg-muted/40 p-3 text-xs leading-relaxed">
                {JSON.stringify(card.validation, null, 2)}
              </pre>
            )
          ) : (
            <p className="text-sm text-muted-foreground">{i18n.t("runDetail.noValidationPayload")}</p>
          )}
        </RunCardPanel>
      </div>

      <RunCardPanel title={i18n.t("runDetail.structuredMetrics")} icon={Braces}>
        <KeyValueTable data={structuredMetrics} empty={i18n.t("runDetail.noStructuredMetrics")} monospaceValues />
      </RunCardPanel>

      <RunCardPanel title={t("runDetail.trust.executionRecords")} icon={List}>
        <p className="mb-3 text-xs text-muted-foreground">{t("runDetail.trust.executionDescription")}</p>
        {card.tool_traces?.length ? (
          <ol className="space-y-3">
            {card.tool_traces.map((trace, index) => (
              <li key={`${index}-${trace.started_at}`} className="rounded-lg border border-border/60 p-3">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm font-medium">{t(`runDetail.trust.tools.${trace.tool}`)}</span>
                  <span className={cn("rounded-md px-2 py-1 text-xs", trace.status === "ok" ? "bg-success/10 text-success" : trace.status === "error" ? "bg-danger/10 text-danger" : "bg-muted text-muted-foreground")}>
                    {t(`runDetail.trust.status.${trace.status}`)}
                  </span>
                </div>
                <dl className="grid gap-3 text-xs sm:grid-cols-2">
                  <div><dt className="text-muted-foreground">{t("runDetail.trust.startedAt")}</dt><dd className="mt-1 break-all"><time dateTime={trace.started_at}>{trace.started_at || t("runDetail.noneRecorded")}</time></dd></div>
                  <div><dt className="text-muted-foreground">{t("runDetail.trust.endedAt")}</dt><dd className="mt-1 break-all"><time dateTime={trace.ended_at}>{trace.ended_at || t("runDetail.noneRecorded")}</time></dd></div>
                  <div><dt className="text-muted-foreground">{t("runDetail.trust.argsHash")}</dt><dd className="mt-1 break-all font-mono" dir="ltr">{trace.args_hash || t("runDetail.noneRecorded")}</dd></div>
                  <div><dt className="text-muted-foreground">{t("runDetail.trust.resultHash")}</dt><dd className="mt-1 break-all font-mono" dir="ltr">{trace.result_hash || t("runDetail.noneRecorded")}</dd></div>
                </dl>
              </li>
            ))}
          </ol>
        ) : <p className="text-sm text-muted-foreground">{t("runDetail.trust.noExecutionRecords")}</p>}
      </RunCardPanel>

      <RunCardPanel title={t("runDetail.trust.metricEvidence")} icon={FileCheck2}>
        <p className="mb-3 text-xs text-muted-foreground">{t("runDetail.trust.evidenceDescription")}</p>
        {card.citations?.length ? (
          <ul className="space-y-3">
            {card.citations.map((citation, index) => (
              <li key={`${index}-${citation.metric}`} className="rounded-lg border border-border/60 p-3">
                <dl className="grid gap-3 text-xs sm:grid-cols-2">
                  <div><dt className="text-muted-foreground">{t("runDetail.trust.metric")}</dt><dd className="mt-1 break-all font-mono">{citation.metric}</dd></div>
                  <div><dt className="text-muted-foreground">{t("runDetail.trust.artifact")}</dt><dd className="mt-1 break-all font-mono" dir="ltr">{citation.artifact_id}</dd></div>
                  <div><dt className="text-muted-foreground">{t("runDetail.trust.column")}</dt><dd className="mt-1 break-all font-mono">{citation.column}</dd></div>
                  <div><dt className="text-muted-foreground">{t("runDetail.trust.row")}</dt><dd className="mt-1 font-mono">{citation.row}</dd></div>
                  <div className="sm:col-span-2"><dt className="text-muted-foreground">{t("runDetail.trust.artifactHash")}</dt><dd className="mt-1 break-all font-mono" dir="ltr">{citation.sha256 || t("runDetail.noneRecorded")}</dd></div>
                </dl>
              </li>
            ))}
          </ul>
        ) : <p className="text-sm text-muted-foreground">{t("runDetail.trust.noMetricEvidence")}</p>}
      </RunCardPanel>

      <RunCardPanel title={i18n.t("runDetail.artifactChecksums")} icon={FileCheck2}>
        {artifacts.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b bg-muted/40 text-left text-[11px] uppercase tracking-wide text-muted-foreground [&_th]:font-medium">
                  <th className="py-2 ps-4 pr-4">{i18n.t("runDetail.path")}</th>
                  <th className="py-2 pr-4">{i18n.t("runDetail.size")}</th>
                  <th className="py-2">{i18n.t("runDetail.sha256")}</th>
                </tr>
              </thead>
              <tbody>
                {artifacts.map((artifact) => (
                  <tr key={`${artifact.path}-${artifact.sha256}`} className="border-b last:border-0 hover:bg-muted/40">
                    <td className="py-2 ps-4 pr-4 font-mono text-xs">{artifact.path}</td>
                    <td className="py-2 pr-4 font-mono tabular-nums text-muted-foreground">{formatBytes(artifact.size_bytes)}</td>
                    <td className="py-2 font-mono text-xs text-muted-foreground">{shortHash(artifact.sha256)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">{i18n.t("runDetail.noArtifactChecksums")}</p>
        )}
      </RunCardPanel>
    </div>
  );
}

function fmtPct(v: number | undefined, digits = 1): string {
  if (v === undefined || Number.isNaN(v)) return "-";
  return `${(v * 100).toFixed(digits)}%`;
}

function StudioTab({ xray, notes }: { xray?: RiskXRayPayload; notes?: RebalanceNotesPayload }) {
  const timeMode = useBarTimeMode();
  const concentration = xray?.concentration || {};
  const volatility = xray?.volatility || {};
  const drawdown = xray?.drawdown || {};
  const weights = xray?.inputs?.weights || {};
  const weightEntries = Object.entries(weights).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]));
  const summary = notes?.summary;
  const rebalances = notes?.rebalances || [];

  return (
    <div className="space-y-4">
      {xray && (
        <RunCardPanel title={i18n.t("runDetail.riskXray")} icon={Gauge}>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <RunCardStat label={i18n.t("runDetail.hhi")} value={concentration.hhi !== undefined ? concentration.hhi.toFixed(3) : "-"} />
            <RunCardStat label={i18n.t("runDetail.effectiveN")} value={concentration.effective_n !== undefined ? concentration.effective_n.toFixed(1) : "-"} />
            <RunCardStat label={i18n.t("runDetail.annualizedVol")} value={fmtPct(volatility.annualized_vol)} />
            <RunCardStat label={i18n.t("runDetail.maxDrawdown")} value={fmtPct(drawdown.max_drawdown)} />
          </div>
          {weightEntries.length > 0 && (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b bg-muted/40 text-left text-[11px] uppercase tracking-wide text-muted-foreground [&_th]:font-medium">
                    <th className="py-2 ps-4 pr-4">{i18n.t("runDetail.symbol")}</th>
                    <th className="py-2 pr-4">{i18n.t("runDetail.weight")}</th>
                  </tr>
                </thead>
                <tbody>
                  {weightEntries.map(([sym, w]) => (
                    <tr key={sym} className="border-b last:border-0 hover:bg-muted/40">
                      <td className="py-1.5 ps-4 pr-4 font-mono text-xs">{sym}</td>
                      <td className="py-1.5 pr-4 font-mono tabular-nums">{fmtPct(w)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <RiskDrawdownPanel episodes={drawdown.episodes} />
          {(xray.warnings || []).length > 0 && (
            <p className="mt-2 text-xs text-warning">{(xray.warnings || []).join("; ")}</p>
          )}
        </RunCardPanel>
      )}

      {notes && summary && (
        <RunCardPanel title={i18n.t("runDetail.rebalanceNotes")} icon={Gauge}>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <RunCardStat label={i18n.t("runDetail.rebalanceCount")} value={String(summary.target_change_count ?? summary.rebalance_count ?? 0)} />
            <RunCardStat label={i18n.t("runDetail.rebalanceExecuted")} value={String(summary.rebalance_executed_fills ?? "-")} />
            <RunCardStat label={i18n.t("runDetail.rebalanceRealizedTurnover")} value={fmtPct(summary.rebalance_realized_turnover ?? 0)} />
            <RunCardStat label={i18n.t("runDetail.turnoverMean")} value={fmtPct(summary.turnover_mean)} />
            <RunCardStat label={i18n.t("runDetail.turnoverMax")} value={fmtPct(summary.turnover_max)} />
            <RunCardStat label={i18n.t("runDetail.largestRebalance")} value={summary.largest_rebalance_date ? formatBarTime(summary.largest_rebalance_date, timeMode) : "-"} />
          </div>
          {rebalances.length > 0 && (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b bg-muted/40 text-left text-[11px] uppercase tracking-wide text-muted-foreground [&_th]:font-medium">
                    <th className="py-2 ps-4 pr-4">{i18n.t("runDetail.date")}</th>
                    <th className="py-2 pr-4">{i18n.t("runDetail.turnover")}</th>
                    <th className="py-2 pr-4">{i18n.t("runDetail.entries")}</th>
                    <th className="py-2">{i18n.t("runDetail.exits")}</th>
                  </tr>
                </thead>
                <tbody>
                  {rebalances.map((r) => (
                    <tr key={r.date} className="border-b last:border-0 hover:bg-muted/40">
                      <td className="py-1.5 ps-4 pr-4 font-mono text-xs">{formatBarTime(r.date, timeMode)}</td>
                      <td className="py-1.5 pr-4 font-mono tabular-nums">{fmtPct(r.turnover)}</td>
                      <td className="py-1.5 pr-4 text-xs">{(r.entries || []).map((e) => e.code).join(", ") || "-"}</td>
                      <td className="py-1.5 text-xs">{(r.exits || []).map((e) => e.code).join(", ") || "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </RunCardPanel>
      )}
    </div>
  );
}

import {Compatibility} from "@/components/projects/PanelTools"
import {request as readAnnotation} from "@/lib/api";
import {list as chartList,obj as chartObj,type Data as AnnotationData} from "@/components/projects/researchInputs"
import {WindowQuestion} from "@/components/projects/SelectionDraft";
function TearsheetTab({ run }: { run: RunData }) {
  const [query]=useSearchParams(),{runId}=useParams();
  const [annotation,mark]=useState<{day:string;text:string}>();
  useEffect(()=>{
    const idea=query.get("idea"),ref=query.get("annotation");
    let active=true;mark(undefined)
    if(idea&&ref)readAnnotation<AnnotationData>("/api/projects/ideas/"+encodeURIComponent(idea)+"/research").then(data=>{
      const docs=chartList(data.documents).filter(d=>d.schema==="chart-note/v1"&&d.idea_id===idea);
      const note=chartObj(docs.find(d=>d.revision===ref)?.document),r=chartObj(note.result),a=chartObj(note.input);
      if (active && r.run === runId && r.report === query.get("report_sha256") &&
          a.start === query.get("start") && a.end === query.get("end") && r.status !== "pause") {
        const count = typeof a.threshold === "number" && Array.isArray(r.hits)
          ? ` · ${i18n.t("casebook.hitCount")} ${r.hits.length}` : "";
        mark({ day: String(a.day), text: String(a.text) + count });
      }
    }).catch(() => { if (active) mark(undefined); })
    return ()=>{active=false}
  },[query,runId]);
  const [range,change]=useState([query.get("start")||"",query.get("end")||""]);
  const timeMode = useBarTimeMode();
  const cash = initialCapital(run);
  const equityPoints = useMemo(
    () => normalizeEquitySeries(run.artifacts_equity_csv ?? run.equity_curve, cash),
    [run.artifacts_equity_csv, run.equity_curve, cash],
  );
  const monthly = useMemo(() => computeMonthlyReturns(equityPoints, cash, timeMode), [equityPoints, cash, timeMode]);
  const annual = useMemo(() => computeAnnualReturns(equityPoints, cash, timeMode), [equityPoints, cash, timeMode]);
  const drawdowns = useMemo(() => computeTopDrawdowns(equityPoints, 5, cash), [equityPoints, cash]);
  const zones = useMemo(() => {
    const lastTime = equityPoints.length > 0 ? equityPoints[equityPoints.length - 1].time : "";
    return toDrawdownZones(drawdowns, lastTime);
  }, [drawdowns, equityPoints]);
  const chartData = useMemo<EquityPoint[]>(
    () => equityPoints.map((p) => ({ time: p.time, equity: p.equity, drawdown: p.drawdown })),
    [equityPoints],
  );

  if (!equityPoints.length || (equityPoints.length === 1 && cash === undefined)) {
    return <div className="p-8 text-muted-foreground text-sm">{i18n.t("runDetail.noTearsheetData")}</div>;
  }

  const yearCount = new Set(monthly.map((m) => m.year)).size;
  const heatmapHeight = Math.min(420, Math.max(200, 40 + 34 * yearCount));

  return (
    <div className="p-4 space-y-4">
      <RunCardPanel title={i18n.t("runDetail.equityDrawdown")} icon={BarChart3}>
        {range.every(Boolean)&&query.has("panelTrial")&&query.has("project")&&!query.has("variant")&&!query.has("version")&&<a className="text-primary text-xs underline" href={"/projects/"+encodeURIComponent(query.get("project")!)+"?"+new URLSearchParams({idea:query.get("idea")||"",annotate:query.get("panelTrial")!,report_sha256:query.get("report_sha256")||"",start:range[0],end:range[1]})}>{i18n.t("casebook.annotation")} ↗</a>}
        {annotation&&<p className="text-xs break-words">{annotation.day} · {annotation.text}</p>}
        <EquityChart data={chartData} annotation={annotation} drawdownZones={range.every(Boolean)?[{startTime:range[0],endTime:range[1],rank:1}]:zones} height={300} />
        {runId&&!query.has("variant")&&!query.has("version")&&<WindowQuestion run={runId} report={query.get("report_sha256")??undefined} range={range} change={v=>{change(v);mark(undefined)}} days={chartData.map(r=>String(r.time).slice(0,10))}/>}
      </RunCardPanel>
      <RunCardPanel title={i18n.t("runDetail.monthlyReturns")} icon={CalendarRange}>
        <MonthlyReturnsHeatmap data={monthly} annual={annual} height={heatmapHeight} />
      </RunCardPanel>
      <div className="grid gap-4 xl:grid-cols-2">
        <RunCardPanel title={i18n.t("runDetail.annualReturns")} icon={BarChart3}>
          <AnnualReturnsChart data={annual} height={260} />
        </RunCardPanel>
        <RunCardPanel title={i18n.t("runDetail.topDrawdowns")} icon={AlertTriangle}>
          <TopDrawdownsPanel episodes={drawdowns} />
        </RunCardPanel>
      </div>
    </div>
  );
}

function ReadFailure({ message, retry }: { message: string; retry: () => void }) {
  return <div role="alert" className="flex flex-wrap items-center gap-3 text-sm">
    <span className="text-danger">{message}</span>
    <button type="button" className="rounded-md border px-3 py-2 hover:bg-muted" onClick={retry}>{i18n.t("runtime.retry")}</button>
  </div>;
}

function usePanelRead<T>(read: () => Promise<T>) {
  const [result, setResult] = useState<{ data?: T; error?: string }>({});
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    setResult({});
    read().then(data => {
      if (active) setResult({ data });
    }).catch((error: unknown) => {
      if (active) setResult({ error: userError(error, i18n.t("compare.loadError")) });
    });
    return () => { active = false; };
  }, [read, attempt]);
  return { ...result, retry: () => setAttempt(n => n + 1) };
}

function FactorTab({ runId, scope }: { runId: string; scope?: RunDetailParams }) {
  const { data, error, retry } = usePanelRead(useCallback(() =>
    scope ? api.getRunFactor(runId, scope) : api.getRunFactor(runId), [runId, scope]));
  if (error) return <ReadFailure message={error} retry={retry} />;
  if (!data) {
    return (
      <div className="p-4 space-y-4">
        <Skeleton className="h-6 w-48" />
        <p className="text-xs text-muted-foreground">{i18n.t("factor.loading")}</p>
        <SkeletonMetrics />
        <SkeletonChart height={320} />
        <SkeletonChart height={320} />
      </div>
    );
  }
  if (!data.exists || data.factors.length === 0) {
    return <div className="p-8 text-muted-foreground text-sm">{i18n.t("factor.noFactorData")}</div>;
  }
  return (
    <div className="p-4">
      <FactorResearchPanel report={data} />
    </div>
  );
}

function hasStructuredValidation(value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const v = value as Record<string, unknown>;
  return Boolean(v.monte_carlo || v.bootstrap || v.walk_forward);
}

function formatBytes(value: number): string {
  if (!Number.isFinite(value)) return "-";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

function shortHash(value: string): string {
  return value.length > 16 ? `${value.slice(0, 12)}...${value.slice(-6)}` : value;
}

function ChartTab({
  run,
  chartPickerSymbol,
  selectedSymbols,
  chartCache,
  loadingSymbols,
  bulkLoading,
  bulkProgress,
  onPickSymbol,
  onAddSymbol,
  onCurrentOnly,
  onRemoveSymbol,
  onLoadAll,
  onCancelLoadAll,
}: {
  run: RunData;
  chartPickerSymbol: string;
  selectedSymbols: string[];
  chartCache: ChartCache;
  loadingSymbols: Record<string, boolean>;
  bulkLoading: boolean;
  bulkProgress: ChartLoadProgress;
  onPickSymbol: (symbol: string) => void;
  onAddSymbol: (symbol: string) => void | Promise<void>;
  onCurrentOnly: (symbol: string) => void | Promise<void>;
  onRemoveSymbol: (symbol: string) => void;
  onLoadAll: () => void | Promise<void>;
  onCancelLoadAll: () => void;
}) {
  const chartSymbols = run.chart_symbols || Object.keys(run.price_series || {});
  const entries = selectedSymbols
    .map((symbol) => [symbol, chartCache[symbol]?.price_series?.[symbol] || []] as const)
    .filter(([, bars]) => bars.length > 0);
  const hasEquity = run.equity_curve && run.equity_curve.length > 0;
  const progressPercent = bulkProgress.total > 0 ? Math.round((bulkProgress.done / bulkProgress.total) * 100) : 0;

  if (chartSymbols.length === 0 && entries.length === 0 && !hasEquity) {
    return (
      <div className="p-8 text-center text-muted-foreground space-y-2">
        <p className="text-sm">{i18n.t("runDetail.noChartData")}</p>
        <p className="text-xs">{i18n.t("runDetail.noChartDataDesc")}</p>
      </div>
    );
  }

  return (
    <div className="report-charts p-4 space-y-4">
      {chartSymbols.length > 0 && (
        <div className="report-chart-controls rounded-xl border border-border/60 bg-card p-4 shadow-sm">
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-xs font-medium text-muted-foreground" htmlFor="chart-symbol-select">
              {i18n.t("runDetail.symbol")}
            </label>
            <select
              id="chart-symbol-select"
              value={chartPickerSymbol}
              onChange={(event) => onPickSymbol(event.target.value)}
              className="h-8 rounded-md border border-border/60 bg-background px-2 text-sm"
            >
              {chartSymbols.map((symbol) => (
                <option key={symbol} value={symbol}>{symbol}</option>
              ))}
            </select>
            <button
              onClick={() => onCurrentOnly(chartPickerSymbol)}
              className="rounded-md border border-border/60 px-3 py-1.5 text-xs font-medium hover:bg-muted/60"
              disabled={!chartPickerSymbol || !!loadingSymbols[chartPickerSymbol]}
            >
              {loadingSymbols[chartPickerSymbol] ? <Loader2 className="mr-1 inline h-3.5 w-3.5 animate-spin" /> : null}
              {i18n.t("runDetail.showOnly")}
            </button>
            <button
              onClick={() => onAddSymbol(chartPickerSymbol)}
              className="rounded-md border border-border/60 px-3 py-1.5 text-xs font-medium hover:bg-muted/60"
              disabled={!chartPickerSymbol || !!loadingSymbols[chartPickerSymbol]}
            >
              {i18n.t("runDetail.addSymbol")}
            </button>
            <button
              onClick={() => void onLoadAll()}
              className="rounded-md border border-border/60 px-3 py-1.5 text-xs font-medium hover:bg-muted/60"
              disabled={bulkLoading}
            >
              {bulkLoading ? <Loader2 className="mr-1 inline h-3.5 w-3.5 animate-spin" /> : null}
              {i18n.t("runDetail.loadAll")}
            </button>
            {bulkLoading && (
              <button
                onClick={onCancelLoadAll}
                className="rounded-md border border-border/60 px-3 py-1.5 text-xs font-medium hover:bg-muted/60"
              >
                {i18n.t("runDetail.cancelLoad")}
              </button>
            )}
          </div>
          {selectedSymbols.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-2">
              {selectedSymbols.map((symbol) => (
                <button
                  key={symbol}
                  onClick={() => onRemoveSymbol(symbol)}
                  className="rounded-md bg-muted/40 px-2 py-1 text-xs hover:bg-muted/60"
                >
                  {symbol} x
                </button>
              ))}
            </div>
          )}
          {bulkLoading && (
            <div className="mt-3 space-y-1">
              <div className="flex justify-between text-xs text-muted-foreground">
                <span>{i18n.t("runDetail.loadingCharts")}</span>
                <span>{bulkProgress.done}/{bulkProgress.total}</span>
              </div>
              <div className="h-2 overflow-hidden rounded-full bg-muted">
                <div className="h-full bg-primary transition-all" style={{ width: `${progressPercent}%` }} />
              </div>
            </div>
          )}
        </div>
      )}
      {entries.length === 0 && (
        <div className="rounded-xl border border-dashed border-border/60 bg-card p-5 text-center text-sm text-muted-foreground shadow-sm">
          {Object.keys(loadingSymbols).length > 0 ? i18n.t("runDetail.loadingSelectedChart") : i18n.t("runDetail.pickSymbolToLoad")}
        </div>
      )}
      {entries.map(([sym, bars]) => (
        <div key={sym}>
          <h3 className="text-sm font-semibold text-muted-foreground mb-1">{sym}</h3>
          <CandlestickChart data={bars} markers={chartCache[sym]?.trade_markers?.filter(m => m.code === sym)} indicators={chartCache[sym]?.indicator_series?.[sym]} height={500} />
        </div>
      ))}
      {hasEquity && (
        <div>
          <h3 className="text-sm font-semibold text-muted-foreground mb-1">{i18n.t("runDetail.equityDrawdown")}</h3>
          <EquityChart data={run.equity_curve!} height={280} />
        </div>
      )}
    </div>
  );
}

const TRADES_PAGE_SIZE = 100;

function tradeTime(tr: Record<string, string>): string {
  return tr.time || tr.timestamp || "";
}

// Intraday times carry their UTC offset and order by instant (a cross-market
// run's fills sit on different exchange clocks); session dates keep string order.
function compareTradeTime(a: Record<string, string>, b: Record<string, string>): number {
  return compareBarTimes(tradeTime(a), tradeTime(b));
}

function normalizeSide(value?: string): "BUY" | "SELL" | "" {
  const side = (value || "").trim().toUpperCase();
  if (side.startsWith("B")) return "BUY";
  if (side.startsWith("S")) return "SELL";
  return "";
}

function signedNumberClass(value: number | null): string {
  if (value == null || value === 0) return "text-muted-foreground";
  return value > 0 ? "text-success" : "text-danger";
}

function formatSigned(value: number, suffix = ""): string {
  const magnitude = Math.abs(value);
  const text = magnitude > 0 && magnitude < 0.005 ? String(Number(value.toPrecision(6))) : value.toFixed(2);
  return `${value > 0 ? "+" : ""}${text}${suffix}`;
}

// Personal ledgers settle each fill to cents in one market currency.
// Missing or finer-grained fees must not produce a partial total.
function personalFeeTotal(trades: Array<Record<string, string>>): number | null {
  let cents = 0;
  for (const trade of trades) {
    const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(trade.fee ?? "");
    if (!match) return null;
    cents += Number(match[1] + (match[2] ?? "").padEnd(2, "0"));
    if (!Number.isSafeInteger(cents)) return null;
  }
  return cents / 100;
}

function tradeReason(reason?: string) {
  if (reason === "signal") return i18n.t("runDetail.signal");
  if (reason === "end_of_backtest") return i18n.t("runDetail.endOfTest");
  return reason || "—";
}

function TradesTab({ run }: { run: RunData }) {
  const [sideFilter, setSideFilter] = useState<"" | "BUY" | "SELL">("");
  const [symbolFilter, setSymbolFilter] = useState("");
  const [reasonFilter, setReasonFilter] = useState("");
  const [visibleCount, setVisibleCount] = useState(TRADES_PAGE_SIZE);
  const [sortDesc, setSortDesc] = useState(true);
  const timeMode = useBarTimeMode();
  const source = runTrades(run);
  // Stable sorting preserves engine order for fills sharing a timestamp.
  const trades = useMemo(() => [...source].sort(
    (a, b) => sortDesc ? compareTradeTime(b, a) : compareTradeTime(a, b),
  ), [source, sortDesc]);
  if (trades.length === 0) return <div className="p-8 text-muted-foreground text-sm">{i18n.t("runDetail.noTrades")}</div>;

  // Same code order as the Chart tab's symbol list, so a symbol sits in the
  // same place on both tabs and does not move when the time order flips.
  const symbols = [...new Set(trades.map((tr) => tr.code).filter(Boolean))].sort();
  const personal = run.run_card?.schema_version === "personal-v1";
  const market = personalMarketLabel(run);
  const hasFee = trades.some(tr => reportNumber(tr.fee) != null);
  const reasons = [...new Set(trades.map(tr => tr.reason).filter(Boolean))].sort();
  const hasReason = !personal || reasons.length > 0;
  const hasPnl = trades.some((tr) => reportNumber(tr.pnl) != null);
  const hasReturnPct = trades.some((tr) => reportNumber(tr.return_pct) != null);
  const hasHoldingDays = trades.some((tr) => (tr.holding_days ?? "") !== "");

  const filtered = trades.filter((tr) => (
    (!sideFilter || normalizeSide(tr.side) === sideFilter)
    && (!symbolFilter || tr.code === symbolFilter)
    && (!reasonFilter || tr.reason === reasonFilter)
  ));
  const buys = filtered.filter((tr) => normalizeSide(tr.side) === "BUY").length;
  const sells = filtered.filter((tr) => normalizeSide(tr.side) === "SELL").length;
  const totalPnl = hasPnl && filtered.length
    ? filtered.reduce<number | null>((sum, tr) => {
        const pnl = reportNumber(tr.pnl);
        return sum == null || pnl == null ? null : sum + pnl;
      }, 0)
    : null;
  const totalFees = personal && filtered.length ? personalFeeTotal(filtered) : null;
  const visible = filtered.slice(0, visibleCount);
  const remaining = filtered.length - visible.length;

  const sideChips: { id: "" | "BUY" | "SELL"; label: string }[] = [
    { id: "", label: i18n.t("runDetail.sideAll") },
    { id: "BUY", label: i18n.t("runDetail.sideBuy") },
    { id: "SELL", label: i18n.t("runDetail.sideSell") },
  ];

  return (
    <div className="p-4 space-y-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-muted-foreground">
        {personal && <span className="font-medium text-foreground">
          {i18n.t("runDetail.simulatedFills")}
          {market && <> · {market}</>}
        </span>}
        <span className="font-medium text-foreground">{i18n.t("runDetail.tradesCount", { count: filtered.length })}</span>
        <span>{i18n.t("runDetail.sideSummary", { buy: buys, sell: sells })}</span>
        {totalFees != null && <span className="tabular-nums">
          {i18n.t("portfolio.attribution.fees")} · {totalFees.toLocaleString(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
        </span>}
        {totalPnl != null && (
          <span className="inline-flex items-center gap-1">
            {i18n.t("runDetail.totalPnl")}
            <span className={cn("font-mono font-medium tabular-nums", signedNumberClass(totalPnl))}>
              {formatSigned(totalPnl)}
            </span>
          </span>
        )}
        <div className="ms-auto flex flex-wrap items-center gap-1.5">
          {(sideFilter || symbolFilter || reasonFilter) && filtered.length > 0 && (
            <button
              type="button"
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-primary hover:bg-muted/60"
              onClick={() => downloadCsv(`trades_filtered_${run.run_id}.csv`, buildTradesCsv(filtered))}
            >
              <Download className="h-3.5 w-3.5" aria-hidden="true" />
              {i18n.t("runDetail.downloadFilteredTrades")}
            </button>
          )}
          <div className="flex gap-1" role="group">
            {sideChips.map((chip) => (
              <button
                key={chip.id || "all"}
                aria-pressed={sideFilter === chip.id}
                type="button"
                onClick={() => { setSideFilter(chip.id); setVisibleCount(TRADES_PAGE_SIZE); }}
                className={cn(
                  "rounded-full border px-2.5 py-1 transition-colors",
                  sideFilter === chip.id
                    ? "border-primary/30 bg-primary/10 font-medium text-primary"
                    : "border-border/60 hover:bg-muted/60",
                )}
              >
                {chip.label}
              </button>
            ))}
          </div>
          {[
            { items: symbols, value: symbolFilter, set: setSymbolFilter, label: i18n.t("runDetail.symbol"), all: i18n.t("runDetail.allSymbols"), format: String },
            { items: reasons, value: reasonFilter, set: setReasonFilter, label: i18n.t("runDetail.reason"), all: i18n.t("runDetail.reason") + " · " + i18n.t("runDetail.sideAll"), format: tradeReason },
          ].map(({ items, value, set, label, all, format }) => items.length > 1 && (
            <select key={label} value={value} aria-label={label}
              onChange={event => { set(event.target.value); setVisibleCount(TRADES_PAGE_SIZE); }}
              className="min-h-9 max-w-48 rounded-md border border-border/60 bg-background px-2 text-xs">
              <option value="">{all}</option>
              {items.map(item => <option key={item} value={item}>{format(item)}</option>)}
            </select>
          ))}
        </div>
      </div>

      {!filtered.length ? <NoMatchingRecords onClear={() => {
        setSideFilter("");
        setSymbolFilter("");
        setReasonFilter("");
        setVisibleCount(TRADES_PAGE_SIZE);
      }} /> : <div role="region" aria-label={i18n.t("runDetail.trades")} tabIndex={0}
        className="report-trades-table overflow-x-auto rounded-xl border border-border/60 bg-card shadow-sm">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b bg-muted/40 text-left text-[11px] uppercase tracking-wide text-muted-foreground [&_th]:font-medium">
              <th className="py-2 ps-4 pr-4" aria-sort={sortDesc ? "descending" : "ascending"}>
                <button
                  type="button"
                  onClick={() => { setSortDesc((desc) => !desc); setVisibleCount(TRADES_PAGE_SIZE); }}
                  className="inline-flex items-center gap-1 uppercase hover:text-foreground"
                >
                  {i18n.t("runDetail.time")}
                  {sortDesc
                    ? <ArrowDown className="h-3 w-3" aria-hidden="true" />
                    : <ArrowUp className="h-3 w-3" aria-hidden="true" />}
                </button>
              </th>
              <th className="py-2 pr-4">{i18n.t("runDetail.code2")}</th>
              <th className="py-2 pr-4">{i18n.t("runDetail.side")}</th>
              <th className="py-2 pr-4 text-right">{i18n.t("runDetail.price")}</th>
              <th className="py-2 pr-4 text-right">{i18n.t("runDetail.qty")}</th>
              {hasFee && <th className="py-2 pr-4 text-right">{i18n.t("paper.fee")}</th>}
              {hasPnl && <th className="py-2 pr-4 text-right">{i18n.t("runDetail.pnl")}</th>}
              {hasReturnPct && <th className="py-2 pr-4 text-right">{i18n.t("runDetail.returnPct")}</th>}
              {hasHoldingDays && <th className="py-2 pr-4 text-right">{i18n.t("runDetail.holdingDays")}</th>}
              {hasReason && <th className="py-2">{i18n.t("runDetail.reason")}</th>}
            </tr>
          </thead>
          <tbody>
            {visible.map((tr, i) => {
              const side = normalizeSide(tr.side);
              const pnl = reportNumber(tr.pnl);
              const returnPct = reportNumber(tr.return_pct);
              return (
                <tr key={i} className={cn("border-b last:border-0 hover:bg-muted/40", i % 2 === 1 && "bg-muted/10")}>
                  <td className="py-2 ps-4 pr-4 font-mono text-xs">{formatReportTime(tradeTime(tr), timeMode, run.run_card?.backtest?.interval === "1D")}</td>
                  <td className="py-2 pr-4 font-mono text-xs">{tr.code}</td>
                  <td className="py-2 pr-4">
                    <span className={cn(
                      "inline-block rounded-full px-2 py-0.5 text-xs font-medium",
                      side === "BUY" && "bg-success/10 text-success",
                      side === "SELL" && "bg-danger/10 text-danger",
                      side === "" && "bg-muted text-muted-foreground",
                    )}>
                      {side === "BUY" ? i18n.t("runDetail.sideBuy") : side === "SELL" ? i18n.t("runDetail.sideSell") : tr.side}
                    </span>
                  </td>
                  <td className="py-2 pr-4 text-right font-mono tabular-nums">{tr.price}</td>
                  <td className="py-2 pr-4 text-right font-mono tabular-nums">{tr.qty}</td>
                  {hasFee && <td className="py-2 pr-4 text-right font-mono tabular-nums">{tr.fee || "—"}</td>}
                  {hasPnl && (
                    <td className={cn("py-2 pr-4 text-right font-mono tabular-nums", signedNumberClass(pnl))}>
                      {pnl != null ? formatSigned(pnl) : "—"}
                    </td>
                  )}
                  {hasReturnPct && (
                    <td className={cn("py-2 pr-4 text-right font-mono tabular-nums", signedNumberClass(returnPct))}>
                      {returnPct != null ? formatSigned(returnPct, "%") : "—"}
                    </td>
                  )}
                  {hasHoldingDays && (
                    <td className="py-2 pr-4 text-right font-mono tabular-nums text-muted-foreground">{tr.holding_days ?? "—"}</td>
                  )}
                  {hasReason && <td className="py-2 text-xs text-muted-foreground">{tradeReason(tr.reason)}</td>}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>}

      {remaining > 0 && (
        <div className="flex justify-center">
          <button
            type="button"
            onClick={() => setVisibleCount((count) => count + TRADES_PAGE_SIZE)}
            className="rounded-full border border-border/60 px-4 py-1.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground"
          >
            {i18n.t("runDetail.showMore", { count: Math.min(remaining, TRADES_PAGE_SIZE) })}
          </button>
        </div>
      )}
    </div>
  );
}

function CodeTab({ code }: { code: Record<string, string> }) {
  const files = Object.entries(code);
  const [active, setActive] = useState(files[0]?.[0] || "");
  if (files.length === 0) return <div className="p-8 text-muted-foreground text-sm">{i18n.t("runDetail.noCodeFiles")}</div>;

  const activeCode = code[active] || "";
  const lineCount = activeCode ? activeCode.split("\n").length : 0;
  const copyActive = () => {
    navigator.clipboard.writeText(activeCode).then(
      () => toast.success(i18n.t("runDetail.codeCopied")),
      () => {},
    );
  };

  return (
    <div className="flex flex-col h-full">
      <div className="flex items-center gap-2 p-2 border-b border-border/60">
        <div className="flex min-w-0 flex-wrap gap-1">
          {files.map(([name]) => (
            <button key={name} onClick={() => setActive(name)} className={cn("px-3 py-1 rounded text-xs font-mono", active === name ? "bg-primary/10 text-primary" : "text-muted-foreground hover:bg-muted/60")}>{name}</button>
          ))}
        </div>
        <div className="ms-auto flex shrink-0 items-center gap-2">
          <span className="text-[10px] tabular-nums text-muted-foreground">
            {i18n.t("runDetail.codeLines", { count: lineCount })}
          </span>
          <button
            type="button"
            onClick={copyActive}
            className="flex items-center gap-1 rounded-md border border-border/60 px-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground"
          >
            <Copy className="h-3 w-3" /> {i18n.t("runDetail.copyCode")}
          </button>
        </div>
      </div>
      <div className="flex-1 overflow-auto p-3 text-xs leading-relaxed bg-muted/20 [&_pre]:m-0 [&_pre]:bg-transparent [&_code]:text-xs">
        <ReactMarkdown rehypePlugins={rehypePlugins}>
          {`\`\`\`python\n${activeCode}\n\`\`\``}
        </ReactMarkdown>
      </div>
    </div>
  );
}
