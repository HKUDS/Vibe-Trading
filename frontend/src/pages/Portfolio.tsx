import { NoMatchingRecords } from "@/components/NoMatchingRecords";
import { ResearchObject } from "@/components/ui/ResearchObject";
import { downloadBlob } from "@/lib/download";
import { JournalAttribution } from "@/components/portfolio/JournalAttribution";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { PortfolioReview } from "@/components/portfolio/PortfolioReview";
import { RebalanceProposal } from "@/components/portfolio/RebalanceProposal";
import { useTranslation } from "react-i18next";
import {
  AlertTriangle,
  CheckCircle2,
  Clock3,
  Database,
  Download,
  ChevronDown,
  Ellipsis,
  KeyRound,
  Loader2,
  RefreshCw,
  Search,
  Settings2,
  ShieldCheck,
  WalletCards,
  WifiOff,
} from "lucide-react";
import { AccountComparison } from "@/components/portfolio/AccountComparison";
import { PortfolioChanges } from "@/components/portfolio/PortfolioChanges";
import { ConnectionCenter } from "@/components/portfolio/ConnectionCenter";
import { PortfolioSourceEditor } from "@/components/portfolio/PortfolioSourceEditor";
import { PortfolioCompatibilityBadge } from "@/components/portfolio/PortfolioCompatibilityBadge";
import {
  api,
  ApiError,
  type PortfolioAccount,
  type PortfolioHistoryPoint,
  type PortfolioPosition,
  type PortfolioRefreshState,
  type PortfolioSettings,
  type PortfolioSnapshot,
  type PortfolioSourceCatalogItem,
} from "@/lib/api";
import { mountChart } from "@/lib/chart-lifecycle";
import { escapeHtml } from "@/lib/escapeHtml";
import { getChartTheme } from "@/lib/chart-theme";
import { useThemeDark } from "@/lib/theme-store";
import i18n from "@/i18n";
import { usePhoneLayout } from "@/hooks/usePhoneLayout";
import "@/components/portfolio/mobile-portfolio.css";

const BROKER_COLORS: Record<string, string> = {
  IBKR: "#f05a47",
  LONGBRIDGE: "#4f6edb",
  BINANCE: "#f3ba2f",
};

const HOLDING_COLORS = [
  "#4f6edb", "#f3ba2f", "#45a67d", "#8b6fd6", "#ef8354",
  "#2d9cdb", "#d96c9d", "#7f8c8d", "#b5c83b", "#f05a47",
];

// Backend OAuth workers time out after 330 seconds. Keep a slightly longer
// client-side guard so a lost polling response can never spin forever.
const PORTFOLIO_RECONNECT_DEADLINE_MS = 360_000;

/**
 * Locale used by every Intl formatter on this page. The formatters live at
 * module scope (chart option builders need them outside React), so they read
 * the language off the i18n singleton rather than through a hook; components
 * that render them subscribe to `useTranslation()` and therefore re-render
 * whenever the language changes.
 */
function uiLocale(): string {
  return i18n.language || "en";
}

