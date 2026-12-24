import { deskPage } from "@/components/desk/ui";
import { downloadBlob } from "@/lib/download";
import { ResearchObject } from "@/components/ui/ResearchObject";
import { formatBarTime, useBarTimeMode } from "@/lib/barTime";
import { useReportStatus } from "@/lib/runReports";
import { LinkResearch } from "@/components/projects/LinkResearch";
import { lazy, Suspense, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate } from "react-router";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  FileText,
  GitCompare,
  Loader2,
  RefreshCw,
  Search,
  Download,
  X,
} from "lucide-react";
import { api, type PublishedReport, type ReportPart, type ReportPage, type ReportSource } from "@/lib/api";
import { formatMetricVal } from "@/lib/formatters";
import { cn } from "@/lib/utils";

const ReportPreview = lazy(() => import("./ReportPreview"));
const PAGE = 30;
const sources = ["", "backtest", "research", "review", "desk", "portfolio", "agent"] as const;
const extension: Record<ReportPart, string> = {
  metrics: "csv", trades: "csv", targets: "csv", positions: "csv", equity: "csv",
  pdf: "pdf", markdown: "md", analysis: "json",
};

type SortMode = "created_desc" | "created_asc" | "return_desc" | "sharpe_desc";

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

  return (
    <div className="min-h-screen">
      <div className={deskPage}>
        <section className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-3">
            <div>
              <h1 className="text-2xl font-semibold tracking-tight">{t("reports.title")}</h1>
              <p className="mt-2 max-w-2xl text-sm text-muted-foreground">{t("reports.subtitle")}</p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setRefresh((v) => v + 1)}
            disabled={loading || invalidDates}
            className="inline-flex items-center gap-2 rounded-md border px-4 py-2 text-sm font-medium transition hover:bg-muted disabled:opacity-50"
          >
            {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
            {t("reports.refresh")}
          </button>
        </section>

        <div className="flex flex-wrap gap-x-5 gap-y-1 border-b">
          {sources.map((item) => (
            <button key={item} type="button" aria-pressed={item === source}
              className={cn("border-b-2 py-2 text-sm font-medium", item === source
                ? "border-primary text-primary" : "border-transparent text-muted-foreground hover:text-foreground")}
              onClick={() => change({ source: item, statusFilter: "all", sortMode: "created_desc" })}>
              {t(`reports.${item || "all"}`)}
            </button>
          ))}
        </div>
        <section className="flex flex-wrap items-center gap-2 text-sm [&_select]:min-w-0 [&_select]:max-w-full">
          <label className="relative min-w-0 flex-[2_1_16rem]">
            <Search className="pointer-events-none absolute start-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <input
              maxLength={300} value={query}
              onChange={(event) => change({ query: event.target.value })}
              placeholder={t("reports.searchPlaceholder")}
              aria-label={t("alphaZoo.search")}
              className="w-full rounded-md border bg-background py-2 ps-9 pe-3 text-sm outline-none transition focus:border-primary"
            />
          </label>
          <select
            value={statusFilter}
            onChange={(event) => change({ statusFilter: event.target.value })}
            className="flex-[1_1_9rem] rounded-md border bg-background px-2 py-2"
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
              className="min-w-0 flex-1 bg-transparent py-2"
              aria-label={t("reports.startDate")}
            />
            <span aria-hidden className="text-muted-foreground">–</span>
            <input
              type="date"
              value={endDate}
              min={startDate || undefined}
              aria-invalid={invalidDates}
              onChange={(event) => change({ endDate: event.target.value })}
              className="min-w-0 flex-1 bg-transparent py-2"
              aria-label={t("reports.endDate")}
            />
          </div>
          <select
            value={sortMode}
            onChange={(event) => change({ sortMode: event.target.value as SortMode })}
            className="flex-[1_1_9rem] rounded-md border bg-background px-2 py-2"
            aria-label={t("reports.sort")}
          >
            <option value="created_desc">{t("reports.sortNewest")}</option>
            <option value="created_asc">{t("reports.sortOldest")}</option>
            {(!source || source === "backtest") && <><option value="return_desc">{t("reports.sortReturn")}</option>
            <option value="sharpe_desc">{t("reports.sortSharpe")}</option></>}
          </select>
        </section>
        {filtered && <div className="flex flex-wrap items-center gap-2 text-sm">
          {invalidDates && <span role="alert" className="text-destructive">{t("reports.invalidDates")}</span>}
          <button type="button" className="ms-auto inline-flex items-center gap-1 text-primary hover:underline"
            onClick={() => change({ query: "", statusFilter: "all", startDate: "", endDate: "" })}>
            <X className="size-3.5" aria-hidden />{t("reports.clearFilters")}
          </button>
        </div>}

        {page && !error && !loading && <>
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
            <span role="status" className="tabular-nums">{t("reports.count", {
              shown: page.total > PAGE ? `${offset + 1}–${offset + page.items.length}` : page.items.length,
              total: page.total,
            })}</span>
            {(offset > 0 || page.total > PAGE) && <div className="flex items-center gap-3">
              <button className="disabled:opacity-40" disabled={!offset} onClick={() => change({ offset: Math.max(0, offset - PAGE) })}>{t("reports.previous")}</button>
              <span className="font-mono">{1 + offset / PAGE} / {Math.ceil(page.total / PAGE)}</span>
              <button className="disabled:opacity-40" disabled={offset + PAGE >= page.total} onClick={() => change({ offset: offset + PAGE })}>{t("reports.next")}</button>
            </div>}
          </div>
          {page.errors.length > 0 && <p role="alert" className="text-sm text-warning">{t("reports.unavailable")} · {page.errors.map((s) => t(`reports.${s}`)).join(", ")}</p>}
        </>}

        {loading ? (
          <div className="grid gap-3">
            {[1, 2, 3, 4].map((item) => (
              <div key={item} className="h-28 animate-pulse rounded-md border bg-muted/40" />
            ))}
          </div>
        ) : null}

        {!loading && error ? (
          <section className="rounded-md border border-warning/30 bg-warning/5 p-5">
            <div className="flex items-center gap-2 font-medium text-warning">
              <AlertTriangle className="h-5 w-5" />
              {t("reports.unavailable")}
            </div>
            <p className="mt-2 text-sm text-muted-foreground">{error}</p>
          </section>
        ) : null}

        {!loading && !error && page && !page.items.length && !page.errors.length ? (
          <section className="rounded-md border border-dashed p-8 text-center">
            {empty ? <ResearchObject shape="document" /> : <FileText className="mx-auto h-8 w-8 text-muted-foreground" />}
            <h2 className="mt-3 font-medium">{empty ? t("reports.emptyTitle") : t("reports.noMatchesTitle")}</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              {empty ? t("reports.emptyBody") : t("reports.noMatchesBody")}
            </p>
            {empty && <Link to="/" className="mt-5 inline-flex rounded-md bg-primary px-4 py-2 text-sm text-primary-foreground">{t("navigation.startResearch")}</Link>}
          </section>
        ) : null}

        {!loading && !error && page && page.items.length > 0 ? (
          <section className="divide-y border-y">
            {page.items.map((run) => (
              <ReportRow key={JSON.stringify([run.source, run.run_id, run.variant, run.version])} run={run} />
            ))}
          </section>
        ) : null}
      </div>
    </div>
  );
}

