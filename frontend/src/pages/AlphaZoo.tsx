import { Ledger } from "@/components/portfolio/ReviewLedger";
import { WorkspaceBook } from "@/components/projects/ResearchBook";
import { deskPage } from "@/components/desk/ui";
import { AlphaStrategyBuilder } from "./AlphaStrategyBuilder";
import i18n from '@/i18n';
/**
 * Alpha Zoo — browse / detail / bench views.
 *
 * Routing model: a single page component, three URL shapes:
 *   /alpha-zoo                 → browse view
 *   /alpha-zoo/bench           → bench runner
 *   /alpha-zoo/:alphaId        → alpha detail
 *
 * Bench and compare views use a shared recoverable job hook for snapshots
 * and their progress/result/done/error EventSource events.
 */

import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";
import {
  Layers,
  Search,
  Play,
  ArrowLeft,
  ArrowLeftRight,
  Loader2,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  Library,
} from "lucide-react";
import { cn } from "@/lib/utils";
import {
  api,
  type AlphaSummary,
  type AlphaDetailResponse,
  type AlphaBenchResult,
  type AlphaBenchTopRow,
  type AlphaCompareResult,
} from "@/lib/api";
import { useChartLifecycle } from "@/hooks/useChartLifecycle";
import { getChartTheme } from "@/lib/chart-theme";
import { useAnalysisState } from "@/hooks/useAnalysisState";
import { useAlphaJob } from "@/hooks/useAlphaJob";
import type { AlphaReadiness } from "@/lib/api";

/* ---------- Constants ---------- */

// IMPORTANT: The Kakushadze 101 zoo must use the author's name as the label.
// The legacy / trademark name is forbidden by a CI grep gate — do not add it.
const ZOO_CARDS = ["qlib158", "alpha101", "gtja191", "academic", "fundamental"] as const;

// Factor-metadata universes for the browse filter; GET /alpha/list filters on
// these directly (they are the values shown in each alpha's "universe" column).
const FILTER_UNIVERSE_OPTIONS = [
  { value: "equity_us" },
  { value: "equity_cn" },
  { value: "equity_hk" },
  { value: "equity_in" },
  { value: "equity_kr" },
  { value: "crypto" },
  { value: "futures" },
];

const PAGE_SIZE = 50;

/* ---------- Helpers ---------- */

function fmtNum(v: unknown, digits = 3): string {
  const n = Number(v);
  if (!Number.isFinite(n)) return "—";
  return n.toFixed(digits);
}

function metaString(meta: Record<string, unknown>, key: string): string {
  const v = meta[key];
  if (v === undefined || v === null || v === "") return "—";
  if (Array.isArray(v)) return v.join(", ");
  return String(v);
}

/* ---------- Page entry ---------- */

export function AlphaZoo() {
  const params = useParams<{ alphaId?: string }>();
  const { pathname } = useLocation();

  // Internal view selection
  if (pathname === "/alpha-zoo/bench") {
    return <BenchView />;
  }
  if (pathname === "/alpha-zoo/compare") {
    return <CompareView />;
  }
  if (params.alphaId) {
    return <DetailView alphaId={params.alphaId} />;
  }
  return <BrowseView />;
}

/* ---------- Browse view ---------- */