function money(value: number | null | undefined, currency: string = "USD") {
  if (value == null || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat(uiLocale(), {
    style: "currency",
    currency,
    maximumFractionDigits: currency === "CNY" ? 0 : 2,
  }).format(value);
}

/** Convert only with the FX observation stored on this snapshot. */
function displayValue(
  usd: number | null | undefined, cny: number | null | undefined,
  currency: string, fx: PortfolioSnapshot["fx"] | undefined,
): number | null {
  if (fx?.unavailable_currencies?.includes(currency)) return null;
  if (currency === "CNY" && cny != null && Number.isFinite(cny)) return cny;
  if (usd == null || !Number.isFinite(usd)) return null;
  if (currency === "USD") return usd;
  const rate = currency === "CNY" ? fx?.usd_cny : currency === "HKD" ? fx?.usd_hkd : fx?.rates?.[currency];
  return rate != null && Number.isFinite(rate) && rate > 0 ? usd * rate : null;
}

function quantity(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat(uiLocale(), { maximumFractionDigits: 8 }).format(value);
}

function price(value: number | undefined | null) {
  if (value == null || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat(uiLocale(), {
    minimumFractionDigits: value >= 1 ? 2 : 4,
    maximumFractionDigits: value >= 100 ? 2 : value >= 1 ? 4 : 8,
  }).format(value);
}

function percentage(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat(uiLocale(), {
    style: "percent",
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  }).format(value);
}

/** ECharts reports slice shares as 0-100; `percentage` expects a 0-1 ratio. */
function slicePercentage(percent: number) {
  return percentage(percent / 100);
}

/** Compact tick label for the history axis, e.g. "$120K" / "¥12万". */
function compactMoney(value: number, currency: string = "USD") {
  return new Intl.NumberFormat(uiLocale(), {
    style: "currency",
    currency,
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(value);
}

function dateTime(value: string | undefined) {
  if (!value) return "—";
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString(uiLocale());
}

function dayKey(value: string) {
  const date = new Date(value);
  return `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
}

/**
 * Multi-account portfolio overview built from local read-only connections.
 *
 * An account the backend could not read arrives with `status === "error"` and
 * no totals; it contributes nothing to the headline figures and is rendered as
 * a failure card so the totals are never read as if those holdings counted.
 */
function useSourceLabel() {
  const { t } = useTranslation();
  return (account: PortfolioAccount) => {
    if (account.read_origin === "injected") return account.environment === "paper"
      ? `${t("portfolio.env.paper")} · ${t("portfolio.notices.injected")}` : t("portfolio.notices.injected");
    if (account.environment === "paper") return t("portfolio.env.paper");
    if (account.environment === "live") return t("portfolio.env.live");
    if (account.environment === "import") return t("portfolio.imports.source");
    return t("reports.unknown");
  };
}

export function Portfolio() {
  const { t } = useTranslation();
  const phoneLayout = usePhoneLayout();
  const [draft, setDraft] = useState<{ id: string; targets: Record<string, number> }>();
  const [snapshot, setSnapshot] = useState<PortfolioSnapshot | null>(null);
  const [history, setHistory] = useState<PortfolioHistoryPoint[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [reconnectingSource, setReconnectingSource] = useState<string | null>(null);
  const [refreshState, setRefreshState] = useState<PortfolioRefreshState | null>(null);
  const [displayCurrencies, setDisplayCurrencies] = useState<string[]>();
  const [portfolioSettings, setPortfolioSettings] = useState<PortfolioSettings | null>(null);
  const [sourceCatalog, setSourceCatalog] = useState<PortfolioSourceCatalogItem[]>([]);
  const [editorOpen, setEditorOpen] = useState(() => window.location.hash === "#connections");
  const [savingSettings, setSavingSettings] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [sourceFilter, setSourceFilter] = useState<string>("all");

  // A connection edit can finish while an older read or download is still in flight.
  const generation = useRef(0);

  function clearPortfolio() {
    generation.current += 1;
    setLoading(false);
    setSnapshot(null);
    setHistory([]);
    setSourceFilter("all");
    setRefreshState(null);
    setRefreshing(false);
  }

  function handleInvalidScope(err: unknown) {
    if (!(err instanceof ApiError) ||
        (err.code !== "duplicate_connection_id" && err.code !== "invalid_portfolio_scope")) return false;
    clearPortfolio();
    setPortfolioSettings(null);
    setSourceCatalog([]);
    setRefreshState(null);
    setEditorOpen(false);
    setError(t(err.code === "duplicate_connection_id"
      ? "portfolio.connections.duplicateIds" : "portfolio.connections.invalidScope"));
    return true;
  }

  async function load() {
    const request = ++generation.current;
    setLoading(true);
    setError(null);
    try {
      const [current, points, configuration] = await Promise.all([
        api.getPortfolio(),
        api.getPortfolioHistory(),
        api.getPortfolioSettings(),
      ]);
      if (request !== generation.current) return;
      setSnapshot(current.snapshot);
      setHistory(points.history ?? []);
      setDisplayCurrencies(configuration.display_currencies);
      setPortfolioSettings(configuration.settings);
      setSourceCatalog(configuration.catalog);
    } catch (err) {
      if (request !== generation.current) return;
      if (handleInvalidScope(err)) return;
      setError(err instanceof Error ? err.message : t("portfolio.page.errorLoad"));
    } finally {
      if (request === generation.current) setLoading(false);
    }
  }

  async function refresh(settingsOverride?: PortfolioSettings) {
    const activeSettings = settingsOverride ?? portfolioSettings;
    const enabledSources = activeSettings?.sources.filter((source) => source.enabled) ?? [];
    if (!enabledSources.length) {
      setEditorOpen(true);
      return;
    }
    const request = ++generation.current;
    setRefreshing(true);
    setError(null);
    setRefreshState({
      running: true,
      current: null,
      sources: Object.fromEntries(enabledSources.map((source) => [source.connection_id, { status: "pending" as const }])),
    });
    const timer = window.setInterval(() => {
      void api.getPortfolioRefreshStatus()
        .then((result) => {
          if (request === generation.current) setRefreshState(normalizeRefreshState(result.refresh));
        })
        .catch(() => undefined);
    }, 500);
    try {
      const result = await api.refreshPortfolio();
      if (request !== generation.current) return;
      setSnapshot(result.snapshot);
      setHistory([]);
      const points = await api.getPortfolioHistory();
      if (request !== generation.current) return;
      setHistory(points.history ?? []);
      const status = await api.getPortfolioRefreshStatus();
      if (request === generation.current) setRefreshState(normalizeRefreshState(status.refresh));
    } catch (err) {
      if (request !== generation.current) return;
      if (handleInvalidScope(err)) return;
      setError(err instanceof ApiError && err.status === 409
        ? t("portfolio.page.refreshBusy")
        : err instanceof Error ? err.message : t("portfolio.page.errorRefresh"));
    } finally {
      window.clearInterval(timer);
      if (request === generation.current) setRefreshing(false);
    }
  }

  async function reconnectSource(sourceId: string) {
    setReconnectingSource(sourceId);
    setError(null);
    try {
      await api.reconnectPortfolioSource(sourceId);
      const deadline = Date.now() + PORTFOLIO_RECONNECT_DEADLINE_MS;
      for (;;) {
        await new Promise((resolve) => window.setTimeout(resolve, 1_000));
        if (Date.now() >= deadline) {
          throw new Error(t("portfolio.page.errorReconnectTimeout"));
        }
        const result = await api.getPortfolioReconnectStatus();
        if (result.reconnect.running) continue;
        if (result.reconnect.status !== "authorized") {
          throw new Error(result.reconnect.error ?? "Account reconnect failed");
        }
        break;
      }
      await refresh();
    } catch (err) {
      if (handleInvalidScope(err)) return;
      setError(err instanceof Error ? err.message : t("portfolio.page.errorReconnect"));
    } finally {
      setReconnectingSource(null);
    }
  }

  async function savePortfolioSettings(settings: PortfolioSettings, displayOnly: boolean) {
    setSavingSettings(true);
    setError(null);
    try {
      const result = await api.updatePortfolioSettings(settings);
      clearPortfolio();
      setDisplayCurrencies(result.display_currencies);
      setPortfolioSettings(result.settings);
      setSourceCatalog(result.catalog);
      setEditorOpen(false);
      setSourceFilter("all");
      if (displayOnly) {
        await load();
      } else if (result.settings.sources.some((source) => source.enabled)) {
        await refresh(result.settings);
      } else {
        setSnapshot(null);
      }
    } catch (err) {
      if (handleInvalidScope(err)) return;
      setError(err instanceof Error ? err.message : t("portfolio.page.errorSaveSettings"));
    } finally {
      setSavingSettings(false);
    }
  }

  async function reloadConnections() {
    clearPortfolio();
    await load();
  }

  async function download() {
    if (!snapshot) return;
    const request = generation.current;
    try {
      const blob = await api.downloadPortfolioCsv(snapshot.snapshot_id);
      if (request !== generation.current) return;
      downloadBlob(blob, `portfolio-${snapshot.snapshot_id}.csv`);
    } catch (err) {
      if (request !== generation.current) return;
      if (handleInvalidScope(err)) return;
      setError(err instanceof Error ? err.message : t("portfolio.page.errorExport"));
    }
  }

  async function downloadResearchSnapshot() {
    if (!snapshot) return;
    const request = generation.current;
    try {
      const result = await api.getPortfolioAnalysisContext(snapshot.snapshot_id);
      if (request !== generation.current) return;
      const blob = new Blob([JSON.stringify(result.context, null, 2)], { type: "application/json" });
      downloadBlob(blob, `portfolio-research-${snapshot.snapshot_id}.json`);
    } catch (err) {
      if (request !== generation.current) return;
      if (handleInvalidScope(err)) return;
      setError(err instanceof Error ? err.message : t("portfolio.page.errorExport"));
    }
  }

  useEffect(() => {
    void load();
    return () => { generation.current += 1; };
  }, []);

  const hasSources = portfolioSettings?.sources.some((source) => source.enabled);

  const positions = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return [...(snapshot?.positions ?? [])]
      .filter((row) => sourceFilter === "all" || (row.source_id ?? row.broker) === sourceFilter)
      .filter((row) => !needle || [row.broker, row.source_label, row.portfolio_name, row.portfolio_id, row.symbol, row.name, row.asset_type, row.market, row.currency]
        .join(" ").toLowerCase().includes(needle))
      .sort((a, b) => (b.market_value_usd ?? 0) - (a.market_value_usd ?? 0));
  }, [snapshot, query, sourceFilter]);

  const showExposure = positions.some(row => row.asset_type === "contract");
  const sourceLabel = useSourceLabel();
  const includedSources = [...new Set(snapshot?.accounts.filter(a => a.status === "ok").map(sourceLabel))].join(" + ");
  const includesToss = snapshot?.accounts.some(a => a.broker === "toss" && a.status === "ok");
  const partialValue = includesToss || snapshot?.accounts.some(a => a.status === "ok" && (
    a.valuation_basis || a.source_kind === "extraetf" ||
    (a.include_cash === false && a.broker !== "mt5" && a.broker !== "etoro")
  ));
  const failedAccounts = useMemo(
    () => (snapshot?.accounts ?? []).filter((row) => row.status === "error"),
    [snapshot],
  );

  const excludedForOverlap = failedAccounts.some(row => row.failure_kind === "configuration");
  const readFailures = failedAccounts.filter(row => row.failure_kind !== "configuration").length;
  const possibleOverlap = snapshot?.accounts.filter(row => row.broker === "longbridge" && row.status === "ok").length;
  const exclusionNote = [
    (possibleOverlap ?? 0) > 1 ? t("portfolio.accounts.checkOverlap") : "",
    readFailures ? t("portfolio.metrics.excluded", { count: readFailures }) : "",
    excludedForOverlap ? t("portfolio.accounts.overlapExcluded") : "",
  ].filter(Boolean).join(" · ");

  const brokerAllocation = useMemo(() => (snapshot?.accounts ?? [])
    .filter((row) => row.status !== "error" && (row.total_usd ?? 0) > 0)
    .map((row, index, rows) => {
      const name = row.label || row.broker.toUpperCase();
      const repeated = rows.some(other => other !== row && (other.label || other.broker.toUpperCase()) === name);
      return {
        id: row.source_id ?? row.broker,
        name: repeated ? `${name} · ${row.source_id || index + 1}` : name,
        value: row.total_usd ?? 0,
        connector: row.broker,
      };
    }), [snapshot]);

  const partialHoldings = snapshot?.combined_holdings
    ?.filter(row => row.valuation_incomplete && row.market_value_usd > 0)
    .map(row => row.canonical_id || row.symbol) ?? [];

  const holdingAllocation = useMemo(() => {
    const rows = [...(snapshot?.combined_holdings ?? [])]
      .filter((row) => row.market_value_usd > 0)
      .sort((a, b) => b.market_value_usd - a.market_value_usd);
    const shown = rows.slice(0, 7).map((row) => ({
      name: row.canonical_id && rows.some((other) => other !== row && other.symbol === row.symbol)
        ? row.canonical_id : row.symbol,
      value: row.market_value_usd,
    }));
    const other = rows.slice(7).reduce((sum, row) => sum + row.market_value_usd, 0);
    if (other > 0) shown.push({ name: t("portfolio.allocation.other"), value: other });
    const valuation = snapshot?.valuation;
    const identifiedCash = valuation?.identified_cash_usd ?? valuation?.cash_usd ?? 0;
    if (identifiedCash > 0.01) shown.push({ name: t("portfolio.allocation.cash"), value: identifiedCash });
    if ((valuation?.unpriced_or_other_usd ?? 0) > 0.01) shown.push({ name: t("portfolio.allocation.unpriced"), value: valuation?.unpriced_or_other_usd ?? 0 });
    if (!valuation && snapshot) {
      const priced = rows.reduce((sum, row) => sum + row.market_value_usd, 0);
      const residual = Math.max(0, snapshot.totals.usd - priced);
      if (residual > 0.01) shown.push({ name: t("portfolio.allocation.cashUnpriced"), value: residual });
    }
    return shown;
  }, [snapshot, t]);

  const latestCompleteAt = history.length ? history[history.length - 1].created_at : undefined;
  const coverage = snapshot?.valuation?.identified_coverage ?? (() => {
    if (!snapshot?.totals.usd) return 0;
    return (snapshot.positions ?? []).reduce((sum, row) => sum + (row.priced ? row.market_value_usd : 0), 0) / snapshot.totals.usd;
  })();
  const displayCurrency = portfolioSettings?.display_currency ?? snapshot?.display_currency ?? "USD";
  const referenceCurrency = displayCurrency === "USD" ? "CNY" : displayCurrency;
  const referenceRate = displayValue(1, null, referenceCurrency, snapshot?.fx);
  const displayMoney = (usd?: number | null) => money(displayValue(usd, null, displayCurrency, snapshot?.fx), displayCurrency);
  const totalDisplay = displayValue(snapshot?.totals.usd, snapshot?.totals.cny, displayCurrency, snapshot?.fx);
  const dailyChange = useMemo(() => {
    if (!snapshot?.complete || snapshot.fx?.stale !== false || totalDisplay == null) return null;
    const baseline = history.find(row => row.complete && row.id !== snapshot.snapshot_id &&
      dayKey(row.created_at) === dayKey(snapshot.created_at) &&
      Date.parse(row.created_at) < Date.parse(snapshot.created_at));
    const value = baseline && historyValue(baseline, displayCurrency);
    // Match the snapshot's eight decimal places before currency formatting.
    // For example, 11002.80 - 10313.875 otherwise falls just below 688.925.
    return value == null ? null : Number((totalDisplay - value).toFixed(8));
  }, [snapshot, history, displayCurrency, totalDisplay]);

  const missingSettings = !portfolioSettings && !!error;
  const exportActions = <>
    <button type="button" onClick={() => void download()} disabled={!snapshot} className="inline-flex items-center gap-2 rounded-md border bg-card px-4 py-2 text-sm disabled:opacity-50">
      <Download className="h-4 w-4" />{t("portfolio.page.exportCsv")}
    </button>
    <button type="button" onClick={() => void downloadResearchSnapshot()} disabled={!snapshot} className="inline-flex items-center gap-2 rounded-md border bg-card px-4 py-2 text-sm disabled:opacity-50" title={t("portfolio.page.researchSnapshotHint")}>
      <Download className="h-4 w-4" />{t("portfolio.page.exportResearch")}
    </button>
  </>;
  const analysisSections = snapshot && <>
            <div data-portfolio-section="comparison"><AccountComparison key={snapshot.snapshot_id + "-accounts"} snapshotId={snapshot.snapshot_id} /></div>
            <div data-portfolio-section="changes"><PortfolioChanges currency={displayCurrency} key={snapshot.snapshot_id} snapshot={snapshot} history={history} /></div>
            <div data-portfolio-section="journal"><JournalAttribution currencies={displayCurrencies} /></div>

            <section data-portfolio-section="allocation" className="grid gap-4 xl:grid-cols-2">
              <AllocationPie currency={displayCurrency} fx={snapshot.fx} title={t("portfolio.allocation.byAccount")} data={brokerAllocation} centerLabel={money(totalDisplay, displayCurrency)} onSelect={(id) => setSourceFilter(id)} />
              <AllocationPie currency={displayCurrency} fx={snapshot.fx} title={t("portfolio.allocation.byHolding")} data={holdingAllocation} centerLabel={t("portfolio.allocation.center")}
                note={partialHoldings.length ? t("portfolio.allocation.partialHoldings", {
                  symbols: partialHoldings.map(id => `\u2068${id}\u2069`).join(" · "),
                }) : undefined} />
            </section>

  </>;
  const accountsSection = snapshot && (
            <section data-portfolio-section="accounts">
              <div className="mb-3 flex flex-wrap items-end justify-between gap-3 max-sm:[&_a]:inline-flex max-sm:[&_a]:min-h-11 max-sm:[&_a]:items-center max-sm:[&_button]:min-h-11">
                <div><h2 className="font-semibold">{t("portfolio.accounts.title")}</h2><p className="mt-1 text-xs text-muted-foreground">{t("portfolio.accounts.hint")}</p></div>
                {sourceFilter !== "all" && snapshot.accounts.some(a => a.source_id === sourceFilter && a.can_reconcile_shadow) && <a className="text-xs text-primary" href={`/paper-trading?personal&snapshot=${encodeURIComponent(snapshot.snapshot_id)}&source=${encodeURIComponent(sourceFilter)}`}>{t("paper.track")}</a>}
                {sourceFilter !== "all" ? <button className="text-xs text-primary" onClick={() => setSourceFilter("all")}>{t("portfolio.accounts.clearFilter")}</button> : null}
              </div>
              <div className="grid gap-3 lg:grid-cols-3">
                {snapshot.accounts.map((account) => (
                  <AccountCard key={account.source_id ?? account.broker} account={account} active={sourceFilter === (account.source_id ?? account.broker)} displayCurrency={displayCurrency} fx={snapshot.fx} onClick={() => { const id = account.source_id ?? account.broker; setSourceFilter((current) => current === id ? "all" : id); }} onReconnect={account.reconnect_required && account.source_id ? () => void reconnectSource(account.source_id!) : undefined} onManage={account.failure_kind === "configuration" ? () => setEditorOpen(true) : undefined} onRetry={!account.reconnect_required && account.failure_kind !== "configuration" ? () => void refresh() : undefined} busy={refreshing || reconnectingSource === (account.source_id ?? account.broker)} actionsDisabled={refreshing || reconnectingSource !== null} />
                ))}
              </div>
            </section>

  );
  return (
    <div data-portfolio-page className="min-h-screen min-w-0 p-4 sm:p-6 lg:p-8">
      <div data-portfolio-content className="mx-auto flex min-w-0 w-full max-w-[1500px] flex-col gap-6">
        <header data-portfolio-header className="flex flex-col gap-4 border-b pb-6 xl:flex-row xl:items-end xl:justify-between">
          <div className="portfolio-heading">
            {!phoneLayout && <div className="mb-3 inline-flex items-center gap-2 rounded-full border bg-card px-3 py-1 text-xs text-muted-foreground">
              <ShieldCheck className="h-3.5 w-3.5 text-positive" />
              {t("portfolio.page.badge")}
            </div>}
            <h1 className="text-3xl font-semibold tracking-tight">{t("portfolio.page.title")}</h1>
            {phoneLayout ? <details className="portfolio-intro">
              <summary><ShieldCheck size={15} aria-hidden="true" /><span>{t("portfolio.page.badge")}</span><ChevronDown size={14} aria-hidden="true" /></summary>
              <p>{t("portfolio.page.subtitle")}</p>
            </details> : <p className="mt-2 text-sm text-muted-foreground">{t("portfolio.page.subtitle")}</p>}
            {snapshot?.fx && referenceRate != null ? (
              <p className="mt-2 text-xs text-muted-foreground">
                {t(snapshot.fx.stale ? "portfolio.page.fxCached" : "portfolio.page.fxFresh", { currency: referenceCurrency, rate: referenceRate.toFixed(5) })}{snapshot.fx.as_of ? ` · ${snapshot.fx.as_of}` : ""}
              </p>
            ) : snapshot && displayCurrency !== "USD" ? (
              <p className="mt-2 text-sm text-warning" role="status">
                {t("portfolio.page.fxUnavailable", { currency: displayCurrency })}
              </p>
            ) : null}
          </div>
          <div data-portfolio-actions className="flex flex-wrap gap-2 max-sm:[&_button]:min-h-11">
            <button onClick={() => setEditorOpen(true)} className="inline-flex items-center gap-2 rounded-md border bg-card px-4 py-2 text-sm">
              <Settings2 className="h-4 w-4" />{missingSettings ? t("portfolio.editor.openConnections") : t("portfolio.page.manageAccounts")}
            </button>
            {!phoneLayout && exportActions}
            <button onClick={() => void (missingSettings ? load() : refresh())} disabled={loading || refreshing || reconnectingSource !== null} className="inline-flex items-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">
              {refreshing ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
              {refreshing ? t("portfolio.page.refreshing") : t("portfolio.page.refreshAll")}
            </button>
            {phoneLayout && <details className="portfolio-exports"
              onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false; }}
              onKeyDown={event => { if (event.key === "Escape") { event.currentTarget.open = false; event.currentTarget.querySelector("summary")?.focus(); } }}>
              <summary aria-label={t("agent.moreOptions")} title={t("agent.moreOptions")}><Ellipsis size={19} aria-hidden="true" /></summary>
              <div role="group" aria-label={t("agent.moreOptions")}>{exportActions}</div>
            </details>}
          </div>
        </header>

        {error ? <div className="flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />{error}</div> : null}
        {refreshing && refreshState ? <RefreshProgress state={refreshState} settings={portfolioSettings} /> : null}
        {loading ? <div className="flex h-56 items-center justify-center"><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" /></div> : null}

        {!loading && !missingSettings && <PortfolioReview key={snapshot?.snapshot_id + displayCurrency} snapshot={snapshot} proposal={draft?.id === snapshot?.snapshot_id ? draft?.targets : undefined} />}
        {!phoneLayout && !loading && !missingSettings && !snapshot && <>
          <div data-portfolio-section="comparison"><AccountComparison /></div>
          <div data-portfolio-section="journal"><JournalAttribution currencies={displayCurrencies} /></div>
        </>}
        {!loading && !missingSettings && !snapshot ? (
          <section data-portfolio-empty className="rounded-xl border border-dashed p-12 text-center">
            {hasSources ? <WalletCards className="mx-auto h-8 w-8 text-muted-foreground" /> : <ResearchObject shape="portfolio" />}
            <h2 className="mt-4 font-medium">{t("portfolio.page.emptyTitle")}</h2>
            <p className="mt-2 text-sm text-muted-foreground">{hasSources ? t("portfolio.page.refreshBody", { command: "vibe-trading portfolio recover" }) : t("portfolio.page.emptyBody")}</p>
            <button onClick={() => setEditorOpen(true)} className="mt-5 inline-flex items-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"><Settings2 className="h-4 w-4" />{t("portfolio.page.emptyAction")}</button>
          </section>
        ) : null}

        {phoneLayout && !loading && !missingSettings && !snapshot && <>
          <div data-portfolio-section="comparison"><AccountComparison /></div>
          <div data-portfolio-section="journal"><JournalAttribution currencies={displayCurrencies} /></div>
        </>}

        {snapshot ? (
          <>
            {includesToss &&
              <p data-portfolio-section="notice" className="text-sm text-muted-foreground">{t("portfolio.notices.toss")}</p>}
            <section data-portfolio-summary aria-label={displayCurrency} className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <Metric
                label={<>{partialValue ? t("portfolio.metrics.includedValue") : t("portfolio.metrics.total")}
                  {includedSources && <span className="ms-2 inline-block rounded bg-muted px-1.5 py-0.5 font-medium text-foreground">{includedSources}</span>}
                </>}
                value={money(totalDisplay, displayCurrency)}
                note={displayCurrency === "USD" ? money(displayValue(snapshot.totals.usd, snapshot.totals.cny, "CNY", snapshot.fx), "CNY") : money(snapshot.totals.usd)}
                warningNote={exclusionNote || undefined}
                icon={<WalletCards className="h-4 w-4" />}
              />
              <Metric
                label={t("portfolio.metrics.change")}
                value={dailyChange == null ? "—" : `${dailyChange >= 0 ? "+" : ""}${money(dailyChange, displayCurrency)}`}
                note={t("portfolio.metrics.changeNote")}
                tone={dailyChange == null ? undefined : dailyChange >= 0 ? "positive" : "danger"}
                icon={<Clock3 className="h-4 w-4" />}
              />
              <Metric
                label={t("portfolio.metrics.coverage")}
                value={percentage(coverage)}
                note={t("portfolio.metrics.coverageNote", { priced: displayMoney(snapshot.valuation?.priced_usd), cash: displayMoney(partialValue ? null : snapshot.valuation?.cash_usd) })}
                icon={<Database className="h-4 w-4" />}
              />
              <Metric
                label={t("portfolio.metrics.lastComplete")}
                value={latestCompleteAt ? new Date(latestCompleteAt).toLocaleTimeString(uiLocale(), { hour: "2-digit", minute: "2-digit" }) : "—"}
                note={dateTime(latestCompleteAt)}
                tone={snapshot.complete ? "positive" : "warning"}
                icon={snapshot.complete ? <CheckCircle2 className="h-4 w-4" /> : <AlertTriangle className="h-4 w-4" />}
              />
            </section>

            {!phoneLayout && analysisSections}

            {snapshot.warnings.length ? (
              <section data-portfolio-section="warnings" className="rounded-lg border border-warning/30 bg-warning/5 p-4 text-sm">
                <div className="mb-2 font-medium text-warning">{t("portfolio.page.warningsTitle")}</div>
                <div className="space-y-1.5">{snapshot.warnings.map((warning, index) => <div key={index} className="flex gap-2"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" /><span className="min-w-0 [overflow-wrap:anywhere]"><PortfolioNotice detail={snapshot.warning_details?.[index]} fallback={warning} /></span></div>)}</div>
              </section>
            ) : null}

            {!phoneLayout && accountsSection}

            <section data-portfolio-holdings aria-label={t("portfolio.holdings.title")} className="min-w-0 overflow-hidden rounded-xl border bg-card">
              <div className="flex flex-col gap-3 border-b p-4 lg:flex-row lg:items-center lg:justify-between">
                <div><h2 className="font-semibold">{t("portfolio.holdings.title")}</h2><p className="mt-1 text-xs text-muted-foreground">{t("portfolio.holdings.count", { count: positions.length })}</p></div>
                <div className="relative w-full lg:w-72"><Search className="pointer-events-none absolute start-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder={t("portfolio.holdings.search")} aria-label={t("portfolio.holdings.search")} className="min-h-11 w-full rounded-md border bg-background py-2 ps-9 pe-3 text-base sm:min-h-0 sm:text-sm" /></div>
              </div>
              {!snapshot.positions?.length ? (
                <p role="status" className="p-6 text-center text-sm text-muted-foreground">{t("portfolio.holdings.empty")}</p>
              ) : !positions.length ? (
                <NoMatchingRecords onClear={() => { setQuery(""); setSourceFilter("all"); }} />
              ) : phoneLayout ? <div data-mobile-holdings role="region" aria-label={t("portfolio.holdings.title")}>
                {positions.map((row, index) => <MobileHolding
                  key={`${row.source_id ?? row.broker}-${row.portfolio_id ?? ""}-${row.market}-${row.currency}-${row.symbol}-${index}`}
                  row={row} snapshot={snapshot} displayCurrency={displayCurrency}
                />)}
              </div> : <div role="region" tabIndex={0} aria-label={t("portfolio.holdings.title")} className="overflow-x-auto">
                <table className="w-full min-w-[1050px] text-sm">
                  <thead className="bg-muted/40 text-start text-xs text-muted-foreground"><tr><Th>{t("portfolio.holdings.colBroker")}</Th><Th>{t("portfolio.holdings.colSymbol")}</Th><Th>{t("portfolio.holdings.colType")}</Th><Th>{t("portfolio.holdings.colQuantity")}</Th>{showExposure && <Th>{t("portfolio.holdings.contractExposure")}</Th>}<Th>{t("portfolio.holdings.colCostPrice")}</Th><Th>{t("portfolio.holdings.colValue")}</Th><Th>{t("portfolio.holdings.colWeight")}</Th><Th>{t("portfolio.holdings.colPnl")}</Th><Th>{t("portfolio.holdings.colData")}</Th></tr></thead>
                  <tbody className="divide-y">
                    {positions.map((row, index) => {
                      const contract = row.asset_type === "contract" && ["mt5", "etoro"].includes(row.broker);
                      const weight = snapshot.totals.usd > 0 ? row.market_value_usd / snapshot.totals.usd : null;
                      const valueMain = row.priced ? money(displayValue(row.market_value_usd, row.market_value_cny, displayCurrency, snapshot.fx), displayCurrency) : "—";
                      const valueAlt = row.priced ? (displayCurrency === "USD" ? money(displayValue(row.market_value_usd, row.market_value_cny, "CNY", snapshot.fx), "CNY") : money(row.market_value_usd)) : contract ? null : t("portfolio.holdings.unpriced");
                      const pnlDisplay = displayValue(row.unrealized_pnl_usd, undefined, displayCurrency, snapshot.fx);
                      return <tr key={`${row.source_id ?? row.broker}-${row.portfolio_id ?? ""}-${row.market}-${row.currency}-${row.symbol}-${index}`} className="hover:bg-muted/20"><Td><div className="font-medium">{row.source_label ?? row.broker.toUpperCase()}</div><div className="mt-1 text-xs"><BrokerBadge broker={row.broker} /></div></Td><Td><div className="font-medium">{row.symbol} <span className="text-xs text-muted-foreground">{[row.market, row.currency].filter(Boolean).join(" · ")}</span></div><div className="max-w-52 truncate text-xs text-muted-foreground">{row.name}</div>{row.portfolio_id && <div className="text-xs text-muted-foreground">{row.portfolio_name} · {row.portfolio_id}</div>}{row.source_mtime && <div className="text-xs text-muted-foreground">{t("portfolio.imports.mtime", { time: dateTime(row.source_mtime) })}</div>}</Td><Td><span className="capitalize text-muted-foreground">{contract ? t("portfolio.holdings.marginContract") : row.asset_type === "fund" ? t("desk.modes.fund") : row.asset_type}</span></Td><Td>{quantity(row.quantity)}</Td>{showExposure && <Td><bdi className="whitespace-nowrap tabular-nums">{row.asset_type === "contract" ? money(row.contract_exposure_usd) : "—"}</bdi></Td>}<Td><div>{price(row.cost_price)}</div><div className="text-xs text-muted-foreground">{price(row.market_price)}</div>{row.price_as_of && <div className="text-xs text-muted-foreground">{t(row.asset_type === "fund" ? "portfolio.navAsOf" : "portfolio.quoteAsOf", { time: dateTime(row.price_as_of) })}</div>}{row.price_error && !(contract && row.price_error === "Margin contract. See account equity and gross exposure.") && <div className="max-w-52 text-xs text-danger">{row.price_error}</div>}</Td><Td><div className="font-medium">{valueMain}</div><div className="text-xs text-muted-foreground">{valueAlt}</div></Td><Td>{row.priced ? percentage(weight) : "—"}</Td><Td><span className={pnlDisplay == null ? "text-muted-foreground" : pnlDisplay >= 0 ? "text-positive" : "text-danger"}>{pnlDisplay == null ? "—" : money(pnlDisplay, displayCurrency)}</span></Td><Td>{contract && row.contract_exposure_usd != null ? <span className="text-xs text-muted-foreground">{t("portfolio.holdings.exposureOnly")}</span> : <DataBadge priced={row.priced} />}</Td></tr>;
                    })}
                  </tbody>
                </table>
              </div>}
            </section>

            {phoneLayout && <>{accountsSection}{analysisSections}</>}

            <div data-portfolio-section="rebalance"><RebalanceProposal onReview={targets => setDraft({ id: snapshot.snapshot_id, targets })} key={snapshot.snapshot_id + displayCurrency} snapshot={snapshot} /></div>
            <div data-portfolio-section="history"><HistoryChart history={history} currency={displayCurrency} /></div>

            <section data-portfolio-section="credentials" className="rounded-xl border bg-card p-5">
              <div className="mb-4 flex items-center gap-2"><KeyRound className="h-4 w-4 text-muted-foreground" /><h2 className="font-semibold">{t("portfolio.credentials.title")}</h2></div>
              <div className="grid gap-3 lg:grid-cols-3">{snapshot.accounts.map((account) => <CredentialCard key={account.source_id ?? account.broker} account={account} />)}</div>
            </section>
          </>
        ) : null}
      </div>
      {missingSettings ? (
        <ConnectionCenter open={editorOpen} onClose={() => setEditorOpen(false)} onChanged={reloadConnections} />
      ) : <PortfolioSourceEditor hasRate={(currency) => !!snapshot && displayValue(1, null, currency, snapshot.fx) != null} displayCurrencies={displayCurrencies} open={editorOpen} settings={portfolioSettings} catalog={sourceCatalog} saving={savingSettings} onClose={() => setEditorOpen(false)} onSave={savePortfolioSettings} onConnectionsChanged={reloadConnections} />}
    </div>
  );
}

function MobileHolding({ row, snapshot, displayCurrency }: {
  row: PortfolioPosition; snapshot: PortfolioSnapshot; displayCurrency: string;
}) {
  const { t } = useTranslation();
  const contract = row.asset_type === "contract" && ["mt5", "etoro"].includes(row.broker);
  const weight = snapshot.totals.usd > 0 ? row.market_value_usd / snapshot.totals.usd : 0;
  const valueMain = row.priced ? money(displayValue(row.market_value_usd, row.market_value_cny, displayCurrency, snapshot.fx), displayCurrency) : "—";
  const valueAlt = row.priced ? (displayCurrency === "USD"
    ? money(displayValue(row.market_value_usd, row.market_value_cny, "CNY", snapshot.fx), "CNY")
    : money(row.market_value_usd)) : contract ? null : t("portfolio.holdings.unpriced");
  const pnl = displayValue(row.unrealized_pnl_usd, undefined, displayCurrency, snapshot.fx);
  const exposureOnly = contract && row.contract_exposure_usd != null;
  const priceError = row.price_error && !(contract && row.price_error === "Margin contract. See account equity and gross exposure.")
    ? row.price_error : null;
  return <details data-mobile-holding className="portfolio-holding">
    <summary>
      <span className="portfolio-holding-identity">
        <bdi className="portfolio-holding-symbol">{row.symbol}</bdi>
        {row.name && row.name !== row.symbol && <span className="portfolio-holding-name">{row.name}</span>}
        <span className="portfolio-holding-source"><bdi>{row.source_label ?? row.broker.toUpperCase()}</bdi><bdi>{[row.market, row.currency].filter(Boolean).join(" · ")}</bdi></span>
      </span>
      <span className="portfolio-holding-value">
        <bdi>{valueMain}</bdi>
        <span className="portfolio-holding-unit">{displayCurrency}</span>
        {!row.priced ? <span className="portfolio-holding-state">{t(exposureOnly ? "portfolio.holdings.exposureOnly" : "portfolio.holdings.unpriced")}</span>
          : <span className={pnl == null ? "text-muted-foreground" : pnl >= 0 ? "text-positive" : "text-danger"}>
            {t("portfolio.holdings.colPnl")} <bdi>{pnl == null ? "—" : money(pnl, displayCurrency)}</bdi>
          </span>}
      </span>
      <ChevronDown className="portfolio-holding-chevron" size={15} aria-hidden="true" />
      {priceError && <span className="portfolio-holding-warning text-danger">{priceError}</span>}
      {exposureOnly && <span className="portfolio-holding-warning text-muted-foreground">{t("portfolio.holdings.contractExposure")} <bdi>{money(row.contract_exposure_usd)}</bdi></span>}
    </summary>
    <div className="portfolio-holding-details">
      {row.name && row.name !== row.symbol && <p>{row.name}</p>}
      <p><BrokerBadge broker={row.broker} /></p>
      <dl>
        <div><dt>{t("portfolio.holdings.colQuantity")}</dt><dd><bdi>{quantity(row.quantity)}</bdi></dd></div>
        <div><dt>{t("portfolio.holdings.colWeight")}</dt><dd><bdi>{row.priced ? percentage(weight) : "—"}</bdi></dd></div>
        <div><dt>{t("portfolio.holdings.colCostPrice")} · <bdi>{row.currency}</bdi></dt><dd><bdi>{price(row.cost_price)} / {price(row.market_price)}</bdi></dd></div>
        <div><dt>{t("portfolio.holdings.colType")}</dt><dd>{contract ? t("portfolio.holdings.marginContract") : row.asset_type === "fund" ? t("desk.modes.fund") : row.asset_type}</dd></div>
        <div><dt>{t("portfolio.holdings.colValue")} · <bdi>{displayCurrency === "USD" ? "CNY" : "USD"}</bdi></dt><dd><bdi>{valueAlt ?? "—"}</bdi></dd></div>
        <div><dt>{t("portfolio.holdings.colData")}</dt><dd>{exposureOnly ? t("portfolio.holdings.exposureOnly") : <DataBadge priced={row.priced} />}</dd></div>
        {!row.priced && <div><dt>{t("portfolio.holdings.colPnl")} · <bdi>{displayCurrency}</bdi></dt><dd className={pnl == null ? "text-muted-foreground" : pnl >= 0 ? "text-positive" : "text-danger"}><bdi>{pnl == null ? "—" : money(pnl, displayCurrency)}</bdi></dd></div>}
        {row.asset_type === "contract" && !exposureOnly && <div><dt>{t("portfolio.holdings.contractExposure")}</dt><dd><bdi>{money(row.contract_exposure_usd)}</bdi></dd></div>}
      </dl>
      {row.portfolio_id && <p><bdi>{row.portfolio_name} · {row.portfolio_id}</bdi></p>}
      {row.source_mtime && <p>{t("portfolio.imports.mtime", { time: dateTime(row.source_mtime) })}</p>}
      {row.price_as_of && <p>{t(row.asset_type === "fund" ? "portfolio.navAsOf" : "portfolio.quoteAsOf", { time: dateTime(row.price_as_of) })}</p>}
    </div>
  </details>;
}

/** Headline figure tile; `warningNote` is the amber caveat under the value. */
function Metric({ label, value, note, warningNote, icon, tone }: { label: ReactNode; value: string; note?: string; warningNote?: string; icon: ReactNode; tone?: "positive" | "danger" | "warning" }) {
  const toneClass = tone === "positive" ? "text-positive" : tone === "danger" ? "text-danger" : tone === "warning" ? "text-warning" : "";
  return <div data-portfolio-metric className="min-w-0 rounded-xl border bg-card p-4 sm:p-5">
    <div className="flex items-start justify-between gap-2 text-xs text-muted-foreground [&>svg]:shrink-0"><span className="min-w-0 [overflow-wrap:anywhere]">{label}</span>{icon}</div>
    <div className={`mt-3 text-2xl font-semibold tracking-tight [overflow-wrap:anywhere] ${toneClass}`}>{value}</div>
    {note ? <div className="mt-1 break-words text-xs text-muted-foreground" title={note}>{note}</div> : null}
    {warningNote ? <div className="mt-1 flex items-start gap-1.5 text-xs text-warning"><AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" /><span>{warningNote}</span></div> : null}
  </div>;
}

/**
 * Coerce a refresh payload into the shape the progress panel renders.
 *
 * Older backends reported per-source progress under `brokers`, and a source
 * entry can arrive as null; both are normalized here so a malformed payload
 * cannot take the page down mid-refresh.
 */
function normalizeRefreshState(state: PortfolioRefreshState | null | undefined): PortfolioRefreshState {
  const candidate = state?.sources ?? state?.brokers;
  const sources = candidate && typeof candidate === "object" && !Array.isArray(candidate)
    ? Object.fromEntries(Object.entries(candidate).map(([sourceId, item]) => [
        sourceId,
        item && typeof item === "object" ? item : { status: "pending" as const },
      ]))
    : {};
  return {
    running: Boolean(state?.running),
    current: typeof state?.current === "string" ? state.current : null,
    sources,
    brokers: sources,
  };
}

function RefreshProgress({ state, settings }: { state: PortfolioRefreshState; settings: PortfolioSettings | null }) {
  const { t } = useTranslation();
  const labels = new Map(settings?.sources.map((source) => [source.connection_id, source.label]) ?? []);
  const entries = Object.entries(normalizeRefreshState(state).sources ?? {});
  const statusLabel = (status: string) => status === "refreshing"
    ? t("portfolio.status.reading")
    : status === "ok"
      ? t("portfolio.status.done")
      : status === "error"
        ? t("portfolio.status.failed")
        : t("portfolio.status.waiting");
  return <section className="rounded-lg border bg-card p-4">
    <div className="mb-3 flex items-center gap-2 text-sm font-medium"><Loader2 className="h-4 w-4 animate-spin text-primary" />{t("portfolio.status.title")}</div>
    <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">{entries.map(([sourceId, item]) => {
      const status = item.status ?? "pending";
      return <div key={sourceId} className="flex items-center justify-between gap-3 rounded-md bg-muted/40 px-3 py-2 text-xs">
        <span className="truncate font-medium" title={labels.get(sourceId) ?? sourceId}>{labels.get(sourceId) ?? sourceId}</span>
        <span className={status === "ok" ? "text-positive" : status === "error" ? "text-danger" : "text-muted-foreground"}>{statusLabel(status)}</span>
      </div>;
    })}</div>
  </section>;
}

/**
 * One account tile. A source with `status === "error"` has no totals at all —
 * it renders the failure, the error text and the last successful read time
 * instead of a value, so nothing on the card suggests it is part of the total.
 */
function AccountCard({ account, active, displayCurrency, fx, onClick, onReconnect, onManage, onRetry, busy, actionsDisabled }: { account: PortfolioAccount; active: boolean; displayCurrency: string; fx: PortfolioSnapshot["fx"]; onClick: () => void; onReconnect?: () => void; onManage?: () => void; onRetry?: () => void; busy: boolean; actionsDisabled: boolean }) {
  const { t } = useTranslation();
  const failed = account.status === "error";
  const sourceLabel = useSourceLabel();
  const accountDisplay = displayValue(account.total_usd, account.total_cny, displayCurrency, fx);
  const accountError = new Map([
    ["binance_restricted_location", t("portfolio.accounts.binanceRestrictedLocation")],
    ["IbkrAccountOverlap", t("portfolio.accounts.ibkrOverlap")],
    ["DuplicateBrokerAccount", t("portfolio.accounts.duplicateAccount")],
    ["RobinhoodAccountMismatch", t("portfolio.accounts.accountMismatch")],
  ]).get(account.error_code ?? "") ?? account.error;
  return <div data-portfolio-account data-account-state={failed ? "error" : "ok"} role="button" tabIndex={0} aria-pressed={active}
    onClick={event => { if (!(event.target as Element).closest("details, button, a")) onClick(); }}
    onKeyDown={event => {
      if (event.target === event.currentTarget && (event.key === "Enter" || event.key === " ")) {
        event.preventDefault();
        onClick();
      }
    }} className={`cursor-pointer rounded-xl border bg-card p-5 transition ${active ? "border-primary ring-1 ring-primary/20" : "hover:border-primary/40"}`}>
    <div className="flex items-center justify-between gap-3">
      <div><div className="font-medium">{account.label ?? account.broker.toUpperCase()}</div><div className="mt-1 flex flex-wrap items-center gap-2 text-xs"><BrokerBadge broker={account.broker} /><span className="text-muted-foreground">{sourceLabel(account)}</span><PortfolioCompatibilityBadge compatibility={account.portfolio_compatibility} /></div></div>
      {onManage ? <AlertTriangle className="h-4 w-4 text-warning" /> : failed ? <WifiOff className="h-4 w-4 text-danger" /> : <CheckCircle2 className="h-4 w-4 text-positive" />}
    </div>
    {failed ? (
      <>
        <p className={onManage ? "mt-4 text-sm text-warning" : "mt-4 text-sm text-danger"}>
          {onManage ? t("portfolio.accounts.overlapExcluded") : t("portfolio.accounts.failed")}
        </p>
        <p className="mt-2 text-xs text-muted-foreground">{account.last_success_at ? t("portfolio.accounts.lastSuccess", { time: dateTime(account.last_success_at) }) : t("portfolio.accounts.noSuccess")}</p>
      </>
    ) : (
      <>
        <div className="mt-4 text-2xl font-semibold">{money(accountDisplay, displayCurrency)}</div>
        <div className="mt-1 text-xs text-muted-foreground">{displayCurrency === "USD" ? money(displayValue(account.total_usd, account.total_cny, "CNY", fx), "CNY") : money(account.total_usd)} · {t("portfolio.accounts.positions", { count: account.position_count ?? 0 })}</div>
        <AccountBalanceDetails balances={account.balance_details} />
        <div className="mt-4 flex flex-wrap items-center justify-between gap-x-3 gap-y-1 border-t pt-3 text-xs"><span className="text-positive">{account.source_kind === "extraetf" ? t("portfolio.imports.source") : t("portfolio.accounts.fresh")}</span><span className="text-muted-foreground">{dateTime(account.import_metadata?.source_mtime ?? account.last_success_at)}</span></div>
      </>
    )}
    {failed && accountError ? <p className="mt-3 line-clamp-2 text-xs text-muted-foreground" title={accountError}>{accountError}</p> : null}
    {failed && onReconnect ? <button onClick={(event) => { event.stopPropagation(); onReconnect(); }} disabled={actionsDisabled} className="mt-3 inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs disabled:opacity-50">{busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}{t("portfolio.accounts.reconnect")}</button> : null}
    {failed && onManage ? <button onClick={(event) => { event.stopPropagation(); onManage(); }} disabled={actionsDisabled} className="mt-3 inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs disabled:opacity-50"><Settings2 className="h-3.5 w-3.5" />{t("portfolio.page.manageAccounts")}</button> : null}
    {failed && onRetry ? <button onClick={(event) => { event.stopPropagation(); onRetry(); }} disabled={actionsDisabled} className="mt-3 inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs disabled:opacity-50">{busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}{t("portfolio.accounts.retryRead")}</button> : null}
  </div>;
}

function AccountBalanceDetails({ balances }: { balances: PortfolioAccount["balance_details"] }) {
  const { t } = useTranslation();
  const visible = balances?.filter((balance) => balance.cash_infos.length || balance.max_finance_amount != null || balance.remaining_finance_amount != null);
  if (!visible?.length) return null;
  const amount = (value: number | null, currency: string | null) => value == null ? "—" : currency ? money(value, currency) : value.toLocaleString();
  return <details className="mt-4 border-t pt-3 text-xs" onClick={(event) => event.stopPropagation()} onKeyDown={(event) => event.stopPropagation()}>
    <summary className="cursor-pointer font-medium">{t("portfolio.accounts.cashDetails")}</summary>
    {visible.map((balance, index) => <div key={index} className="mt-3 space-y-3">
      <div className="text-muted-foreground">{t("portfolio.accounts.reportingCurrency")}: {balance.currency ?? "—"}</div>
      {(balance.max_finance_amount != null || balance.remaining_finance_amount != null) && <dl className="grid grid-cols-2 gap-2">
        <div><dt className="text-muted-foreground">{t("portfolio.accounts.financingLimit")}</dt><dd>{amount(balance.max_finance_amount, balance.currency)}</dd></div>
        <div><dt className="text-muted-foreground">{t("portfolio.accounts.financingRemaining")}</dt><dd>{amount(balance.remaining_finance_amount, balance.currency)}</dd></div>
      </dl>}
      {balance.cash_infos.map((cash, cashIndex) => <div key={cashIndex} className="rounded-lg bg-muted/50 p-3">
        <div className="mb-2 font-medium">{cash.currency ?? "—"}</div>
        <dl className="grid grid-cols-2 gap-2">
          {("balance" in cash ? [
            ["portfolio.allocation.cash", cash.balance],
            ["portfolio.accounts.cashWithdrawable", cash.withdraw_cash],
          ] as const : [
            ["portfolio.accounts.cashAvailable", cash.available_cash],
            ["portfolio.accounts.cashWithdrawable", cash.withdraw_cash],
            ["portfolio.accounts.cashFrozen", cash.frozen_cash],
            ["portfolio.accounts.cashSettling", cash.settling_cash],
          ] as const).map(([key, value]) => <div key={key}>
            <dt className="text-muted-foreground">{t(key)}</dt>
            <dd className={value != null && value < 0 ? "text-danger" : ""}>{amount(value, cash.currency)}</dd>
          </div>)}
        </dl>
      </div>)}
    </div>)}
  </details>;
}

function BrokerBadge({ broker }: { broker: string }) {
  const color = BROKER_COLORS[broker.toUpperCase()] ?? "#7c8493";
  return <span className="inline-flex items-center gap-2 font-medium uppercase"><span className="h-2.5 w-2.5 rounded-full" style={{ backgroundColor: color }} />{broker}</span>;
}

function DataBadge({ priced }: { priced: boolean }) {
  const { t } = useTranslation();
  if (!priced) return <span className="rounded-full bg-muted px-2 py-1 text-xs text-muted-foreground">{t("portfolio.holdings.unpriced")}</span>;
  return <span className="rounded-full bg-positive/10 px-2 py-1 text-xs text-positive">{t("portfolio.holdings.priced")}</span>;
}

function PortfolioNotice({ detail, fallback }: {
  detail?: NonNullable<PortfolioSnapshot["warning_details"]>[number]; fallback: string;
}) {
  const { t } = useTranslation();
  if (!detail || detail.message !== fallback) return fallback;
  const items = detail.items?.join(", ");
  switch (detail.code) {
    case "import": return <>{t("portfolio.imports.hint")} {t("portfolio.imports.mtime", { time: dateTime(detail.modified) })} · {t("portfolio.imports.expires", { time: dateTime(detail.expires) })}</>;
    case "overlap": return t("portfolio.imports.overlap");
    case "cachedFx": return t("portfolio.notices.cachedFx");
    case "LongbridgePossibleOverlap": return t("portfolio.accounts.longbridgeOverlap");
    case "IbkrAccountOverlap": return <><bdi>{items}</bdi> · {t("portfolio.accounts.ibkrOverlap")}</>;
    case "DuplicateBrokerAccount": return <><bdi>{items}</bdi> · {t("portfolio.accounts.duplicateAccount")}</>;
    case "RobinhoodAccountMismatch": return <><bdi>{items}</bdi> · {t("portfolio.accounts.accountMismatch")}</>;
    case "failed": return <>{t("portfolio.accounts.failed")} · <bdi>{items}</bdi></>;
    case "unpriced": return <>{t("portfolio.holdings.unpriced")} · <bdi>{items}</bdi></>;
    case "excluded": return <>{t("portfolio.notices.excluded")} · <bdi>{items}</bdi></>;
    case "experimental": return <>{t("portfolio.notices.experimental")} · <bdi>{items}</bdi></>;
    case "usdtReference": return <>{t("portfolio.notices.usdtReference")} <bdi>{detail.rate}</bdi> · {dateTime(detail.observed)}</>;
    default: return fallback;
  }
}

function CredentialCard({ account }: { account: PortfolioAccount }) {
  const { t } = useTranslation();
  const auth = account.auth;
  const notice = auth?.readonly && (account.broker === "kis" || account.broker === "upbit" || account.broker === "toss")
    ? t(`portfolio.notices.${account.broker}`) : null;
  if (account.source_kind === "extraetf") return <div className="rounded-lg border p-4"><div className="font-medium">{account.label}</div><p className="mt-2 text-sm">{t("portfolio.imports.hint")}</p>{account.import_metadata && <><p className="mt-2 text-xs">{t("portfolio.imports.mtime", { time: dateTime(account.import_metadata.source_mtime) })}</p><p className="text-xs">{t("portfolio.imports.expires", { time: dateTime(account.import_metadata.expires_at) })}</p></>}</div>;
  const renewal = auth?.renewal === "automatic"
    ? t("portfolio.credentials.renewalAutomatic")
    : auth?.renewal === "session"
      ? t("portfolio.credentials.renewalSession")
      : t("portfolio.credentials.renewalProvider");
  return <div className="min-w-0 rounded-lg border p-4 [overflow-wrap:anywhere]">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="min-w-0"><span className="font-medium">{account.label ?? account.broker.toUpperCase()}</span><div className="mt-1 text-xs text-muted-foreground">{account.broker.toUpperCase()}</div></div>
      <span className={`rounded-full px-2 py-1 text-xs ${auth?.readonly ? "bg-positive/10 text-positive" : "bg-warning/10 text-warning"}`}>{auth?.readonly ? t("portfolio.credentials.readOnlyProfile") : t("portfolio.credentials.writableProfile")}</span>
    </div>
    <div className="mt-3 text-sm">{notice ? t("settings.apiKey") : auth?.method ?? "—"} · {renewal}</div>
    <p className="mt-1 text-xs text-muted-foreground">{notice ?? auth?.detail ?? "—"}</p>
  </div>;
}

type AllocationDatum = { id?: string; name: string; value: number; connector?: string };

function AllocationPie({ title, data, centerLabel, onSelect, currency, fx, note }: { note?: string; currency: string; fx: PortfolioSnapshot["fx"]; title: string; data: AllocationDatum[]; centerLabel: string; onSelect?: (id: string) => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const { i18n: instance } = useTranslation();
  const dark = useThemeDark();
  useEffect(() => {
    if (!ref.current || ref.current.clientWidth === 0) return;
    const theme = getChartTheme();
    const element = ref.current;
    const needsCompactLegend = () => element.clientWidth < 460;
    let compact = needsCompactLegend();
    const total = data.reduce((sum, item) => sum + item.value, 0);
    const shares = new Map(data.map(item => [item.name, percentage(total ? item.value / total : null)]));
    const legendLayout = () => ({
      orient: compact ? "vertical" : "horizontal",
      height: compact ? 54 : 24,
      itemWidth: 12,
      itemHeight: 10,
      formatter: (name: string) => compact && shares.has(name) ? `${name}  ${shares.get(name)}` : name,
    });
    const mounted = mountChart(element, false, () => {
      const next = needsCompactLegend();
      if (next !== compact) {
        compact = next;
        mounted.chart.setOption({ legend: legendLayout(), series: [{ label: { show: !compact }, labelLine: { show: !compact } }] });
      }
    });
    const chart = mounted.chart;
    const brokerPalette = data.map((item) => BROKER_COLORS[(item.connector ?? item.name).toUpperCase()]).filter(Boolean);
    const palette = new Set(brokerPalette).size === data.length ? brokerPalette : HOLDING_COLORS;
    chart.setOption({
      backgroundColor: "transparent",
      color: palette,
      tooltip: {
        trigger: "item",
        backgroundColor: theme.tooltipBg,
        borderColor: theme.tooltipBorder,
        textStyle: { color: theme.tooltipText },
        formatter: (params: { name: string; value: number; percent: number }) => `${escapeHtml(params.name)}<br/>${money(displayValue(params.value, null, currency, fx), currency)} · ${slicePercentage(params.percent)}`,
      },
      legend: { type: "scroll", ...legendLayout(), bottom: 0, left: "center", textStyle: { color: theme.textColor }, pageTextStyle: { color: theme.textColor } },
      series: [{ type: "pie", radius: ["46%", "70%"], center: ["50%", "43%"], avoidLabelOverlap: true, padAngle: 2, itemStyle: { borderRadius: 5 }, label: { show: !compact, color: theme.textColor, formatter: (params: { name: string; percent: number }) => params.percent >= 2 ? `${params.name}\n${slicePercentage(params.percent)}` : "", fontSize: 12 }, labelLine: { show: !compact, length: 10, length2: 7, lineStyle: { color: theme.gridColor } }, labelLayout: { hideOverlap: true }, data }],
      graphic: [{ type: "text", left: "center", top: "39%", style: { text: centerLabel, textAlign: "center", fill: theme.textColor, fontSize: 12, fontWeight: 600 } }],
    });
    const select = (params: { dataIndex?: number }) => { const item = params.dataIndex == null ? undefined : data[params.dataIndex]; if (item && onSelect) onSelect(item.id ?? item.name); };
    chart.on("click", select);
    return () => { chart.off("click", select); mounted.dispose(); };
  }, [data, centerLabel, onSelect, currency, fx, dark, instance.language]);
  return <div className="min-w-0 rounded-xl border bg-card p-5">
    <h2 className="font-semibold">{title}</h2>
    <div ref={ref} className="h-80 w-full" />
    {note && <p className="mt-2 flex items-start gap-2 border-t pt-3 text-sm text-muted-foreground">
      <AlertTriangle aria-hidden className="mt-0.5 size-4 shrink-0 text-warning" />
      <span className="break-words">{note}</span>
    </p>}
  </div>;
}

function historyValue(row: PortfolioHistoryPoint, currency: string) {
  if (row.fx_stale) return null;
  const value = currency === "USD" ? row.total_usd : currency === "CNY" ? row.total_cny
    : row.converted_totals?.[currency] ?? (currency === "HKD" ? row.total_hkd : currency === "EUR" ? row.total_eur : null);
  return value == null || !Number.isFinite(Number(value)) ? null : Number(value);
}

function HistoryChart({ history, currency = "USD" }: { history: PortfolioHistoryPoint[]; currency?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const { t, i18n: instance } = useTranslation();
  const dark = useThemeDark();
  useEffect(() => {
    if (!ref.current || ref.current.clientWidth === 0) return;
    const theme = getChartTheme();
    const mounted = mountChart(ref.current);
    const chart = mounted.chart;
    const rows = history.slice(-180);
    chart.setOption({
      backgroundColor: "transparent",
      grid: { left: 18, right: 18, top: 25, bottom: 28, containLabel: true },
      tooltip: {
        trigger: "axis",
        backgroundColor: theme.tooltipBg,
        borderColor: theme.tooltipBorder,
        textStyle: { color: theme.tooltipText },
        formatter: (items: Array<{ dataIndex: number }>) => {
          const row = rows[items[0]?.dataIndex];
          if (!row) return "";
          const value = historyValue(row, currency);
          return `${dateTime(row.created_at)}<br/>${money(value, currency)}`;
        },
      },
      xAxis: { type: "category", boundaryGap: false, data: rows.map((row) => new Date(row.created_at).toLocaleString(uiLocale(), { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })), axisLabel: { color: theme.textColor, hideOverlap: true }, axisLine: { lineStyle: { color: theme.gridColor } } },
      yAxis: { type: "value", scale: true, axisLabel: { color: theme.textColor, formatter: (v: number) => compactMoney(v, currency) }, splitLine: { lineStyle: { color: theme.gridColor, opacity: 0.45 } } },
      series: [{ type: "line", data: rows.map(row => historyValue(row, currency)), connectNulls: false, smooth: false, symbol: rows.length < 30 || rows.some(row => historyValue(row, currency) == null) ? "circle" : "none", lineStyle: { width: 2, color: "#4f6edb" }, itemStyle: { color: "#4f6edb" }, areaStyle: { color: "rgba(79,110,219,0.10)" } }],
    });
    return () => mounted.dispose();
  }, [history, dark, instance.language, currency]);
  return <section className="rounded-xl border bg-card p-5">
    <div className="flex items-start justify-between gap-3">
      <div><h2 className="font-semibold">{t("portfolio.history.title")}</h2><p className="mt-1 text-xs text-muted-foreground">{t("portfolio.history.hint")}</p></div>
      <span className="rounded-full bg-positive/10 px-2 py-1 text-xs text-positive">{t("portfolio.history.count", { count: history.length })}</span>
    </div>
    {history.some(row => row.fx_stale) && <p className="mt-2 text-xs text-muted-foreground">{t("portfolio.history.fxGap")}</p>}
    {history.length ? <div ref={ref} className="mt-4 h-64 w-full" /> : <div className="flex h-44 items-center justify-center text-sm text-muted-foreground">{t("portfolio.history.empty")}</div>}
  </section>;
}

function Th({ children }: { children: ReactNode }) { return <th className="whitespace-nowrap px-4 py-3 font-medium">{children}</th>; }
function Td({ children }: { children: ReactNode }) { return <td className="px-4 py-3">{children}</td>; }
