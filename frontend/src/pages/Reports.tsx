import { downloadBlob } from "@/lib/download";
import { ResearchObject } from "@/components/ui/ResearchObject";
import { formatBarTime, useBarTimeMode } from "@/lib/barTime";
import { useReportStatus } from "@/lib/runReports";
import { LinkResearch } from "@/components/projects/LinkResearch";
import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState } from "react";
import { usePhoneLayout } from "@/hooks/usePhoneLayout";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate } from "react-router";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  FileText,
  GitCompare,
  Loader2,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Download,
  X,
} from "lucide-react";
import { api, type PublishedReport, type ReportPart, type ReportPage, type ReportSource } from "@/lib/api";
import { formatMetricVal } from "@/lib/formatters";
import { cn } from "@/lib/utils";
import "./mobile-reports.css";

const ReportPreview = lazy(() => import("./ReportPreview"));
const PAGE = 30;
const sources = ["", "backtest", "research", "review", "desk", "portfolio", "agent"] as const;
const extension: Record<ReportPart, string> = {
  metrics: "csv", trades: "csv", targets: "csv", positions: "csv", equity: "csv",
  pdf: "pdf", markdown: "md", analysis: "json",
};

const sortLabels = {
  created_desc: "reports.sortNewest",
  created_asc: "reports.sortOldest",
  return_desc: "reports.sortReturn",
  sharpe_desc: "reports.sortSharpe",
} as const;
type SortMode = keyof typeof sortLabels;

type Filters = {
  source: ReportSource | "";
  offset: number;
  query: string;
  statusFilter: string;
  startDate: string;
  endDate: string;
  sortMode: SortMode;
};

const initialFilters: Filters = {
  source: "", offset: 0, query: "", statusFilter: "all", startDate: "", endDate: "", sortMode: "created_desc",
};