function BrowseView() {
  const [alphas, setAlphas] = useState<AlphaSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [draft, setDraft] = useAnalysisState("alpha-browse", { zooFilter: "", themeFilter: "", universeFilter: "", search: "", visibleCount: PAGE_SIZE, selected: [] as string[] });
  const { zooFilter, themeFilter, universeFilter, search, visibleCount } = draft;
  const selected = new Set(draft.selected);
  const setZooFilter = (zooFilter: string) => setDraft((d) => ({ ...d, zooFilter, visibleCount: PAGE_SIZE }));
  const setThemeFilter = (themeFilter: string) => setDraft((d) => ({ ...d, themeFilter, visibleCount: PAGE_SIZE }));
  const setUniverseFilter = (universeFilter: string) => setDraft((d) => ({ ...d, universeFilter, visibleCount: PAGE_SIZE }));
  const setSearch = (search: string) => setDraft((d) => ({ ...d, search, visibleCount: PAGE_SIZE }));
  const setVisibleCount = (update: number | ((n: number) => number)) => setDraft((d) => ({ ...d, visibleCount: typeof update === "function" ? update(d.visibleCount) : update }));
  const [failed, setFailed] = useState(false);
  const [total, setTotal] = useState(0);
  const toggleSelected = (id: string) => setDraft((d) => ({ ...d, selected: d.selected.includes(id) ? d.selected.filter((v) => v !== id) : [...d.selected, id] }));

  const selectedAlpha = selected.size === 1 ? alphas.find((a) => selected.has(a.id)) : undefined;
  // Retain the existing US/CN preference for factors that support several markets.
  const selectedBenchUniverse = selectedAlpha?.universe.includes("equity_us") ? "sp500"
    : selectedAlpha?.universe.includes("equity_cn") ? "csi300"
    : selectedAlpha?.universe.includes("equity_in") ? "nifty100"
    : selectedAlpha?.universe.includes("equity_hk") ? "hsi" : "csi300";

  const compareHref =
    selected.size >= 2
      ? `/alpha-zoo/compare?ids=${[...selected].map(encodeURIComponent).join(",")}`
      : "/alpha-zoo/compare";

  useEffect(() => {
    if (failed) return;
    let alive = true;
    setLoading(true);
    api
      .listAlphas({
        limit: 1000,
      })
      .then((res) => {
        if (!alive) return;
        setAlphas(res.alphas);
        setTotal(res.total);
      })
      .catch(() => { if (alive) setFailed(true); })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [failed]);

  const themeOptions = useMemo(() => {
    const set = new Set<string>();
    for (const a of alphas) for (const t of a.theme || []) set.add(t);
    return Array.from(set).sort();
  }, [alphas]);

  const candidates = useMemo(() => {
    const q = search.trim().toLowerCase();
    return alphas.filter((a) => (!themeFilter || a.theme?.includes(themeFilter))
      && (!universeFilter || a.universe?.includes(universeFilter))
      && (!q || a.id.toLowerCase().includes(q) || (a.nickname || "").toLowerCase().includes(q)));
  }, [alphas, search, themeFilter, universeFilter]);
  const filtered = zooFilter ? candidates.filter(a => a.zoo === zooFilter) : candidates;

  const visible = filtered.slice(0, visibleCount);

  return (
    <div className={deskPage}>
      {/* Hero */}
      <div className="space-y-2">
        <div className="flex items-center gap-2 text-xs text-muted-foreground uppercase tracking-wide">
          <Layers className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.title")}
        </div>
        <h1 className="text-2xl font-semibold tracking-tight">
          {loading || failed
            ? i18n.t("alphaZoo.prebuiltAlphaLoading")
            : i18n.t("alphaZoo.prebuiltAlpha", { count: total })}
        </h1>
        <p className="text-sm text-muted-foreground max-w-2xl">
          {i18n.t("alphaZoo.browseDesc")}
        </p>
      </div>

      {/* Zoo cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5 gap-4">
        {ZOO_CARDS.map((zoo) => {
          const active = zooFilter === zoo;
          return (
            <button
              key={zoo}
              aria-pressed={active}
              type="button"
              onClick={() => setZooFilter(active ? "" : zoo)}
              className={cn(
                "text-left rounded-xl border border-border/60 bg-card p-4 space-y-2 shadow-sm transition",
                "bg-none hover:bg-muted/60",
                active && "border-primary/40 bg-primary/10 text-primary",
              )}
            >
              <div className="flex items-center justify-between">
                <Library className="h-5 w-5 text-primary" aria-hidden="true" />
                <span className="text-xs font-mono text-muted-foreground">
                  {loading || failed ? "—" : candidates.filter(a => a.zoo === zoo).length}
                </span>
              </div>
              <h3 className="font-semibold text-sm leading-tight">{i18n.t(`alphaZoo.zooCardTitle.${zoo}`)}</h3>
              <p className="text-xs text-muted-foreground line-clamp-3">
                {i18n.t(`alphaZoo.zooCardDesc.${zoo}`)}
              </p>
            </button>
          );
        })}
      </div>

      {/* Filter bar */}
      <div className="flex flex-col md:flex-row md:items-end gap-3 rounded-xl border border-border/60 bg-card p-4 shadow-sm">
        <div className="flex-1 min-w-0">
          <label htmlFor="alpha-search" className="text-xs text-muted-foreground block mb-1">
            {i18n.t("alphaZoo.search")}
          </label>
          <div className="relative">
            <Search
              className="absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-muted-foreground"
              aria-hidden="true"
            />
            <input
              id="alpha-search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={i18n.t("alphaZoo.searchPlaceholder")}
              className="w-full pl-9 pr-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30"
            />
          </div>
        </div>
        <div className="md:w-40">
          <label htmlFor="alpha-zoo-filter" className="text-xs text-muted-foreground block mb-1">{i18n.t("alphaZoo.zoo")}</label>
          <select
            id="alpha-zoo-filter"
            value={zooFilter}
            onChange={(e) => setZooFilter(e.target.value)}
            className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30"
          >
            <option value="">{i18n.t("alphaZoo.allZoos")}</option>
            {ZOO_CARDS.map((zoo) => (
              <option key={zoo} value={zoo}>
                {i18n.t(`alphaZoo.zooCardTitle.${zoo}`)}
              </option>
            ))}
          </select>
        </div>
        <div className="md:w-40">
          <label htmlFor="alpha-theme-filter" className="text-xs text-muted-foreground block mb-1">
            {i18n.t("alphaZoo.theme")}
          </label>
          <select
            id="alpha-theme-filter"
            value={themeFilter}
            onChange={(e) => setThemeFilter(e.target.value)}
            className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30"
          >
            <option value="">{i18n.t("alphaZoo.allThemes")}</option>
            {themeOptions.map((tname) => (
              <option key={tname} value={tname}>
                {i18n.t("alphaZoo.themes." + tname, { defaultValue: tname })}
              </option>
            ))}
          </select>
        </div>
        <div className="md:w-44">
          <label htmlFor="alpha-universe-filter" className="text-xs text-muted-foreground block mb-1">
            {i18n.t("alphaZoo.universe")}
          </label>
          <select
            id="alpha-universe-filter"
            value={universeFilter}
            onChange={(e) => setUniverseFilter(e.target.value)}
            className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30"
          >
            <option value="">{i18n.t("alphaZoo.allUniverses")}</option>
            {FILTER_UNIVERSE_OPTIONS.map((u) => (
              <option key={u.value} value={u.value}>
                {i18n.t("alphaZoo.universeOption." + u.value as any)}
              </option>
            ))}
          </select>
        </div>
        <Link
          to={compareHref}
          className="inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg border border-border/60 text-sm font-medium hover:bg-muted/60 hover:text-foreground transition"
          title={i18n.t("alphaZoo.compareTooltip")}
        >
          <ArrowLeftRight className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.compare")}
          {selected.size >= 2 ? ` (${selected.size})` : ""}
        </Link>
        <Link
          to={selected.size === 1 ? `/alpha-zoo/bench?alpha_id=${encodeURIComponent([...selected][0])}&zoo=${encodeURIComponent(selectedAlpha?.zoo ?? "alpha101")}&universe=${selectedBenchUniverse}` : selected.size > 1 ? compareHref : "/alpha-zoo/bench"}
          className="inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg bg-primary text-primary-foreground text-sm font-medium hover:opacity-90 transition"
        >
          <Play className="h-3.5 w-3.5" aria-hidden="true" /> {selected.size ? i18n.t("analysis.evaluateSelected", { count: selected.size }) : i18n.t("alphaZoo.runBenchmark")}
        </Link>
      </div>

      {selected.size > 0 && <AlphaStrategyBuilder ids={draft.selected} />}
      <p className="text-sm text-muted-foreground">{i18n.t("analysis.factorSelectionHint")}</p>
      {/* Table */}
      {/* TODO(v0.2): switch to react-window if alpha count exceeds 5000 */}
      <div className="overflow-hidden rounded-xl border border-border/60 bg-card shadow-sm">
        <div className="overflow-x-auto">
          <table className="w-full text-sm" aria-label={i18n.t("alphaZoo.alphaCatalogue")}>
            <caption className="sr-only">{i18n.t("alphaZoo.alphaCatalogue")}</caption>
            <thead>
              <tr className="border-b bg-muted/40 text-[11px] uppercase tracking-wide text-muted-foreground [&_th]:font-medium">
                <th className="w-10 px-3 py-2.5">
                  <span className="sr-only">{i18n.t("alphaZoo.selectForCompare")}</span>
                </th>
                <th className="text-left px-4 py-2.5">
                  {i18n.t("alphaZoo.id")}
                </th>
                <th className="text-left px-4 py-2.5">
                  {i18n.t("alphaZoo.zoo")}
                </th>
                <th className="text-left px-4 py-2.5">
                  {i18n.t("alphaZoo.theme")}
                </th>
                <th className="text-left px-4 py-2.5 hidden md:table-cell">
                  {i18n.t("alphaZoo.universe")}
                </th>
                <th className="text-right px-4 py-2.5" title={i18n.t("alphaZoo.predictiveHalfLifeTitle")}>
                  {i18n.t("alphaZoo.decayDays")}
                </th>
              </tr>
            </thead>
            <tbody>
              {failed ? (
                <tr><td colSpan={6} className="px-4 py-8 text-center">
                  <span role="alert">{i18n.t("alphaZoo.failedToLoadAlphas")}</span>{" "}
                  <button type="button" className="underline" onClick={() => setFailed(false)}>{i18n.t("runtime.retry")}</button>
                </td></tr>
              ) : loading ? (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-muted-foreground">
                    <Loader2 className="h-4 w-4 animate-spin inline mr-2" aria-hidden="true" />
                    {i18n.t("alphaZoo.loadingAlphas")}
                  </td>
                </tr>
              ) : visible.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-muted-foreground">
                    {i18n.t("alphaZoo.noAlphasMatch")}
                    {(zooFilter || themeFilter || universeFilter || search) && (
                      <button type="button" className="ms-2 underline" onClick={() => setDraft(d => ({
                        ...d, search: "", themeFilter: "", universeFilter: "", zooFilter: "", visibleCount: PAGE_SIZE,
                      }))}>{i18n.t("reports.clearFilters")}</button>
                    )}
                  </td>
                </tr>
              ) : (
                visible.map((a) => (
                  <tr
                    key={`${a.zoo}:${a.id}`}
                    className={cn(
                      "border-b last:border-0 hover:bg-muted/40",
                      selected.has(a.id) && "bg-primary/10",
                    )}
                  >
                    <td className="px-3 py-2">
                      <input
                        type="checkbox"
                        checked={selected.has(a.id)}
                        onChange={() => toggleSelected(a.id)}
                        aria-label={i18n.t("alphaZoo.selectAlphaForCompare" as any, { id: a.id })}
                        className="h-4 w-4 rounded border-input accent-primary cursor-pointer"
                      />
                    </td>
                    <td className="px-4 py-2 font-mono text-xs">
                      <Link
                        to={`/alpha-zoo/${encodeURIComponent(a.id)}`}
                        className="text-primary hover:underline"
                      >
                        {a.id}
                      </Link>
                      {a.nickname && (
                        <span className="ml-2 text-muted-foreground font-sans">
                          {a.nickname}
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-2 text-xs">{a.zoo}</td>
                    <td className="px-4 py-2 text-xs text-muted-foreground">
                      {(a.theme || []).map((t) => i18n.t("alphaZoo.themes." + t, { defaultValue: t })).join(", ") || "—"}
                    </td>
                    <td className="px-4 py-2 text-xs text-muted-foreground hidden md:table-cell">
                      {(a.universe || []).map((u) => i18n.t("alphaZoo.universeOption." + u, { defaultValue: u })).join(", ") || "—"}
                    </td>
                    <td className="px-4 py-2 text-right font-mono tabular-nums text-xs">
                      {a.decay_horizon ?? "—"}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
        {!loading && visible.length < filtered.length && (
          <div className="border-t p-3 flex items-center justify-between text-xs text-muted-foreground">
            <span>
              {i18n.t("alphaZoo.showingOf", { visible: visible.length, total: filtered.length })}
            </span>
            <button
              type="button"
              onClick={() => setVisibleCount((c) => c + PAGE_SIZE)}
              className="px-3 py-1 rounded-md border border-border/60 hover:bg-muted/60 hover:text-foreground transition"
            >
              {i18n.t("alphaZoo.loadMore")}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

/* ---------- Detail view ---------- */

interface DetailProps {
  alphaId: string;
}

function DetailView({ alphaId }: DetailProps) {
  const [detail, setDetail] = useState<AlphaDetailResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();
  const readiness = useReadiness();

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    api
      .getAlpha(alphaId)
      .then((res) => {
        if (alive) setDetail(res);
      })
      .catch((err: unknown) => {
        if (!alive) return;
        const msg = err instanceof Error ? err.message : i18n.t("alphaZoo.failedToLoadAlpha" as any);
        setError(msg);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [alphaId]);

  if (loading) {
    return (
      <div className="p-8 flex items-center justify-center text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin mr-2" aria-hidden="true" /> {i18n.t("alphaZoo.loadingAlpha", { id: alphaId })}
      </div>
    );
  }

  if (error || !detail) {
    return (
      <div className="p-8 max-w-3xl mx-auto space-y-4">
        <Link to="/alpha-zoo" className="text-sm text-muted-foreground hover:text-foreground inline-flex items-center gap-1">
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.backToAlphaZoo")}
        </Link>
        <div className="rounded-xl border border-border/60 bg-card p-5 shadow-sm">
          <h2 className="font-semibold text-sm mb-1 flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 text-warning" aria-hidden="true" /> {i18n.t("alphaZoo.couldNotLoad")}
          </h2>
          <p className="text-sm text-muted-foreground">{error || i18n.t("alphaZoo.unknownError")}</p>
        </div>
      </div>
    );
  }

  const a = detail.alpha;
  const meta = a.meta || {};
  const formulaLatex = (meta["formula_latex"] as string | undefined) || "";
  const nickname = (meta["nickname"] as string | undefined) || "";
  // An alpha's metadata universes (equity_us, equity_kr, ...) are not bench
  // universes: readiness names the market each benchmark represents. Drop the
  // prefill when no benchmark covers the alpha's markets (e.g. Korea), or
  // until readiness arrives, rather than handing BenchView a value its
  // selector cannot hold.
  const benchUniverse = benchUniverseForMarkets(readiness, (meta["universe"] as string[] | undefined) || []);

  // Keep period in sync with the BenchView form default so the prefilled
  // form values match what users see if they click "Run bench" from here.
  const benchHref = benchUniverse
    ? `/alpha-zoo/bench?zoo=${encodeURIComponent(a.zoo)}&universe=${encodeURIComponent(benchUniverse)}&period=2020-2025&alpha_id=${encodeURIComponent(a.id)}`
    : `/alpha-zoo/bench?zoo=${encodeURIComponent(a.zoo)}&period=2020-2025&alpha_id=${encodeURIComponent(a.id)}`;

  return (
    <div className="p-4 md:p-8 max-w-4xl mx-auto space-y-6">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <Link
          to="/alpha-zoo"
          className="text-sm text-muted-foreground hover:text-foreground inline-flex items-center gap-1"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.backToAlphaZoo")}
        </Link>
        <button
          type="button"
          onClick={() => navigate(benchHref)}
          className="inline-flex items-center gap-2 px-3 py-1.5 rounded-md bg-primary text-primary-foreground text-xs font-medium hover:opacity-90 transition"
        >
          <Play className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("analysis.evaluateFactor")}
        </button>
      </div>

      {/* Title */}
      <div className="space-y-1">
        <div className="flex items-center gap-2 flex-wrap">
          <h1 className="font-mono text-2xl font-semibold tracking-tight">
            {a.id}
          </h1>
          <span className="text-xs px-2 py-0.5 rounded-full bg-primary/10 text-primary font-medium">
            {a.zoo}
          </span>
        </div>
        {nickname && (
          <p className="text-sm text-muted-foreground">{nickname}</p>
        )}
      </div>

      {/* Formula */}
      <section className="space-y-2">
        <h2 className="text-sm font-semibold text-muted-foreground">{i18n.t("alphaZoo.formula")}</h2>
        <pre className="overflow-x-auto rounded-xl border border-border/60 bg-muted/40 p-4 text-xs leading-relaxed shadow-sm">
          <code>{formulaLatex || i18n.t("alphaZoo.noFormula")}</code>
        </pre>
      </section>

      {/* Metadata */}
      <section className="space-y-2">
        <h2 className="text-sm font-semibold text-muted-foreground">{i18n.t("alphaZoo.metadata")}</h2>
        <div className="overflow-x-auto rounded-xl border border-border/60 bg-card shadow-sm">
          <table className="w-full text-sm">
            <tbody>
              <MetaRow
                label={i18n.t("alphaZoo.theme")}
                value={
                  Array.isArray(meta.theme)
                    ? meta.theme.map((t: string) => i18n.t("alphaZoo.themes." + t, { defaultValue: t })).join(", ")
                    : typeof meta.theme === "string"
                    ? i18n.t("alphaZoo.themes." + meta.theme, { defaultValue: meta.theme })
                    : "—"
                }
              />
              <MetaRow
                label={i18n.t("alphaZoo.universe")}
                value={
                  Array.isArray(meta.universe)
                    ? meta.universe.map((u: string) => i18n.t("alphaZoo.universeOption." + u, { defaultValue: u })).join(", ")
                    : typeof meta.universe === "string"
                    ? i18n.t("alphaZoo.universeOption." + meta.universe, { defaultValue: meta.universe })
                    : "—"
                }
              />
              <MetaRow label={i18n.t("alphaZoo.frequency")} value={metaString(meta, "frequency")} />
              <MetaRow label={i18n.t("alphaZoo.decayHorizon")} value={metaString(meta, "decay_horizon")} />
              <MetaRow label={i18n.t("alphaZoo.minWarmupBars")} value={metaString(meta, "min_warmup_bars")} />
              <MetaRow label={i18n.t("alphaZoo.requiresSector")} value={metaString(meta, "requires_sector")} />
              <MetaRow label={i18n.t("alphaZoo.modulePath")} value={a.module_path || "—"} />
              <MetaRow label={i18n.t("alphaZoo.notes")} value={metaString(meta, "notes")} last />
            </tbody>
          </table>
        </div>
      </section>

      {/* Source code */}
      <section className="space-y-2">
        <h2 className="text-sm font-semibold text-muted-foreground">{i18n.t("alphaZoo.sourceCode")}</h2>
        <details className="group rounded-xl border border-border/60 bg-card shadow-sm">
          <summary className="cursor-pointer px-4 py-3 text-sm font-semibold hover:bg-muted/40 select-none">
            {i18n.t("alphaZoo.viewSource", { lines: (detail.source_code || "").split("\n").length })}
          </summary>
          <pre className="border-t border-border/60 bg-muted/40 p-4 overflow-x-auto text-xs leading-relaxed">
            <code>{detail.source_code || i18n.t("alphaZoo.noSource")}</code>
          </pre>
        </details>
      </section>
    </div>
  );
}

function MetaRow({ label, value, last }: { label: string; value: string; last?: boolean }) {
  return (
    <tr className={cn(!last && "border-b", "hover:bg-muted/40")}>
      <td className="px-4 py-2 text-xs text-muted-foreground w-1/3">{label}</td>
      <td className="px-4 py-2 text-xs font-mono break-all">{value}</td>
    </tr>
  );
}

/* ---------- Bench view ---------- */



interface BenchProgress {
  n_done: number;
  n_total: number;
  current_alpha_id?: string;
  stage?: "loading_data" | "preparing_returns" | "computing";
}

function BenchView() {
  const [locates, setLocates] = useState("");
  // Read prefill from query string (set by Detail "Run bench" button).
  const { search: locSearch } = useLocation();
  const initial = useMemo(() => {
    const q = new URLSearchParams(locSearch);
    return {
      zoo: q.get("zoo") || "alpha101",
      universe: q.get("universe") || "csi300",
      period: q.get("period") || "2020-2025",
      top: Math.min(5, Math.max(1, Number(q.get("top") || "5"))),
      alphaId: q.get("alpha_id") || "",
      simulateCosts: false, capital: "", borrow: "",
    };
  }, [locSearch]);

  const [draft, setDraft] = useAnalysisState(`alpha-bench:${initial.zoo}:${initial.alphaId}`, { ...initial });
  const { zoo, universe, period, top, alphaId } = draft;
  const setZoo = (zoo: string) => setDraft((d) => ({ ...d, zoo }));
  const setUniverse = (universe: string) => setDraft((d) => ({ ...d, universe }));
  const setPeriod = (period: string) => setDraft((d) => ({ ...d, period }));
  const setTop = (top: number) => setDraft((d) => ({ ...d, top }));
  const job = useAlphaJob<AlphaBenchResult>("bench", `${initial.zoo}:${initial.alphaId}`);
  const { status, jobId, progress, result, formError, busy } = job;
  const readiness = useReadiness();
  const startBench = async (event: FormEvent) => {
    event.preventDefault();
    const blocked = universeSubmitError(readiness, universe);
    if (blocked) { job.setFormError(blocked); return; }
    let dates;
    if (draft.simulateCosts && locates.trim()) {
      try {
        dates = JSON.parse(locates);
        if (!Array.isArray(dates) || !dates.length) throw Error();
      } catch {
        job.setFormError(i18n.t("casebook.inputGap")); return;
      }
    }
    const costs = draft.simulateCosts
      ? { capital: Number(draft.capital), borrow_rate: Number(draft.borrow) / 100, ...(dates && {locates: dates}) }
      : undefined;
    await job.submit({ zoo, universe, period, ...(costs && { costs }), top: Number.isFinite(top) && top > 0 ? Math.min(5, top) : 5, ...(alphaId ? { alpha_id: alphaId } : {}) });
  };

  return (
    <div className={deskPage}>
      <Link
        to="/alpha-zoo"
        className="text-sm text-muted-foreground hover:text-foreground inline-flex items-center gap-1"
      >
        <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.backToAlphaZoo")}
      </Link>

      <div className="space-y-1">
        <div className="flex items-center gap-2 text-xs text-muted-foreground uppercase tracking-wide">
          <Play className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.benchRunner")}
        </div>
        <h1 className="text-2xl font-semibold tracking-tight">
          {alphaId ? i18n.t("analysis.evaluateFactor") : i18n.t("alphaZoo.scoreZoo")}
        </h1>
        <p className="text-sm text-muted-foreground max-w-2xl">
          {alphaId ? i18n.t("analysis.selectedFactor", { id: alphaId }) : i18n.t("alphaZoo.scoreDesc")}
        </p>
      </div>

      {/* Form */}
      <form
        onSubmit={startBench}
        className="grid grid-cols-1 items-end gap-3 rounded-xl border border-border/60 bg-card p-4 shadow-sm sm:grid-cols-2 lg:grid-cols-5"
      >
        <div>
          <label htmlFor="bench-zoo" className="text-xs text-muted-foreground block mb-1">{i18n.t("alphaZoo.zoo")}</label>
          <select
            id="bench-zoo"
            value={zoo}
            onChange={(e) => setZoo(e.target.value)}
            disabled={busy || Boolean(alphaId)}
            className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30 disabled:opacity-50"
          >
            {ZOO_CARDS.map((zoo) => (
              <option key={zoo} value={zoo}>
                {i18n.t(`alphaZoo.zooCardTitle.${zoo}`)}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="bench-universe" className="text-xs text-muted-foreground block mb-1">{i18n.t("alphaZoo.universe")}</label>
          <select
            id="bench-universe"
            value={universe}
            onChange={(e) => setUniverse(e.target.value)}
            disabled={busy}
            className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30 disabled:opacity-50"
          >
            <UniverseOptions readiness={readiness} selected={universe} />
          </select>
        </div>
        <div>
          <label htmlFor="bench-period" className="text-xs text-muted-foreground block mb-1">{i18n.t("alphaZoo.period")}</label>
          <input
            id="bench-period"
            value={period}
            onChange={(e) => setPeriod(e.target.value)}
            disabled={busy}
            placeholder="2020-2025"
            className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30 disabled:opacity-50"
          />
        </div>
        <div>
          <label htmlFor="bench-top" className="text-xs text-muted-foreground block mb-1">{i18n.t("analysis.resultLimit")}</label>
          <input
            id="bench-top"
            type="number"
            min={1}
            max={5}
            value={Number.isFinite(top) ? top : ""}
            onChange={(e) =>
              // Empty input → fall back to default; submit also clamps
              // to a safe value so NaN never reaches the API.
              setTop(e.target.value === "" ? 20 : Number(e.target.value))
            }
            disabled={busy}
            className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30 disabled:opacity-50"
          />
        </div>
        <div className="flex flex-col gap-1">
          <button
            type="submit"
            disabled={busy}
            className="inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg bg-primary text-primary-foreground text-sm font-medium hover:opacity-90 transition disabled:opacity-50"
          >
            {busy ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" /> {i18n.t("alphaZoo.running")}
              </>
            ) : (
              <>
                <Play className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.runBenchmark")}
              </>
            )}
          </button>
        </div>
        <fieldset disabled={busy} className="col-span-full flex flex-wrap items-center gap-4 border-t border-border/60 pt-3 text-sm">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={draft.simulateCosts ?? false}
              onChange={(e) => setDraft({ ...draft, simulateCosts: e.target.checked })} />
            {i18n.t("alphaZoo.simulateCosts")}
          </label>
          {draft.simulateCosts && (
            <>
              <label className="flex flex-wrap items-center gap-2">{i18n.t("alphaZoo.costCapital")}
                <input type="number" required min="0.01" step="any" value={draft.capital ?? ""}
                  className="w-36 rounded-lg border border-border bg-background px-2 py-1"
                  onChange={(e) => setDraft({ ...draft, capital: e.target.value })} />
              </label>
              <label className="flex flex-wrap items-center gap-2">{i18n.t("alphaZoo.costBorrow")}
                <input type="number" required min="0" step="any" value={draft.borrow ?? ""}
                  className="w-24 rounded-lg border border-border bg-background px-2 py-1"
                  onChange={(e) => setDraft({ ...draft, borrow: e.target.value })} />
              </label>
              <label className="flex flex-wrap items-center gap-2">{i18n.t("portfolioReview.borrow")}
                <input type="file" accept=".json" onChange={async e=>{const file=e.target.files?.[0];setLocates(file?await file.text():"")}} />
              </label>
            </>
          )}
        </fieldset>
        {formError && (
          <p
            className="sm:col-span-2 lg:col-span-5 text-xs text-red-600 dark:text-red-400"
            role="alert"
          >
            {formError}
          </p>
        )}
      </form>

      {zoo === "fundamental" && <p className="text-sm text-muted-foreground">{i18n.t("analysis.fundamentalsRequirement")}</p>}
      <ReadinessPanel readiness={readiness} universe={universe} count={alphaId ? 1 : readiness.data?.zoo_counts[zoo]} />
      {status === "disconnected" && <button type="button" onClick={job.reconnect} className="text-primary underline">{i18n.t("analysis.resumeJob")}</button>}
      {/* Progress */}
      {(status === "submitting" || status === "streaming" || status === "disconnected") && (
        <ProgressPanel jobId={jobId} progress={progress} />
      )}

      {/* Result */}
      {result && job.request && <p className="text-sm text-muted-foreground">{i18n.t("alphaZoo.universe")}: {i18n.t("alphaZoo.universeOption." + job.request.universe, { defaultValue: job.request.universe })} · {i18n.t("alphaZoo.period")}: {job.request.period}</p>}
      {result && <ResultPanel result={result} />}
    </div>
  );
}

function ProgressPanel({
  jobId,
  progress,
}: {
  jobId: string | null;
  progress: BenchProgress | null;
}) {
  const pct = progress && progress.n_total > 0
    ? Math.min(100, Math.round((progress.n_done / progress.n_total) * 100))
    : 0;
  return (
    <div className="space-y-3 rounded-xl border border-border/60 bg-card p-4 shadow-sm">
      <div className="flex items-center justify-between text-xs text-muted-foreground">
        <span className="flex items-center gap-1.5">
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
          {jobId
            ? i18n.t("alphaZoo.job" as any, { id: jobId.slice(0, 12) })
            : i18n.t("alphaZoo.submitting")}
        </span>
        {progress && (
          <span className="font-mono tabular-nums">
            {progress.n_done} / {progress.n_total}
          </span>
        )}
      </div>
      <div className="h-2 rounded-full bg-muted overflow-hidden">
        <div
          className="h-full bg-primary transition-all duration-300"
          style={{ width: `${pct}%` }}
        />
      </div>
      <p className="text-sm text-muted-foreground">{i18n.t(`analysis.stage_${progress?.stage ?? (progress?.n_done ? "computing" : "loading_data")}`)}</p>
      <p className="text-xs text-muted-foreground">{i18n.t("analysis.backgroundJob")}</p>
      {progress?.current_alpha_id && (
        <p className="text-xs text-muted-foreground font-mono truncate">
          {i18n.t("alphaZoo.computing", { id: progress.current_alpha_id })}
        </p>
      )}
    </div>
  );
}

function ResultPanel({ result }: { result: AlphaBenchResult }) {
  const replay = result.meta?.cost_replay;
  const chartRef = useRef<HTMLDivElement>(null);

  useChartLifecycle(chartRef, () => {
    const theme = getChartTheme();
    const themes = Object.keys(result.by_theme || {}).sort();
    const aliveSeries = themes.map((k) => result.by_theme[k].alive);
    const reversedSeries = themes.map((k) => result.by_theme[k].reversed);
    const deadSeries = themes.map((k) => result.by_theme[k].dead);

    return {
      backgroundColor: "transparent",
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
      legend: {
        data: [i18n.t("alphaZoo.alive"), i18n.t("alphaZoo.reversed"), i18n.t("alphaZoo.dead")],
        textStyle: { color: theme.textColor, fontSize: 11 },
        right: 8,
        top: 4,
      },
      grid: { left: 8, right: 8, top: 32, bottom: 8, containLabel: true },
      xAxis: {
        type: "category",
        data: themes.map((t) => i18n.t("alphaZoo.themes." + t, { defaultValue: t })),
        axisLine: { lineStyle: { color: theme.axisColor } },
        axisLabel: { color: theme.textColor, fontSize: 10, rotate: themes.length > 6 ? 30 : 0 },
      },
      yAxis: {
        type: "value",
        splitLine: { lineStyle: { color: theme.gridColor } },
        axisLabel: { color: theme.textColor, fontSize: 10 },
      },
      series: [
        { name: i18n.t("alphaZoo.alive"), type: "bar", stack: "n", data: aliveSeries, itemStyle: { color: theme.upColor } },
        { name: i18n.t("alphaZoo.reversed"), type: "bar", stack: "n", data: reversedSeries, itemStyle: { color: theme.warningColor } },
        { name: i18n.t("alphaZoo.dead"), type: "bar", stack: "n", data: deadSeries, itemStyle: { color: theme.downColor } },
      ],
    };
  }, [result]);

  const totals = [
    { label: i18n.t("alphaZoo.alive"), value: result.alive, icon: CheckCircle2, tone: "text-green-600 dark:text-green-400" },
    { label: i18n.t("alphaZoo.reversed"), value: result.reversed, icon: AlertTriangle, tone: "text-warning" },
    { label: i18n.t("alphaZoo.dead"), value: result.dead, icon: XCircle, tone: "text-red-600 dark:text-red-400" },
    { label: i18n.t("alphaZoo.skipped"), value: result.skipped ?? 0, icon: Loader2, tone: "text-muted-foreground" },
  ];

  return (
    <div className="space-y-4">
      <FactorDataNotice meta={result.meta} />
      {result.n_alphas_tested === 0 && <p role="alert" className="text-warning">{i18n.t("analysis.noEvaluableFactors")}</p>}
      {/* Stat cards */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {totals.map(({ label, value, icon: Icon, tone }) => (
          <div key={label} className="flex items-center gap-3 rounded-xl border border-border/60 bg-card p-4 shadow-sm">
            <Icon className={cn("h-5 w-5 shrink-0", tone)} aria-hidden="true" />
            <div>
              <p className="text-xs text-muted-foreground">{label}</p>
              <p className="font-mono text-xl font-semibold tabular-nums">{value}</p>
            </div>
          </div>
        ))}
      </div>

      {replay && (
        <section className="rounded-xl border border-border/60 bg-card p-4 text-sm">
          <h3 className="font-medium">{i18n.t("alphaZoo.costReplay")} · {replay.alpha_id}</h3>
          <dl className="mt-3 grid gap-3 sm:grid-cols-3">
            {[
              [i18n.t("alphaZoo.costGross"), (100 * replay.gross_return).toFixed(2) + "%"],
              [i18n.t("alphaZoo.costNet"), (100 * replay.net_return).toFixed(2) + "%"],
              [i18n.t("alphaZoo.costCapped"), replay.capped_orders],
            ].map(([label, value]) => (
              <div key={label}><dt className="text-muted-foreground">{label}</dt>
                <dd className="font-mono tabular-nums">{value}</dd></div>
            ))}
          </dl>
          {replay.locates && <Ledger rows={replay.locates} columns="day symbol requested available recalled quantity rate fee reason"/>}
        </section>
      )}
      {/* Top tables */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <TopTable title={i18n.t("alphaZoo.topByIr")} rows={result.top5_by_ir || []} />
        <TopTable title={i18n.t("alphaZoo.mostReversed")} rows={(result.dead_examples || []).slice(0, 3)} />
      </div>

      {/* By-theme breakdown */}
      {result.by_theme && Object.keys(result.by_theme).length > 0 && (
        <div className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
          <h3 className="text-sm font-semibold text-muted-foreground mb-2">
            {i18n.t("alphaZoo.byTheme")}
          </h3>
          <div ref={chartRef} style={{ height: 240 }} />
        </div>
      )}
    </div>
  );
}

function TopTable({ title, rows }: { title: string; rows: AlphaBenchTopRow[] }) {
  return (
    <div className="overflow-hidden rounded-xl border border-border/60 bg-card shadow-sm">
      <div className="px-4 py-2.5 border-b border-border/60 bg-muted/40">
        <h3 className="text-sm font-semibold text-muted-foreground">{title}</h3>
      </div>
      {rows.length === 0 ? (
        <div className="px-4 py-6 text-xs text-muted-foreground text-center">
          {i18n.t("alphaZoo.noRows")}
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b bg-muted/40 text-[11px] uppercase tracking-wide text-muted-foreground [&_th]:font-medium">
                <th className="text-left px-4 py-2 font-medium">{i18n.t("alphaZoo.id")}</th>
                <th className="text-right px-4 py-2 font-medium">{i18n.t("alphaZoo.meanIc")}</th>
                <th className="text-right px-4 py-2 font-medium">{i18n.t("alphaZoo.ir")}</th>
                <th className="text-left px-4 py-2 font-medium">{i18n.t("alphaZoo.theme")}</th>
                <th className="text-left px-4 py-2 font-medium">{i18n.t("alphaZoo.category")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id} className="border-b last:border-0 hover:bg-muted/40">
                  <td className="px-4 py-2">
                    <Link
                      to={`/alpha-zoo/${encodeURIComponent(r.id)}`}
                      className="text-primary hover:underline font-mono text-xs"
                    >
                      {r.id}
                    </Link>
                  </td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums text-xs">{fmtNum(r.ic_mean)}</td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums text-xs">{fmtNum(r.ir)}</td>
                  <td className="px-4 py-2 text-xs text-muted-foreground">
                    {(r.theme || []).map((t) => i18n.t("alphaZoo.themes." + t, { defaultValue: t })).join(", ") || "—"}
                  </td>
                  <td className="px-4 py-2 text-xs">
                    <CategoryBadge category={r.category} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/**
 * Render the alpha bench category as a colored badge so users can see whether
 * a row is alive / reversed / dead at a glance. The "Most reversed" panel
 * mixes reversed + dead rows; the badge keeps them distinguishable.
 */
function CategoryBadge({ category }: { category: AlphaBenchTopRow["category"] }) {
  const tone =
    category === "alive"
      ? "bg-green-500/10 text-green-700 dark:text-green-300"
      : category === "reversed"
        ? "bg-warning/10 text-warning"
        : "bg-red-500/10 text-red-700 dark:text-red-300";
  const label =
    category === "alive"
      ? i18n.t("alphaZoo.alive")
      : category === "reversed"
        ? i18n.t("alphaZoo.reversed")
        : i18n.t("alphaZoo.dead");
  return (
    <span className={cn("inline-block px-2 py-0.5 rounded-full text-[10px] font-medium", tone)}>
      {label}
    </span>
  );
}

/* ---------- Compare view ---------- */

const SORT_OPTIONS = [
  { value: "ir" },
  { value: "ic_mean" },
  { value: "ic_positive_ratio" },
  { value: "ic_count" },
];

/** Split a free-text id list on commas / whitespace; dedupe, preserve order. */
function parseAlphaIds(text: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of text.split(/[\s,]+/)) {
    const id = raw.trim();
    if (id && !seen.has(id)) {
      seen.add(id);
      out.push(id);
    }
  }
  return out;
}

/**
 * Head-to-head comparison of a hand-picked set of alphas.
 *
 * Uses the same recoverable job lifecycle as {@link BenchView}. Ids are prefilled from `?ids=a,b,c` — set by
 * the BrowseView multi-select — and remain editable as free text.
 */
function CompareView() {
  const { search: locSearch } = useLocation();
  const initialIds = useMemo(() => {
    const q = new URLSearchParams(locSearch);
    return parseAlphaIds(q.get("ids") || "").join(", ");
  }, [locSearch]);

  const [draft, setDraft] = useAnalysisState(`alpha-compare:${initialIds}`, { idsText: initialIds, universe: "csi300", period: "2020-2025", sort: "ir" });
  const { idsText, universe, period, sort } = draft;
  const setIdsText = (idsText: string) => setDraft((d) => ({ ...d, idsText }));
  const setUniverse = (universe: string) => setDraft((d) => ({ ...d, universe }));
  const setPeriod = (period: string) => setDraft((d) => ({ ...d, period }));
  const setSort = (sort: string) => setDraft((d) => ({ ...d, sort }));
  const job = useAlphaJob<AlphaCompareResult>("compare", initialIds || "default");
  const { status, jobId, progress, result, formError, busy } = job;
  const readiness = useReadiness();
  const ids = useMemo(() => parseAlphaIds(idsText), [idsText]);
  const startCompare = async (event: FormEvent) => {
    event.preventDefault();
    if (ids.length < 2) { job.setFormError(i18n.t("alphaZoo.enterAtLeast2")); return; }
    const blocked = universeSubmitError(readiness, universe);
    if (blocked) { job.setFormError(blocked); return; }
    await job.submit({ alpha_ids: ids, universe, period, sort });
  };

  return (
    <div className={deskPage}>
      <Link
        to="/alpha-zoo"
        className="text-sm text-muted-foreground hover:text-foreground inline-flex items-center gap-1"
      >
        <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.backToAlphaZoo")}
      </Link>

      <div className="space-y-1">
        <div className="flex items-center gap-2 text-xs text-muted-foreground uppercase tracking-wide">
          <ArrowLeftRight className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.headToHeadCompare")}
        </div>
        <h1 className="text-2xl font-semibold tracking-tight">
          {i18n.t("alphaZoo.compareAlphas")}
        </h1>
        <p className="text-sm text-muted-foreground max-w-2xl">
          {i18n.t("alphaZoo.compareDesc")}
        </p>
      </div>

      {universe === "sp500" && <WorkspaceBook entries={[]} factors={ids} />}
      <form onSubmit={startCompare} className="space-y-3 rounded-xl border border-border/60 bg-card p-4 shadow-sm">
        <div>
          <label htmlFor="compare-ids" className="text-xs text-muted-foreground block mb-1">
            {i18n.t("alphaZoo.alphaIds")}{ids.length > 0 ? ` (${ids.length} ${i18n.t("alphaZoo.selected")})` : ""}
          </label>
          <textarea
            id="compare-ids"
            value={idsText}
            onChange={(e) => setIdsText(e.target.value)}
            disabled={busy}
            rows={2}
            placeholder="alpha101_1, alpha101_2, gtja191_5"
            className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm font-mono focus:outline-none focus:ring-2 focus:ring-primary/30 disabled:opacity-50"
          />
          <p className="text-[11px] text-muted-foreground mt-1">
            {i18n.t("alphaZoo.alphaIdsHint")}
          </p>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <div>
            <label htmlFor="compare-universe" className="text-xs text-muted-foreground block mb-1">{i18n.t("alphaZoo.universe")}</label>
            <select
              id="compare-universe"
              value={universe}
              onChange={(e) => setUniverse(e.target.value)}
              disabled={busy}
              className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30 disabled:opacity-50"
            >
              <UniverseOptions readiness={readiness} selected={universe} />
            </select>
          </div>
          <div>
            <label htmlFor="compare-period" className="text-xs text-muted-foreground block mb-1">{i18n.t("alphaZoo.period")}</label>
            <input
              id="compare-period"
              value={period}
              onChange={(e) => setPeriod(e.target.value)}
              disabled={busy}
              placeholder="2020-2025"
              className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30 disabled:opacity-50"
            />
          </div>
          <div>
            <label htmlFor="compare-sort" className="text-xs text-muted-foreground block mb-1">{i18n.t("alphaZoo.rankBy")}</label>
            <select
              id="compare-sort"
              value={sort}
              onChange={(e) => setSort(e.target.value)}
              disabled={busy}
              className="w-full px-3 py-2 rounded-lg border border-border/60 bg-background text-sm focus:outline-none focus:ring-2 focus:ring-primary/30 disabled:opacity-50"
            >
              {SORT_OPTIONS.map((s) => (
                <option key={s.value} value={s.value}>
                  {i18n.t("alphaZoo.sortOption." + (s.value === "ic_mean" ? "icMean" : s.value === "ic_positive_ratio" ? "icPositiveRatio" : s.value === "ic_count" ? "icCount" : s.value) as any)}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="flex items-center gap-3">
          <button
            type="submit"
            disabled={busy || ids.length < 2}
            className="inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg bg-primary text-primary-foreground text-sm font-medium hover:opacity-90 transition disabled:opacity-50"
          >
            {busy ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" /> {i18n.t("alphaZoo.running")}
              </>
            ) : (
              <>
                <ArrowLeftRight className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.compare")}
              </>
            )}
          </button>
          {ids.length < 2 && (
            <span className="text-xs text-muted-foreground">{i18n.t("alphaZoo.pickAtLeast2")}</span>
          )}
        </div>

        {formError && (
          <p className="text-xs text-red-600 dark:text-red-400" role="alert">
            {formError}
          </p>
        )}
      </form>

      <ReadinessPanel readiness={readiness} universe={universe} count={ids.length} />
      {status === "disconnected" && <button type="button" onClick={job.reconnect} className="text-primary underline">{i18n.t("analysis.resumeJob")}</button>}
      {(status === "submitting" || status === "streaming" || status === "disconnected") && (
        <ProgressPanel jobId={jobId} progress={progress} />
      )}

      {result && <CompareResultPanel result={result} />}
    </div>
  );
}

function CompareResultPanel({ result }: { result: AlphaCompareResult }) {
  const deltaKey = `delta_${result.sort}_vs_best`;
  return (
    <div className="space-y-4">
      <FactorDataNotice meta={result.meta} />
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        <span className="inline-flex items-center gap-1.5 font-medium text-success">
          <CheckCircle2 className="h-4 w-4" aria-hidden="true" /> {i18n.t("alphaZoo.winner")}:{" "}
          <span className="font-mono">{result.winner}</span>
        </span>
        <span className="text-muted-foreground">
          {i18n.t("alphaZoo.comparedRankedBy", {
            count: result.n_compared,
            sort: result.sort,
            universe: result.universe,
            period: result.period,
          })}
        </span>
        {result.n_skipped > 0 && (
          <span className="inline-flex items-center gap-1 text-warning">
            <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" /> {i18n.t("alphaZoo.skippedCount", { count: result.n_skipped })}
          </span>
        )}
      </div>

      <div className="overflow-hidden rounded-xl border border-border/60 bg-card shadow-sm">
        <div className="overflow-x-auto">
          <table className="w-full text-sm" aria-label={i18n.t("alphaZoo.alphaComparisonRanking")}>
            <thead>
              <tr className="border-b bg-muted/40 text-[11px] uppercase tracking-wide text-muted-foreground [&_th]:font-medium">
                <th className="text-right px-3 py-2">#</th>
                <th className="text-left px-3 py-2">{i18n.t("alphaZoo.alpha")}</th>
                <th className="text-right px-3 py-2 hidden sm:table-cell">{i18n.t("alphaZoo.zoo")}</th>
                <th className="text-right px-3 py-2">{i18n.t("alphaZoo.icMean")}</th>
                <th className="text-right px-3 py-2 hidden md:table-cell">{i18n.t("alphaZoo.icStd")}</th>
                <th className="text-right px-3 py-2">{i18n.t("alphaZoo.ir")}</th>
                <th className="text-right px-3 py-2 hidden md:table-cell" title={i18n.t("alphaZoo.icPositiveTitle")}>{i18n.t("alphaZoo.icPositive")}</th>
                <th className="text-right px-3 py-2 hidden lg:table-cell" title={i18n.t("alphaZoo.icSampleCount")}>{i18n.t("alphaZoo.sampleCount")}</th>
                <th className="text-right px-3 py-2" title={i18n.t("alphaZoo.gapTitle", { sort: result.sort })}>Δ {result.sort}</th>
              </tr>
            </thead>
            <tbody>
              {result.ranking.map((r) => (
                <tr
                  key={`${r.zoo}:${r.id}`}
                  className={cn(
                    "border-b last:border-0 hover:bg-muted/40",
                    r.rank === 1 && "bg-success/5",
                  )}
                >
                  <td className="px-3 py-2 text-right font-mono tabular-nums">{r.rank}</td>
                  <td className="px-3 py-2 font-mono text-xs">
                    <Link
                      to={`/alpha-zoo/${encodeURIComponent(r.id)}`}
                      className="text-primary hover:underline"
                    >
                      {r.id}
                    </Link>
                  </td>
                  <td className="px-3 py-2 text-xs text-muted-foreground hidden sm:table-cell">{r.zoo}</td>
                  <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtNum(r.ic_mean, 4)}</td>
                  <td className="px-3 py-2 text-right font-mono tabular-nums hidden md:table-cell">{fmtNum(r.ic_std, 4)}</td>
                  <td className="px-3 py-2 text-right font-mono tabular-nums">{fmtNum(r.ir, 3)}</td>
                  <td className="px-3 py-2 text-right font-mono tabular-nums hidden md:table-cell">{fmtNum(r.ic_positive_ratio, 3)}</td>
                  <td className="px-3 py-2 text-right font-mono tabular-nums hidden lg:table-cell">{r.ic_count}</td>
                  <td className="px-3 py-2 text-right font-mono tabular-nums text-muted-foreground">
                    {r.rank === 1 ? "—" : fmtNum(Number(r[deltaKey]), 4)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {result.skipped.length > 0 && (
        <p className="text-xs text-muted-foreground">
          <span className="font-medium">{i18n.t("alphaZoo.skippedPre")}</span>{" "}
          {result.skipped.map((s) => `${s.id} (${s.reason})`).join("; ")}
        </p>
      )}
    </div>
  );
}

function useReadiness() {
  const [data, setData] = useState<AlphaReadiness | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    api.getAlphaReadiness().then((data) => { if (active) { setData(data); setError(""); } }).catch((error) => { if (active) setError(error instanceof Error ? error.message : i18n.t("analysis.failed")); });
    return () => { active = false; };
  }, [retry]);
  return { data, error, retry: () => setRetry((n) => n + 1) };
}

type Readiness = ReturnType<typeof useReadiness>;

// Bench and compare offer exactly the universes GET /alpha/readiness lists, in
// its order; the backend registry is the only list. A selection the response
// does not list (an old deep link or saved draft) stays visible but disabled.
// Before the response arrives only the current selection is shown.
function benchUniverseOptions(readiness: Readiness, selected: string): string[] {
  if (!readiness.data) return [selected];
  const offered = Object.keys(readiness.data.universes);
  return offered.includes(selected) ? offered : [selected, ...offered];
}

// Why `universe` cannot be submitted, or null when it can. The option list and
// both submit handlers share this one predicate, so a disabled option can never
// be submitted. When readiness failed to load, the server's own validation decides.
function universeSubmitError(readiness: Readiness, universe: string): string | null {
  if (!readiness.data) return readiness.error ? null : i18n.t("analysis.checkingData");
  const info = readiness.data.universes[universe];
  if (!info) return i18n.t("alphaZoo.universeNotOffered", { universe });
  return info.reason === "single_asset" ? singleAssetMessage(universe) : null;
}

// The benchmark whose panel represents the first of an alpha's markets that has
// one, or "" when none does or readiness has not arrived.
function benchUniverseForMarkets(readiness: Readiness, markets: string[]): string {
  const rows = Object.entries(readiness.data?.universes ?? {});
  for (const market of markets) {
    const match = rows.find(([, row]) => row.metadata_tag === market);
    if (match) return match[0];
  }
  return "";
}

function universeLabel(universe: string): string {
  return i18n.t("alphaZoo.universeOption." + universe, { defaultValue: universe });
}

function singleAssetMessage(universe: string): string {
  return i18n.t("analysis.ready_single_asset", { universe: universeLabel(universe) });
}

function UniverseOptions({ readiness, selected }: { readiness: Readiness; selected: string }) {
  return <>
    {benchUniverseOptions(readiness, selected).map((value) => (
      <option key={value} value={value} disabled={readiness.data !== null && universeSubmitError(readiness, value) !== null}>
        {universeLabel(value)}
      </option>
    ))}
  </>;
}

function ReadinessPanel({ readiness, universe, count }: { readiness: Readiness; universe: string; count?: number }) {
  const info = readiness.data?.universes[universe];
  const message = info
    ? info.reason === "single_asset" ? singleAssetMessage(universe) : i18n.t(`analysis.ready_${info.reason}`)
    : readiness.data ? i18n.t("alphaZoo.universeNotOffered", { universe }) : readiness.error || i18n.t("analysis.checkingData");
  return <div className="space-y-2 rounded-xl border bg-card p-4 text-sm" role="status">
    <p>{i18n.t("analysis.evaluationScope", { count: count ?? "–" })}</p>
    <p className={info?.ready ? "text-muted-foreground" : "text-warning"}>{message}</p>
    {readiness.error && <button onClick={readiness.retry} className="text-primary underline">{i18n.t("connection.retry")}</button>}
    {info && !info.ready && info.reason !== "single_asset" && <Link to="/settings" className="inline-block text-primary underline">{i18n.t("layout.settings")}</Link>}
  </div>;
}

function FactorDataNotice({ meta }: { meta?: import("@/lib/api").AlphaDataMeta }) {
  if (!meta) return null;
  return <div className="space-y-1 rounded-lg border bg-card p-3 text-sm">
    {meta.fetched_instruments !== undefined && <p>{i18n.t("analysis.factorCoverage", { count: meta.fetched_instruments, total: meta.requested_instruments ?? "–" })}</p>}
    {meta.missing_instruments?.length ? <p className="text-warning">{i18n.t("analysis.missingAssets", { assets: meta.missing_instruments.join(", ") })}</p> : null}
    {meta.survivorship_bias && <p className="text-warning">{i18n.t("analysis.survivorshipBias")}</p>}
    {meta.degraded && <p className="text-warning">{i18n.t("analysis.degradedUniverse")}</p>}
  </div>;
}