function ReportRow({ run }: { run: PublishedReport }) {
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
        <div className="break-words font-medium">
          {study && run.study_action ? t(`researchLab.${run.study_action}`)
            : run.source === "portfolio" ? t("paper.snapshot")
            : run.run_id.startsWith("personal-") ? t("paper.personal") : run.prompt || t(`reports.${run.source}`)}
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {href ? <Link className="break-all font-mono hover:underline" to={href}>{title}</Link> : <span className="break-all font-mono">{title}</span>}
          {run.codes?.slice(0,6).join(" ")}
          {(run.start_date || run.end_date) && <bdi>{t("reports.dataPeriod", { period: period(run.start_date) })}</bdi>}
          {run.evaluation_start_date && <bdi>{t("reports.evaluation", { period: period(run.evaluation_start_date) })}</bdi>}
          {run.observed_period && <bdi>{t("reports.observedPeriod", { period: period(...run.observed_period) })}</bdi>}
        </div>
      </div>
      <div className="flex flex-col items-start gap-2 lg:items-end">
        {backtest && <div className="flex items-center gap-4 text-end">
          <MetricPill label={t("reports.return")} value={formatOptionalMetric("total_return", run.total_return)} />
          <MetricPill label={t("reports.sharpe")} value={formatOptionalMetric("sharpe", run.sharpe)} />
        </div>}
        <div className="flex flex-wrap items-center gap-3 text-xs">
          {backtest && !run.variant && success && <LinkResearch evidence={{run_id:run.run_id,report_sha256:pinned}} />}
          {backtest && !run.variant && <Link className="inline-flex items-center gap-1 hover:underline" to={`/compare?${params}&baseline=${encodeURIComponent(run.run_id)}`}><GitCompare className="size-3.5" />{t("reports.compare")}</Link>}
          {href && <Link className="inline-flex items-center gap-1 font-medium text-primary hover:underline" to={href}>{t("reports.fullReport")}<ArrowRight className="size-3.5" /></Link>}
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

function formatRunDate(value: string, unknownLabel: string, language: string): string {
  const parsed = new Date(value);
  if (!Number.isFinite(parsed.getTime())) return value || unknownLabel;
  return new Intl.DateTimeFormat(language, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(parsed);
}