export function Reports() {
  const { t } = useTranslation();
  const reportStatus = useReportStatus();
  const location = useLocation();
  const navigate = useNavigate();
  const phoneLayout = usePhoneLayout();
  const pageRef = useRef<HTMLDivElement>(null);
  const restoredScroll = useRef(false);
  const [filtersOpen, setFiltersOpen] = useState(() => !!location.state?.reportFiltersOpen);
  // Keep the view on Back, without putting research queries in a URL or saving report contents.
  const [filters, setFilters] = useState<Filters>(() => location.state?.reportFilters ?? initialFilters);
  const { source, offset, query, statusFilter, startDate, endDate, sortMode } = filters;
  function change(values: Partial<Filters>) {
    setFilters(current => ({ ...current, offset: 0, ...values }));
  }
  const [page, setPage] = useState<ReportPage>();
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const statuses = page?.statuses ?? [];
  const statusOptions = Array.from(new Set(["all", ...statuses, statusFilter]));
  const filtered = !!(query || statusFilter !== "all" || startDate || endDate);
  const empty = !source && !filtered && !offset;
  const invalidDates = !!(startDate && endDate && Date.parse(startDate) > Date.parse(endDate));
  const secondaryFilterCount = [source, statusFilter !== "all", startDate || endDate, sortMode !== "created_desc"].filter(Boolean).length;
  const phoneFiltered = filtered || secondaryFilterCount > 0;
  const appliedConditions = [
    source ? t(`reports.${source}`) : "",
    statusFilter !== "all" ? reportStatus(statusFilter) : "",
    startDate || endDate ? [startDate, endDate].filter(Boolean).join(` ${t("reports.to")} `) : "",
    sortMode !== "created_desc" ? t(sortLabels[sortMode]) : "",
  ].filter(Boolean);

  useLayoutEffect(() => {
    if (!phoneLayout || loading || !page || restoredScroll.current) return;
    restoredScroll.current = true;
    const scrollTop = location.state?.reportScrollTop;
    const container = pageRef.current?.closest("main") ?? document.scrollingElement;
    if (container && typeof scrollTop === "number" && Number.isFinite(scrollTop)) {
      container.scrollTop = scrollTop;
    }
  }, [phoneLayout, loading, page, location.state]);

  function rememberReadingPosition() {
    if (!phoneLayout) return;
    const container = pageRef.current?.closest("main") ?? document.scrollingElement;
    void navigate({ pathname: location.pathname, search: location.search, hash: location.hash }, {
      replace: true, preventScrollReset: true,
      state: { ...location.state, reportFilters: filters, reportFiltersOpen: filtersOpen, reportScrollTop: container?.scrollTop ?? 0 },
    });
  }
  useEffect(() => {
    if (invalidDates) {
      setLoading(false);
      setPage(undefined);
      setError(null);
      return;
    }
    const controller = new AbortController();
    const params = new URLSearchParams({ source, order: sortMode, limit: String(PAGE), offset: String(offset) });
    if (query.trim()) params.set("search", query.trim());
    if (statusFilter !== "all") params.set("status", statusFilter);
    if (startDate) params.set("since", String(Date.parse(startDate + "T00:00:00") / 1000));
    if (endDate) {
      const end = new Date(endDate + "T00:00:00");
      end.setDate(end.getDate() + 1);
      params.set("until", String(end.getTime() / 1000));
    }
    setError(null);
    setLoading(true);
    const loadPage = () => {
      api.reports(params, controller.signal).then((result) => {
        if (controller.signal.aborted) return;
        if (offset > 0 && offset >= result.total) {
          setPage(undefined);
          change({ offset: Math.max(0, (Math.ceil(result.total / PAGE) - 1) * PAGE) });
          return;
        }
        setPage(result);
        // Only a settled response updates history. Keystrokes and aborted requests never do.
        if (filters !== initialFilters && filters !== location.state?.reportFilters) {
          void navigate({ pathname: location.pathname, search: location.search, hash: location.hash }, {
            replace: true, preventScrollReset: true, state: { ...location.state, reportFilters: filters },
          });
        }
      }).catch(() => {
        if (!controller.signal.aborted) setError(t("reports.loadError"));
      }).finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    };
    const timer = query.trim() ? setTimeout(loadPage, 180) : undefined;
    if (timer === undefined) loadPage();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [query, statusFilter, source, startDate, endDate, sortMode, offset, invalidDates, refresh, t]);

  const sourceControls = (
    <div role="group" aria-label={t("reports.all")} className="flex flex-wrap gap-x-5 gap-y-1 border-b">
      {sources.map((item) => (
        <button key={item} type="button" aria-pressed={item === source}
          className={cn("min-h-11 border-b-2 py-2 text-sm font-medium", phoneLayout ? "min-w-11" : "sm:min-h-0", item === source
            ? "border-primary text-primary" : "border-transparent text-muted-foreground hover:text-foreground")}
          onClick={() => change({ source: item, statusFilter: "all", sortMode: "created_desc" })}>
          {t(`reports.${item || "all"}`)}
        </button>
      ))}
    </div>
  );
  const searchControl = (
    <label className={cn("report-search relative min-w-0", phoneLayout ? "block w-full" : "flex-[2_1_16rem]")}>
      <Search className="pointer-events-none absolute start-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
      <input
        maxLength={300} value={query}
        onChange={(event) => change({ query: event.target.value })}
        placeholder={t("reports.searchPlaceholder")}
        aria-label={t("alphaZoo.search")}
        className={cn("min-h-11 w-full rounded-md border bg-background py-2 ps-9 pe-3 text-base outline-none transition focus:border-primary", !phoneLayout && "sm:min-h-0 sm:text-sm")}
      />
    </label>
  );
  const extraControls = <>
    <select
      value={statusFilter}
      onChange={(event) => change({ statusFilter: event.target.value })}
      className="min-h-11 flex-[1_1_9rem] rounded-md border bg-background px-2 py-2 sm:min-h-0"
      aria-label={t("settings.status")}
    >
      {statusOptions.map((status) => (
        <option key={status} value={status}>
          {status === "all" ? t("reports.allStatuses") : reportStatus(status)}
        </option>
      ))}
    </select>
    <div className="flex min-w-0 flex-[1_1_18rem] items-center gap-1 rounded-md border bg-background px-2 focus-within:border-primary">
      <input
        type="date"
        value={startDate}
        max={endDate || undefined}
        aria-invalid={invalidDates}
        onChange={(event) => change({ startDate: event.target.value })}
        className="min-h-11 w-0 min-w-0 flex-1 bg-transparent py-2 sm:min-h-0"
        aria-label={t("reports.startDate")}
      />
      <span aria-hidden className="text-muted-foreground">–</span>
      <input
        type="date"
        value={endDate}
        min={startDate || undefined}
        aria-invalid={invalidDates}
        onChange={(event) => change({ endDate: event.target.value })}
        className="min-h-11 w-0 min-w-0 flex-1 bg-transparent py-2 sm:min-h-0"
        aria-label={t("reports.endDate")}
      />
    </div>
    <select
      value={sortMode}
      onChange={(event) => change({ sortMode: event.target.value as SortMode })}
      className="min-h-11 flex-[1_1_9rem] rounded-md border bg-background px-2 py-2 sm:min-h-0"
      aria-label={t("reports.sort")}
    >
      <option value="created_desc">{t("reports.sortNewest")}</option>
      <option value="created_asc">{t("reports.sortOldest")}</option>
      {(!source || source === "backtest") && <><option value="return_desc">{t("reports.sortReturn")}</option>
      <option value="sharpe_desc">{t("reports.sortSharpe")}</option></>}
    </select>
  </>;

  return (
    <div ref={pageRef} className={cn("report-library min-h-screen min-w-0 px-4 sm:p-6 lg:p-8", phoneLayout ? "py-4" : "py-6")}>
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-4">
        <section className={cn("flex justify-between gap-3", phoneLayout ? "items-center" : "flex-wrap items-start")}>
          <div className={cn("space-y-3", phoneLayout && "min-w-0 flex-1")}>
            <div>
              <h1 className={cn("font-semibold tracking-tight", phoneLayout ? "text-xl" : "text-2xl")}>{t("reports.title")}</h1>
              <p className={phoneLayout ? "sr-only" : "mt-2 max-w-2xl text-sm text-muted-foreground"}>{t("reports.subtitle")}</p>
            </div>
          </div>
          <button
            type="button"
            aria-label={t("reports.refresh")}
            onClick={() => setRefresh((v) => v + 1)}
            disabled={loading || invalidDates}
            className={cn("inline-flex min-h-11 shrink-0 items-center gap-2 rounded-md py-2 text-sm font-medium transition hover:bg-muted disabled:opacity-50", phoneLayout ? "min-w-11 justify-center" : "border px-4 sm:min-h-0")}
          >
            {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
            {!phoneLayout && t("reports.refresh")}
          </button>
        </section>

        {phoneLayout ? (
          <section className="report-filters space-y-2">
            {searchControl}
            <div className="report-filter-toolbar flex min-h-11 items-center justify-between gap-2">
              <button type="button" aria-label={t("mobile.filters")} aria-expanded={filtersOpen}
                aria-controls="report-filter-options" aria-describedby={appliedConditions.length ? "report-active-filters" : undefined}
                onClick={() => setFiltersOpen(open => !open)}
                className={cn("inline-flex min-h-11 items-center gap-2 rounded-md px-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                  secondaryFilterCount ? "text-primary" : "text-muted-foreground")}>
                <SlidersHorizontal className="size-4" aria-hidden />
                {t("mobile.filters")}
                {secondaryFilterCount > 0 && <span aria-hidden className="rounded-full bg-primary/10 px-1.5 text-xs tabular-nums">{secondaryFilterCount}</span>}
                <ChevronDown className={cn("size-3.5", filtersOpen && "rotate-180")} aria-hidden />
              </button>
              {phoneFiltered && <button type="button" onClick={() => change(initialFilters)}
                className="inline-flex min-h-11 items-center gap-1 rounded-md px-2 text-sm text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40">
                <X className="size-3.5" aria-hidden />{t("reports.clearFilters")}
              </button>}
            </div>
            {appliedConditions.length > 0 && <p id="report-active-filters" className="text-xs leading-relaxed text-muted-foreground [overflow-wrap:anywhere]">
              {appliedConditions.join(" · ")}
            </p>}
            <div id="report-filter-options" hidden={!filtersOpen} className="space-y-3 border-b pb-4">
              {sourceControls}
              <section className="flex min-w-0 flex-col gap-2 text-base [&_input]:min-h-11 [&_input]:text-base [&_select]:min-w-0 [&_select]:max-w-full [&_select]:text-base [&>div]:min-h-11 [&>div]:flex-auto [&>select]:min-h-11 [&>select]:flex-auto">
                {extraControls}
              </section>
            </div>
          </section>
        ) : <>
          {sourceControls}
          <section className="flex min-w-0 flex-wrap items-center gap-2 text-base sm:text-sm [&_select]:min-w-0 [&_select]:max-w-full">
            {searchControl}
            {extraControls}
          </section>
        </>}
        {phoneLayout && invalidDates && <p role="alert" className="text-sm text-destructive">{t("reports.invalidDates")}</p>}
        {!phoneLayout && filtered && <div className="flex flex-wrap items-center gap-2 text-sm">
          {invalidDates && <span role="alert" className="text-destructive">{t("reports.invalidDates")}</span>}
          <button type="button" className="ms-auto inline-flex min-h-11 items-center gap-1 text-primary hover:underline sm:min-h-0"
            onClick={() => change({ query: "", statusFilter: "all", startDate: "", endDate: "" })}>
            <X className="size-3.5" aria-hidden />{t("reports.clearFilters")}
          </button>
        </div>}

        {page && !error && !loading && <>
          <div className="report-count flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
            <span role="status" className="tabular-nums">{t("reports.count", {
              shown: page.total > PAGE ? `${offset + 1}–${offset + page.items.length}` : page.items.length,
              total: page.total,
            })}</span>
            {(offset > 0 || page.total > PAGE) && <div className="flex items-center gap-3">
              <button className={cn("min-h-11 disabled:opacity-40", !phoneLayout && "sm:min-h-0")} disabled={!offset} onClick={() => change({ offset: Math.max(0, offset - PAGE) })}>{t("reports.previous")}</button>
              <span className="font-mono">{1 + offset / PAGE} / {Math.ceil(page.total / PAGE)}</span>
              <button className={cn("min-h-11 disabled:opacity-40", !phoneLayout && "sm:min-h-0")} disabled={offset + PAGE >= page.total} onClick={() => change({ offset: offset + PAGE })}>{t("reports.next")}</button>
            </div>}
          </div>
          {page.errors.length > 0 && <p role="alert" className="text-sm text-warning">{t("reports.unavailable")} · {page.errors.map((s) => t(`reports.${s}`)).join(", ")}</p>}
        </>}

        {loading ? (
          <div className={phoneLayout ? "report-loading" : "grid gap-3"} aria-hidden>
            {[1, 2, 3, 4].map((item) => (
              <div key={item} className="h-28 animate-pulse rounded-md border bg-muted/40" />
            ))}
          </div>
        ) : null}

        {!loading && error ? (
          <section className="report-error rounded-md border border-warning/30 bg-warning/5 p-5">
            <div className="flex items-center gap-2 font-medium text-warning">
              <AlertTriangle className="h-5 w-5" />
              {t("reports.unavailable")}
            </div>
            <p className="mt-2 text-sm text-muted-foreground">{error}</p>
          </section>
        ) : null}

        {!loading && !error && page && !page.items.length && !page.errors.length ? (
          <section className="report-empty rounded-md border border-dashed p-8 text-center">
            {empty ? <ResearchObject shape="document" /> : <FileText className="mx-auto h-8 w-8 text-muted-foreground" />}
            <h2 className="mt-3 font-medium">{empty ? t("reports.emptyTitle") : t("reports.noMatchesTitle")}</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              {empty ? t("reports.emptyBody") : t("reports.noMatchesBody")}
            </p>
            {empty && <Link to="/" className="mt-5 inline-flex rounded-md bg-primary px-4 py-2 text-sm text-primary-foreground">{t("navigation.startResearch")}</Link>}
          </section>
        ) : null}

        {!loading && !error && page && page.items.length > 0 ? (
          <section className="report-list divide-y border-y">
            {page.items.map((run) => (
              <ReportRow key={JSON.stringify([run.source, run.run_id, run.variant, run.version])} run={run} phoneLayout={phoneLayout} onRead={rememberReadingPosition} />
            ))}
          </section>
        ) : null}
      </div>
    </div>
  );
}

function ReportRow({ run, phoneLayout, onRead }: { run: PublishedReport; phoneLayout: boolean; onRead: () => void }) {
  const { t, i18n } = useTranslation();
  const timeMode = useBarTimeMode();
  const reportStatus = useReportStatus();
  const period = (start?: string, end = run.end_date) =>
    [start, end].map(day => formatBarTime(day || "?", timeMode)).join(" – ");
  const [preview, setPreview] = useState<"pdf" | "markdown">();
  const [part, setPart] = useState(run.parts[0]);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const pinned = run.report_sha256 ?? undefined;
  const backtest = run.source === "backtest";
  const params = new URLSearchParams({ version: run.version });
  if (pinned) params.set("report_sha256", pinned);
  if (run.variant) params.set("variant", run.variant);
  const study = run.source === "research";
  const href = run.source === "review" && run.project_id && run.project_revision
    ? `/projects/${encodeURIComponent(run.project_id)}?${new URLSearchParams({ note: run.project_revision })}`
    : study && pinned
    ? `/research-lab?${new URLSearchParams({ job: run.run_id, report_sha256: pinned })}`
    : backtest ? `/runs/${run.run_id}?${params}` : run.source === "desk" ? `/desk/runs/${encodeURIComponent(run.run_id)}?${params}` : null;
  const title = run.run_id + (run.variant ? " / " + run.variant : "");
  const reportTitle = study && run.study_action ? t(`researchLab.${run.study_action}`)
    : run.source === "portfolio" ? t("paper.snapshot")
    : run.run_id.startsWith("personal-") ? t("paper.personal") : run.prompt || t(`reports.${run.source}`);
  const success = ["success","complete","completed","done"].includes(run.status);
  async function download() {
    setBusy(true);
    setFailed(false);
    try {
      const file = await api.reportFile(run, part);
      const name = [run.source, run.codes?.slice(0, 3).join("-") ?? "", run.run_id, run.variant, run.version.slice(0, 12), part]
        .filter(Boolean).map(value => value.replace(/[^\p{L}\p{N}._-]+/gu, "_").slice(0, 48)).join("-");
      downloadBlob(file, name + "." + extension[part], 1000);
    } catch {
      setFailed(true);
    } finally { setBusy(false); }
  }
  const exportControl = part && <div className="report-export flex min-w-0 max-w-full items-center rounded-md border bg-card">
    <select value={part} disabled={busy} aria-label={t("reports.export")} className="min-h-11 min-w-0 max-w-40 bg-transparent px-2 py-2 text-base sm:min-h-0 sm:text-xs" onChange={(e) => setPart(e.target.value as ReportPart)}>
      {run.parts.map((key) => <option key={key} value={key}>{t(`reports.${key}`)}</option>)}
    </select>
    <button type="button" className="inline-flex min-h-11 shrink-0 items-center gap-1 border-s px-3 py-2 hover:text-primary sm:min-h-0 sm:px-2" disabled={busy} onClick={() => void download()}>
      <Download className="size-3.5" />{t("reports.export")}
    </button>
  </div>;
  if (phoneLayout) return (
    <article className="phone-report-row">
      <div className="phone-report-meta">
        <span>{t(`reports.${run.source}`)}</span>
        <time dateTime={run.created_at}>{formatRunDate(run.created_at, t("reports.unknown"), i18n.language, backtest)}</time>
      </div>
      {href ? <Link className="phone-report-title" to={href} onClick={onRead}>
        <span>{reportTitle}</span><ArrowRight className="size-4 rtl:rotate-180" aria-hidden />
      </Link> : <p className="phone-report-title">{reportTitle}</p>}
      <div className="phone-report-status">
        <span className={success ? "text-success" : undefined}>
          {success && <CheckCircle2 className="size-3.5" aria-hidden />}{reportStatus(run.status)}
        </span>
        {((backtest && !pinned) || run.report_hash_origin === "read_time" || run.source === "review") && <span>{t("reports.unverified")}</span>}
        {!!run.codes?.length && <span><bdi>{run.codes.slice(0, 6).join(" · ")}</bdi></span>}
      </div>
      {backtest && <dl className="phone-report-metrics">
        <div><dt>{t("reports.return")}</dt><dd>{formatOptionalMetric("total_return", run.total_return)}</dd></div>
        <div><dt>{t("reports.sharpe")}</dt><dd>{formatOptionalMetric("sharpe", run.sharpe)}</dd></div>
      </dl>}
      <details className="phone-report-options">
        <summary>{t("agent.moreOptions")}<ChevronDown className="size-3.5" aria-hidden /></summary>
        <div className="phone-report-extra">
          <p className="break-all font-mono text-xs text-muted-foreground"><bdi>{title}</bdi></p>
          {(run.start_date || run.end_date) && <p className="text-xs text-muted-foreground">{run.start_date || "?"} {t("reports.to")} {run.end_date || "?"}</p>}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
            {href && <Link className="inline-flex min-h-11 items-center gap-1 text-primary" to={href} onClick={onRead}>{t("reports.fullReport")}<ArrowRight className="size-3.5 rtl:rotate-180" /></Link>}
            {backtest && !run.variant && <Link className="inline-flex min-h-11 items-center gap-1" to={`/compare?${params}&baseline=${encodeURIComponent(run.run_id)}`}><GitCompare className="size-3.5" />{t("reports.compare")}</Link>}
            {backtest && !run.variant && success && <LinkResearch evidence={{run_id:run.run_id,report_sha256:pinned}} />}
          {(part === "pdf" || part === "markdown") && <button type="button" className="underline"
            onClick={() => setPreview(part)}>{t("reports.preview")}</button>}
          {preview && <Suspense fallback={<progress />}>
            <ReportPreview key={preview} run={run} part={preview} close={() => setPreview(undefined)} />
          </Suspense>}
            {exportControl}
          </div>
        </div>
      </details>
      {failed && <p role="alert" className="text-xs text-destructive">{t("reports.reload")}</p>}
    </article>
  );
  return (
    <article className="grid min-w-0 items-center gap-3 py-5 lg:grid-cols-[minmax(0,1fr)_auto]">
      <div className="min-w-0 space-y-1.5">
        <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
          <span className="font-medium text-foreground">{t(`reports.${run.source}`)}</span>
          <time dateTime={run.created_at}>{formatRunDate(run.created_at, t("reports.unknown"), i18n.language)}</time>
          <span className={cn("inline-flex items-center gap-1", success && "text-success")}>
            {success && <CheckCircle2 className="size-3" />}
            {reportStatus(run.status)}
          </span>
          {((backtest && !pinned) || run.report_hash_origin === "read_time" || run.source === "review") && <span>{t("reports.unverified")}</span>}
        </div>
        <div className="font-medium [overflow-wrap:anywhere]">{reportTitle}</div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground [overflow-wrap:anywhere]">
          {href ? <Link className="break-all font-mono hover:underline" to={href}>{title}</Link> : <span className="break-all font-mono">{title}</span>}
          {run.codes?.slice(0,6).join(" ")}
          {(run.start_date || run.end_date) && <bdi>{t("reports.dataPeriod", { period: period(run.start_date) })}</bdi>}
          {run.evaluation_start_date && <bdi>{t("reports.evaluation", { period: period(run.evaluation_start_date) })}</bdi>}
          {run.observed_period && <bdi>{t("reports.observedPeriod", { period: period(...run.observed_period) })}</bdi>}
        </div>
      </div>
      <div className="flex min-w-0 flex-col items-start gap-2 lg:items-end">
        {backtest && <div className="flex items-center gap-4 text-end">
          <MetricPill label={t("reports.return")} value={formatOptionalMetric("total_return", run.total_return)} />
          <MetricPill label={t("reports.sharpe")} value={formatOptionalMetric("sharpe", run.sharpe)} />
        </div>}
        <div className="flex max-w-full flex-wrap items-center gap-x-3 gap-y-1 text-xs">
          {backtest && !run.variant && success && <LinkResearch evidence={{run_id:run.run_id,report_sha256:pinned}} />}
          {backtest && !run.variant && <Link className="inline-flex items-center gap-1 hover:underline" to={`/compare?${params}&baseline=${encodeURIComponent(run.run_id)}`}><GitCompare className="size-3.5" />{t("reports.compare")}</Link>}
          {href && <Link className="inline-flex items-center gap-1 font-medium text-primary hover:underline" to={href} onClick={onRead}>{t("reports.fullReport")}<ArrowRight className="size-3.5" /></Link>}
          {(part === "pdf" || part === "markdown") && <button type="button" className="underline"
            onClick={() => setPreview(part)}>{t("reports.preview")}</button>}
          {preview && <Suspense fallback={<progress />}>
            <ReportPreview key={preview} run={run} part={preview} close={() => setPreview(undefined)} />
          </Suspense>}
          {part && <div className="flex items-center rounded-md border bg-card">
            <select value={part} disabled={busy} aria-label={t("reports.export")} className="max-w-40 bg-transparent px-2 py-2" onChange={(e) => setPart(e.target.value as ReportPart)}>
              {run.parts.map((key) => <option key={key} value={key}>{t(`reports.${key}`)}</option>)}
            </select>
            <button type="button" className="inline-flex items-center gap-1 border-s px-2 py-2 hover:text-primary" disabled={busy} onClick={() => void download()}>
              <Download className="size-3.5" />{t("reports.export")}
            </button>
          </div>}
        </div>
        {failed && <p role="alert" className="text-xs text-destructive">{t("reports.reload")}</p>}
      </div>
    </article>
  );
}

function MetricPill({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-20">
      <div className="text-[11px] uppercase text-muted-foreground">{label}</div>
      <div className="font-mono text-sm font-medium">{value}</div>
    </div>
  );
}

function formatOptionalMetric(key: string, value: number | undefined): string {
  return Number.isFinite(value) ? formatMetricVal(key, value as number) : "-";
}

function formatRunDate(value: string, unknownLabel: string, language: string, compact = false): string {
  const parsed = new Date(value);
  if (!Number.isFinite(parsed.getTime())) return value || unknownLabel;
  return new Intl.DateTimeFormat(language, {
    year: "numeric",
    month: "short",
    day: "numeric",
    ...(compact ? {} : { hour: "2-digit", minute: "2-digit", second: "2-digit" } as const),
  }).format(parsed);
}
