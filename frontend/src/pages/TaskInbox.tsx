import type { ParseKeys } from "i18next";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";
import { ArrowLeft, Inbox, RefreshCw } from "lucide-react";
import { WeightBreakdown, WeightChange } from "@/components/portfolio/WeightBreakdown";
import { LinkResearch } from "@/components/projects/LinkResearch";
import { DeskMarkdown } from "@/components/desk/DeskMarkdown";
import { NotificationHistory } from "@/components/settings/NotificationPanel";
import { request } from "@/lib/api";

type InvalidRule = { id: string; enabled: boolean; evidence_unavailable: true };
type Rule = {
  evidence_unavailable?: false;
  id: string;
  enabled: boolean;
  include_weight_effects?: boolean;
  symbol: string;
  kind: string;
  topic: string;
  operator: string;
  source: string;
  mode: string;
  threshold: number;
  days: number;
  objective?: string;
  daily_limit: number;
  cooldown: number;
  check?: {
    day: string | null;
    change_pct: number | null;
    next_check: number;
    status: string;
    ticket: string | null;
  } | null;
};
type Observation = {
  topic: string;
  source: string;
  value: number;
  key: string;
  observed: number;
  as_of?: string;
};
type Study = {
  first_close: number;
  last_close: number;
  return_pct: number;
  first_time: string;
  last_time: string;
  returned_rows: number;
};
type Step = { tool: string; status: string; seconds?: number };
type Variant = {
  report_sha256?: string;
  fast: number;
  slow: number;
  run_id: string;
  total_return?: number;
  max_drawdown?: number;
};
type Item = {
  receipt_sha256?: string;
  evidence_unavailable?: boolean;
  pending?: number;
  id: string;
  session?: string;
  run_id?: string;
  kind: string;
  state: string;
  symbol: string;
  updated: number;
  reason?: string;
  event?: Observation;
  weight_effects?: Record<"price" | "fx" | "inventory" | "denominator", number>;
  rule?: string;
  objective?: string;
  result?: Record<string, number | Study | string | string[] | Step[] | Variant[] | null>;
  start?: string;
  end?: string;
  tries?: number;
  recovering?: boolean;
};
type Feed = {
  items: Item[];
  rules: (Rule | InvalidRule)[];
  worker: boolean;
  managed?: boolean;
  stopping: boolean;
  counts: Record<string, number>;
  total: number;
};
const btn =
  "rounded-md border border-border px-3 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-50";
const field = "w-full rounded-md border bg-background p-2 text-sm";
const stateLabels: Record<string, ParseKeys> = {
  running: "automation.running",
  queued: "automation.queued",
  completed: "deskRun.status.completed",
  failed: "agent.activity.failed",
  cancelling: "inbox.stopping",
  cancelled: "runDetail.trust.status.cancelled",
  interrupted: "agent.activity.interrupted",
  review: "inbox.awaiting",
  ignored: "inbox.ignored",
  paused: "automation.paused",
  pending: "automation.queued",
  no_change: "automation.no_change",
  partial: "automation.partial",
  settled: "automation.done",
};
function percent(value: number, language: string) {
  return new Intl.NumberFormat(language, {
    style: "percent",
    signDisplay: "exceptZero",
    maximumFractionDigits: 2,
  }).format(value / 100);
}
const pageSize = 6;
function Result({ item }: { item: Item }) {
  const { t, i18n } = useTranslation();
  const metrics = item.result;
  if (!metrics) return null;
  const steps = Array.isArray(metrics.timeline) ? (metrics.timeline as Step[]) : [];
  const variants = Array.isArray(metrics.variants) ? (metrics.variants as Variant[]) : [];
  const fmt = (x: number) => x.toLocaleString(undefined, { maximumFractionDigits: 2 });
  const labels: Record<string, ParseKeys> = {
    total_return: "compare.totalReturn",
    max_drawdown: "runDetail.maxDrawdown",
    sharpe: "reports.sharpe",
    trade_count: "runDetail.trades",
    benchmark_return: "paper.benchmark",
  };
  return (
    <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums">
      {steps.length > 0 && (
        <details className="w-full">
          <summary className="cursor-pointer text-muted-foreground">
            {t("inbox.progress")} · {steps.length} · {t(stateLabels[steps[steps.length - 1].status])}
          </summary>
          <ol className="mt-1 space-y-1">
            {steps.map((step, i) => (
              <li key={i} className="break-all">
                {i + 1}. <bdi>{step.tool}</bdi> · {t(stateLabels[step.status])}{" "}
                {step.seconds != null && <bdi>{fmt(step.seconds)} s</bdi>}
              </li>
            ))}
          </ol>
        </details>
      )}
      {variants.map((v) => (
        <div key={v.run_id} className="flex w-full flex-wrap items-center gap-2">
          <Link
            to={
              "/runs/" +
              encodeURIComponent(v.run_id) +
              (v.report_sha256 ? "?report_sha256=" + encodeURIComponent(v.report_sha256) : "")
            }
            className="underline underline-offset-2"
          >
            <bdi>
              MA {v.fast}/{v.slow}
            </bdi>{" "}
            {v.total_return != null && (
              <>
                {t(labels.total_return)} {fmt(v.total_return * 100)}%
              </>
            )}{" "}
            {v.max_drawdown != null && (
              <>
                {t(labels.max_drawdown)} {fmt(v.max_drawdown * 100)}%
              </>
            )}
          </Link>
          {item.state === "completed" && (
            <LinkResearch evidence={{ run_id: v.run_id, report_sha256: v.report_sha256 }} />
          )}
        </div>
      ))}
      {Object.entries(metrics).map(([k, v]) =>
        v == null ||
        typeof v === "string" ||
        Array.isArray(v) ||
        (typeof v === "number" && !labels[k]) ? null : typeof v === "number" ? (
          <span key={k}>
            {t(labels[k])} <b>{["sharpe", "trade_count"].includes(k) ? fmt(v) : fmt(v * 100) + "%"}</b>
          </span>
        ) : (
          <div key={k}>
            <bdi>
              {k !== item.symbol && k + " · "}
              {v.first_time.slice(0, 10)} ({fmt(v.first_close)}) → {v.last_time.slice(0, 10)} (
              {fmt(v.last_close)}) · <b>{percent(v.return_pct, i18n.language)}</b>
            </bdi>
          </div>
        ),
      )}
      {typeof metrics.summary === "string" && (
        <details className="w-full min-w-0">
          <summary className="cursor-pointer text-muted-foreground">
            {t("inbox.findings")} {typeof metrics.model === "string" && metrics.model}{" "}
            {Array.isArray(metrics.evidence) && metrics.evidence.join(" · ")}
          </summary>
          <div className="mt-2 max-h-96 overflow-auto break-words text-sm leading-relaxed">
            {item.kind === "agent" ? (
              <DeskMarkdown>{metrics.summary}</DeskMarkdown>
            ) : (
              <pre className="whitespace-pre-wrap">{metrics.summary}</pre>
            )}
          </div>
          {item.kind === "agent" && item.state === "completed" && item.receipt_sha256 && (
            <div className="mt-2">
              <LinkResearch
                key={item.receipt_sha256}
                canShareWeights={!!item.weight_effects}
                evidence={{ investigation_id: item.id, receipt_sha256: item.receipt_sha256 }}
              />
            </div>
          )}
        </details>
      )}
    </div>
  );
}

export function TaskInbox() {
  const { t, i18n } = useTranslation();
  const [params, setParams] = useSearchParams();
  const ticket = params.get("task") ?? "";
  const focused = useRef<HTMLElement>(null);
  function leaveTicket() {
    if (!ticket) return;
    const next = new URLSearchParams(params);
    next.delete("task");
    next.set("view", "tasks");
    setParams(next, { replace: true });
  }
  const [view, filter] = useState("all");
  const [offset, page] = useState(0);
  const [loaded, setLoaded] = useState<{ ticket: string; data: Feed }>();
  const feed = loaded?.ticket === ticket ? loaded.data : undefined;
  const hasTicket = !!ticket && feed?.items[0]?.id === ticket;
  useLayoutEffect(() => {
    if (hasTicket) {
      focused.current?.focus({ preventScroll: true });
      focused.current?.scrollIntoView?.({ block: "center" });
    }
  }, [ticket, hasTicket]);
  const [rev, refresh] = useState(0);
  const [form, show] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, fail] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, Record<string, string>>>({});
  const draft = drafts[form] ?? {};
  const { symbol = "", kind = "research" } = draft;
  const update = (field: string, value: string) =>
    setDrafts((d) => ({ ...d, [form]: { ...d[form], [field]: value } }));
  function bind(name: string, fallback = "") {
    return {
      name,
      value: draft[name] ?? fallback,
      onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
        update(name, e.target.value),
    };
  }
  const [source, setSource] = useState("local");
  const [external, setExternal] = useState(false);
  const [topic, setTopic] = useState("close_return_pct");
  const unitSignal = (key: string) => key === "portfolio_opposing" || key === "portfolio_units";
  const binarySignal = source === "local" && unitSignal(topic);
  const [spacing, setSpacing] = useState("3600");
  const [operator, setOperator] = useState("abs_gte");
  const [threshold, setThreshold] = useState("10");
  const [execution, setExecution] = useState("review");
  const daily = source === "local" && topic === "close_return_pct";
  const signedThreshold = daily && operator === "lte" ? -Number(threshold) : Number(threshold);
  const portfolio =
    form === "rules" &&
    kind === "agent" &&
    source === "local" &&
    (binarySignal || topic === "portfolio_weight_pp");
  const ticker = symbol.trim().toUpperCase();
  const normalized = /^[A-Z][A-Z0-9-]{0,12}$/.test(ticker) ? ticker + ".US" : ticker;
  const us = /^[A-Z][A-Z0-9-]{0,12}\.US$/.test(normalized);
  const validTicker = us || (portfolio && /^(\d{1,5}\.HK|\d{6}\.(SH|SZ))$/.test(normalized));
  function duration(seconds: number) {
    const unit =
      seconds && seconds % 3600 === 0 ? "hour" : seconds && seconds % 60 === 0 ? "minute" : "second";
    const amount = seconds / (unit === "hour" ? 3600 : unit === "minute" ? 60 : 1);
    return new Intl.NumberFormat(i18n.language, { style: "unit", unit, unitDisplay: "long" }).format(amount);
  }
  const [workerChange, changing] = useState("");
  const [actionError, setActionError] = useState<"inbox.error" | "inbox.weight_revoked" | null>(null);
  const [highlight, mark] = useState("");
  useEffect(() => {
    let live = true,
      timer: number;
    async function load() {
      let wait = 20000;
      try {
        const data = await request<Feed>(
          ticket
            ? `/api/inbox?ticket=${encodeURIComponent(ticket)}&limit=1`
            : `/api/inbox?view=${view}&offset=${offset}&limit=${pageSize}`,
        );
        if (!live) return;
        if (!ticket && offset && offset >= data.total) {
          page(0);
          return;
        }
        // An older server may ignore the filter. Never present a different task.
        if (ticket && data.items.some((item) => item.id !== ticket)) {
          setLoaded(undefined);
          fail(true);
          return;
        }
        setLoaded({ ticket, data });
        fail(false);
        if (workerChange && data.worker === (workerChange === "start")) changing("");
        if (
          workerChange ||
          (data.worker &&
            data.rules.some(
              (r) =>
                r.enabled &&
                !r.evidence_unavailable &&
                r.source === "local" &&
                r.topic === "close_return_pct" &&
                (!r.check || r.check.next_check <= Date.now() / 1000),
            )) ||
          (data.counts.active && (data.worker || data.items.some((item) => item.state === "running")))
        )
          wait = 1800;
      } catch {
        if (live) {
          if (ticket) setLoaded(undefined);
          fail(true);
        }
      } finally {
        if (live && !document.hidden) timer = window.setTimeout(load, wait);
      }
    }
    void load();
    function focus() {
      window.clearTimeout(timer);
      if (!document.hidden) refresh((n) => n + 1);
    }
    document.addEventListener("visibilitychange", focus);
    return () => {
      live = false;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", focus);
    };
  }, [view, offset, rev, workerChange, ticket]);
  useEffect(() => {
    if (!workerChange || (workerChange === "stop" && feed?.stopping)) return;
    const id = window.setTimeout(() => {
      changing("");
      setActionError("inbox.error");
    }, 20000);
    return () => window.clearTimeout(id);
  }, [workerChange, feed?.stopping]);
  async function post(path: string, data?: object) {
    if (busy) return;
    setBusy(true);
    setActionError(null);
    try {
      const res = await request<{ id?: string; requested?: string }>("/api/inbox/" + path, {
        method: "POST",
        body: data ? JSON.stringify(data) : undefined,
      });
      if (res.requested) changing(res.requested);
      if (res.id) {
        leaveTicket();
        mark(res.id);
        filter("all");
        page(0);
        if (path === "tasks" || path === "rules") {
          setDrafts((d) => ({ ...d, [path]: {} }));
          if (path === "rules") {
            setSource("local");
            setExternal(false);
            setTopic("close_return_pct");
            setExecution("review");
            setSpacing("3600");
            setOperator("abs_gte");
            setThreshold("10");
          }
          show("");
        }
      }
      refresh((n) => n + 1);
      return true;
    } catch (err) {
      setActionError(
        err instanceof Error && err.message === "weight_revoked" ? "inbox.weight_revoked" : "inbox.error",
      );
    } finally {
      setBusy(false);
    }
  }
  const act = (id: string, verb: string, label: ParseKeys) => (
    <button
      type="button"
      disabled={busy}
      className={btn}
      onClick={() => void post("items/" + encodeURIComponent(id) + "/" + verb)}
    >
      {t(label)}
    </button>
  );
  const name = (k: string) =>
    t(
      (
        {
          agent: "inbox.agent",
          research: "inbox.period",
          chat_get_market_data: "reports.return",
          chat_backtest: "tools.backtest",
          backtest: "inbox.ma",
          scheduled: "scheduled.listTitle",
          session: "inbox.session",
          event: "inbox.event",
          paper: "automation.tracking",
          shadow: "automation.tracking",
          thesis: "automation.tracking",
        } as Record<string, ParseKeys>
      )[k] || "inbox.session",
    );
  const signal = (k: string) =>
    k === "portfolio_units"
      ? t("portfolio.changes.unitsSignal")
      : k === "portfolio_opposing"
        ? t("portfolio.changes.opposing")
        : k === "portfolio_weight_pp"
          ? t("portfolio.changes.weight")
          : k === "close_return_pct"
            ? t("inbox.daily")
            : k === "return_pct"
              ? t("inbox.passive")
              : k === "drawdown_pct"
                ? t("runDetail.maxDrawdown") + " %"
                : k;
  function condition(metric: string, op: string, value: string, local: boolean, withName = true) {
    if (local && unitSignal(metric)) return signal(metric);
    const dailyPrice = local && metric === "close_return_pct";
    if (dailyPrice && ((op === "lte" && Number(value) <= 0) || (op === "gte" && Number(value) >= 0))) {
      return [
        ...(withName ? [t("inbox.dailyPrice")] : []),
        t(op === "lte" ? "inbox.falls" : "inbox.rises"),
        Math.abs(Number(value)) + "%",
      ].join(" ");
    }
    const direction = t(
      op === "lte" ? "casebook.option_le" : op === "gte" ? "casebook.option_ge" : "casebook.eitherWay",
    );
    const unit = !local ? "" : metric === "portfolio_weight_pp" ? t("casebook.pp") : "%";
    const title = dailyPrice ? t("inbox.dailyPrice") : local ? signal(metric).replace(/ %$/, "") : metric;
    return [...(withName ? [title] : []), direction, value + unit].join(" ");
  }
  const ruleText = (r: Rule, compact = false) =>
    [
      r.symbol,
      ...(r.source === "local" ? [] : [r.source]),
      condition(r.topic, r.operator, String(r.threshold), r.source === "local"),
      "→",
      name(r.kind),
      ...(r.include_weight_effects ? [t("portfolio.changes.effects")] : []),
      ...(compact ? [] : ["·", t(r.mode === "auto" ? "automation.on" : "inbox.review")]),
    ].join(" ");
  const pausedCount = feed?.rules.filter((rule) => !rule.enabled).length ?? 0;
  const today = new Date().toISOString().slice(0, 10);
  const prior = new Date(Date.now() - 365 * 86400000).toISOString().slice(0, 10);
  return (
    <section className="space-y-3 rounded-xl border bg-card p-4" aria-label={t("inbox.title")}>
      <header className="flex flex-wrap items-center gap-2">
        <Inbox className="size-4" />
        <h2 className="me-auto font-semibold">{t("inbox.title")}</h2>
        <button className={btn} onClick={() => refresh((n) => n + 1)} aria-label={t("projects.refresh")}>
          <RefreshCw className="size-3.5" />
        </button>
        <button
          className={btn}
          aria-expanded={form === "rules"}
          onClick={() => {
            leaveTicket();
            show(form === "rules" ? "" : "rules");
          }}
        >
          {t("inbox.rules")} · {feed?.rules.length ?? 0}
          {pausedCount > 0 && (
            <>
              {" "}
              · {t("automation.paused")} {pausedCount}
            </>
          )}
        </button>
        <button
          className={btn + " bg-primary text-primary-foreground hover:bg-primary/90"}
          aria-expanded={form === "tasks"}
          onClick={() => show(form === "tasks" ? "" : "tasks")}
        >
          + {t("inbox.new")}
        </button>
      </header>
      {feed && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg bg-muted/60 p-3 text-xs">
          <span
            className={
              feed.worker ? "text-emerald-800 dark:text-emerald-300" : "text-amber-900 dark:text-amber-300"
            }
          >
            ● {t("automation.worker")} · {t(feed.worker ? "inbox.online" : "automation.offline")}
          </span>
          <span className="min-w-40 flex-1 text-muted-foreground">
            {t(feed.worker ? (feed.managed ? "inbox.managed" : "inbox.hint") : "inbox.offline")}
          </span>
          {!feed.managed && (
            <button
              disabled={busy || !!workerChange || (feed.worker && feed.stopping)}
              className={btn}
              onClick={() => void post(feed.worker ? "worker/stop" : "worker/start")}
            >
              {workerChange || feed.stopping
                ? t("desk.loading")
                : t(feed.worker ? "inbox.stop" : "inbox.start")}
            </button>
          )}
        </div>
      )}

      {(error || actionError) && (
        <p role={actionError ? "alert" : "status"} className="text-sm text-destructive">
          {t(actionError ?? "inbox.error")}
        </p>
      )}
      {form && (
        <form
          className="space-y-3 rounded-lg border p-3 text-xs"
          onSubmit={(e) => {
            e.preventDefault();
            if (!validTicker) return;
            const values = Object.fromEntries(new FormData(e.currentTarget));
            const spec = {
              symbol: normalized,
              kind,
              ...(kind === "agent" ? { objective: values.objective } : {}),
            };
            void post(
              form,
              form === "tasks"
                ? { ...spec, start: values.start, end: values.end }
                : {
                    ...spec,
                    source,
                    ...(values.weightEffects ? { include_weight_effects: true } : {}),
                    cooldown: Number(spacing === "custom" ? values.cooldown : spacing),
                    topic: source === "local" ? topic : values.customTopic,
                    mode: values.mode,
                    threshold: binarySignal ? 1 : signedThreshold,
                    operator: binarySignal ? "abs_gte" : values.operator,
                    days: Number(values.days),
                    daily_limit: Number(values.limit),
                  },
            );
          }}
        >
          {form === "rules" && !external && (
            <p className="col-span-full text-muted-foreground">
              {t(daily ? "inbox.dailyHint" : "inbox.localHint")}
              <br /> {t("inbox.delivery")}{" "}
              <Link to="/settings#notifications" className="underline underline-offset-2">
                {t("notices.title")}
              </Link>
            </p>
          )}
          <div className="grid gap-x-3 gap-y-4 sm:grid-cols-2 lg:grid-cols-3">
            <label>
              {t("runDetail.symbol")}
              <input
                className={field}
                value={symbol}
                required
                onChange={(e) => update("symbol", e.target.value)}
                aria-invalid={!!ticker && !validTicker}
                placeholder={portfolio ? "AAPL / 0700.HK / 600000.SH" : "AAPL"}
              />
              {(!ticker || !validTicker) && (
                <span className={ticker ? "text-destructive" : "text-muted-foreground"}>
                  {t(portfolio ? "inbox.portfolioHint" : "inbox.usHint")}
                </span>
              )}
            </label>
            {form === "tasks" ? (
              <>
                <label>
                  {t("reports.startDate")}
                  <input className={field} type="date" {...bind("start", prior)} max={today} required />
                </label>
                <label>
                  {t("reports.endDate")}
                  <input className={field} type="date" {...bind("end", today)} max={today} required />
                </label>
              </>
            ) : (
              <>
                <label>
                  {t("inbox.source")}
                  <select
                    className={field}
                    value={external ? "api" : "local"}
                    onChange={(e) => {
                      setExternal(e.target.value === "api");
                      setSource(e.target.value === "api" ? "" : "local");
                      setTopic("close_return_pct");
                    }}
                  >
                    <option value="local">{t("inbox.builtIn")}</option>
                    <option value="api">{t("inbox.external")}</option>
                  </select>
                </label>
                {external && (
                  <label>
                    API · {t("inbox.source")}
                    <input
                      className={field}
                      value={source}
                      required
                      maxLength={96}
                      pattern="(?!local$).+"
                      onChange={(e) => setSource(e.target.value.trim())}
                    />
                  </label>
                )}

                <label>
                  {t("inbox.topic")}
                  {source !== "local" ? (
                    <input
                      className={field}
                      required
                      maxLength={96}
                      {...bind("customTopic")}
                      placeholder="earnings.surprise"
                    />
                  ) : (
                    <select className={field} value={topic} onChange={(e) => setTopic(e.target.value)}>
                      <option value="close_return_pct">{signal("close_return_pct")}</option>
                      {kind === "agent" && (
                        <option value="portfolio_units">{signal("portfolio_units")}</option>
                      )}
                      {kind === "agent" && (
                        <option value="portfolio_opposing">{signal("portfolio_opposing")}</option>
                      )}
                      <option value="portfolio_weight_pp">{signal("portfolio_weight_pp")}</option>
                      <option value="return_pct">{signal("return_pct")}</option>
                      <option value="drawdown_pct">{signal("drawdown_pct")}</option>
                    </select>
                  )}
                </label>
                {binarySignal ? (
                  <p className="sm:col-span-2 text-muted-foreground">
                    {t(
                      topic === "portfolio_units"
                        ? "portfolio.changes.unitsHint"
                        : "portfolio.changes.opposingHint",
                    )}
                  </p>
                ) : (
                  <>
                    <label>
                      {t("casebook.rule")}
                      <select
                        className={field}
                        name="operator"
                        value={operator}
                        onChange={(e) => setOperator(e.target.value)}
                      >
                        <option value="abs_gte">{t("casebook.eitherWay")}</option>
                        <option value="gte">{t(daily ? "inbox.rises" : "casebook.option_ge")}</option>
                        <option value="lte">{t(daily ? "inbox.falls" : "casebook.option_le")}</option>
                      </select>
                    </label>
                    <label>
                      {t(daily ? "inbox.change" : "inbox.value")}{" "}
                      {source === "local" && (topic === "portfolio_weight_pp" ? t("casebook.pp") : "%")}
                      <input
                        className={field}
                        type="number"
                        name="threshold"
                        step="any"
                        value={threshold}
                        min={daily || operator === "abs_gte" ? 0 : undefined}
                        onChange={(e) => setThreshold(e.target.value)}
                        required
                      />
                    </label>
                  </>
                )}
                <label>
                  {t("casebook.triggerAction")}
                  <select
                    className={field}
                    name="mode"
                    value={execution}
                    onChange={(e) => setExecution(e.target.value)}
                  >
                    <option value="review">{t("casebook.waitReview")}</option>
                    <option value="auto">{t("automation.on")}</option>
                  </select>
                </label>
              </>
            )}
            <label>
              {t(form === "rules" ? "inbox.action" : "projects.col_type")}
              <select
                className={field}
                value={kind}
                onChange={(e) => {
                  if (form === "rules" && unitSignal(topic) && e.target.value !== "agent")
                    setTopic("close_return_pct");
                  update("kind", e.target.value);
                }}
              >
                <option value="agent">{t("inbox.agent")}</option>
                <option value="research">{t("inbox.period")}</option>
                <option value="backtest">{t("inbox.ma")}</option>
              </select>
            </label>
            {kind === "agent" && (
              <label className="col-span-full">
                {t("inbox.objective")}
                <textarea {...bind("objective")} className={field} maxLength={1200} required />
                <span className="text-muted-foreground">{t("inbox.agentCost")}</span>
              </label>
            )}
            {form === "rules" &&
              kind === "agent" &&
              source === "local" &&
              topic === "portfolio_weight_pp" && (
                <label className="col-span-full flex items-start gap-2">
                  <input type="checkbox" name="weightEffects" />
                  {t("portfolio.changes.shareEffects")}
                </label>
              )}
            {form === "rules" && (
              <>
                <label>
                  {t("inbox.days")}
                  <input
                    className={field}
                    type="number"
                    min={7}
                    max={3660}
                    {...bind("days", "365")}
                    required
                  />
                </label>
                <details
                  className="col-span-full"
                  onInvalid={(e) => {
                    e.currentTarget.open = true;
                  }}
                >
                  <summary className="cursor-pointer text-muted-foreground">
                    {t("inbox.limits")}
                    {(spacing !== "3600" || (draft.limit ?? "2") !== "2") && (
                      <>
                        {" "}
                        · {t("inbox.spacing")}{" "}
                        {spacing === "custom" ? t("casebook.otherValue") : duration(Number(spacing))} ·{" "}
                        {t("inbox.limit")} {draft.limit ?? 2}
                      </>
                    )}
                  </summary>
                  <div className="mt-2 grid gap-3 sm:grid-cols-3">
                    <label>
                      {t("inbox.spacing")}
                      <select className={field} value={spacing} onChange={(e) => setSpacing(e.target.value)}>
                        {[0, 300, 900, 1800, 3600, 14400, 43200, 86400].map((seconds) => (
                          <option key={seconds} value={seconds}>
                            {duration(seconds)}
                          </option>
                        ))}
                        <option value="custom">{t("casebook.otherValue")}</option>
                      </select>
                    </label>
                    {spacing === "custom" && (
                      <label>
                        {t("inbox.interval")}
                        <input
                          className={field}
                          type="number"
                          min={0}
                          max={86400}
                          {...bind("cooldown", "3600")}
                          required
                        />
                      </label>
                    )}
                    <label>
                      {t("inbox.limit")}
                      <input
                        className={field}
                        type="number"
                        min={1}
                        max={20}
                        {...bind("limit", "2")}
                        required
                      />
                    </label>
                  </div>
                </details>
              </>
            )}
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div aria-live="polite" className="space-y-1 text-muted-foreground">
              {validTicker && form === "rules" && source === "local" && (
                <p className="font-medium text-foreground">
                  {t("inbox.triggerPreview", {
                    symbol: normalized,
                    condition: condition(topic, operator, String(signedThreshold), true),
                    action: t(execution === "review" ? "inbox.review" : "automation.on"),
                  })}
                </p>
              )}
              {validTicker && (
                <p>
                  {form === "rules" ? name(kind) : normalized} · {t("inbox.dailyData")} ·{" "}
                  {us ? "USD" : normalized.endsWith(".HK") ? "HKD" : "CNY"}{" "}
                  {kind === "backtest" && t("inbox.costs")}
                </p>
              )}
            </div>
            <button
              className={btn + " w-full bg-primary text-primary-foreground hover:bg-primary/90 sm:w-auto"}
              disabled={busy || !validTicker}
            >
              {t(form === "tasks" ? "inbox.run" : "settings.save")}
            </button>
          </div>
        </form>
      )}
      {!ticket && !!feed?.rules.length && (
        <section className="space-y-2 text-xs" aria-label={t("inbox.rules")}>
          {[...feed.rules]
            .sort(
              (a, b) =>
                Number(b.id === highlight) - Number(a.id === highlight) ||
                Number(b.enabled) - Number(a.enabled),
            )
            .map((r) =>
              r.evidence_unavailable ? (
                <div key={r.id} className="flex flex-wrap items-center justify-between gap-2 border-t pt-2">
                  <span className="min-w-40 flex-1 text-warning">
                    {t("inbox.invalidRule")} <bdi className="font-mono text-xs">{r.id}</bdi>
                  </span>
                  {r.enabled ? act(r.id, "pause", "automation.pause") : t("automation.paused")}
                </div>
              ) : (
                <div
                  key={r.id}
                  className={
                    "flex flex-wrap items-center justify-between gap-2 border-t pt-2 " +
                    (highlight === r.id ? "text-primary" : "")
                  }
                >
                  <div className="min-w-0 flex-1 space-y-1 break-words">
                    <p className="font-medium text-sm">
                      {highlight === r.id && (
                        <span role="status" className="me-2 text-primary">
                          {t("notices.saved")}
                        </span>
                      )}
                      {!r.enabled && (
                        <span className="me-2 text-muted-foreground">{t("automation.paused")}</span>
                      )}
                      {ruleText(r)}
                    </p>
                    {r.source === "local" && r.topic === "close_return_pct" && (
                      <div className="flex flex-wrap gap-x-3 gap-y-1">
                        {r.check?.day && r.check.change_pct != null && (
                          <bdi>
                            {r.check.day} · <strong>{percent(r.check.change_pct, i18n.language)}</strong>
                          </bdi>
                        )}
                        {r.check ? (
                          <span>{t("inbox." + r.check.status, { defaultValue: t("inbox.error") })}</span>
                        ) : (
                          r.enabled && <span>{t(feed.worker ? "inbox.checking" : "inbox.offline")}</span>
                        )}
                        {r.check?.ticket && r.check.status === "matched" && (
                          <Link
                            className="font-medium text-primary underline underline-offset-2"
                            to={"/scheduled?task=" + encodeURIComponent(r.check.ticket)}
                          >
                            {t("inbox.openTask")}
                          </Link>
                        )}
                        {r.enabled && feed.worker && r.check && (
                          <span className="text-muted-foreground">
                            {t("automation.next")} ·{" "}
                            {new Date(r.check.next_check * 1000).toLocaleString(i18n.language, {
                              month: "short",
                              day: "numeric",
                              hour: "2-digit",
                              minute: "2-digit",
                              timeZoneName: "short",
                            })}
                          </span>
                        )}
                      </div>
                    )}
                    <details className="text-muted-foreground">
                      <summary className="cursor-pointer">
                        {t("inbox.days")} {r.days} · {t("inbox.limits")}
                      </summary>
                      {t("inbox.limit")} {r.daily_limit} · {t("inbox.spacing")} {duration(r.cooldown)}
                      {r.objective && <p>{r.objective}</p>}
                    </details>
                    {r.source === "local" &&
                      ["portfolio_weight_pp", "portfolio_opposing", "portfolio_units"].includes(r.topic) && (
                        <small className="block text-muted-foreground">{t("inbox.weightPause")}</small>
                      )}
                  </div>
                  {act(
                    r.id,
                    r.enabled ? "pause" : "resume",
                    r.enabled ? "automation.pause" : "automation.resume",
                  )}
                </div>
              ),
            )}
        </section>
      )}
      <NotificationHistory
        key={ticket}
        labels={Object.fromEntries(
          (feed?.items ?? [])
            .filter((i) => i.symbol && !i.evidence_unavailable)
            .map((i) => [i.id, i.symbol + " · " + name(i.kind)]),
        )}
      />
      <div className="flex flex-wrap gap-1">
        {(["all", "attention", "active", "history"] as const).map((k) => (
          <button
            key={k}
            aria-pressed={!ticket && view === k}
            className={
              "rounded-md px-2 py-1 text-xs " +
              (!ticket && view === k ? "bg-muted font-semibold" : "text-muted-foreground hover:bg-muted")
            }
            onClick={() => {
              leaveTicket();
              filter(k);
              page(0);
            }}
          >
            {ticket && k === "all" && (
              <ArrowLeft className="me-1 inline size-3.5 rtl:rotate-180" aria-hidden="true" />
            )}
            {t(k === "history" ? "automation.history" : `inbox.${k}`)} {feed?.counts[k] ?? ""}
          </button>
        ))}
      </div>
      {!feed && !error && <p>{t("desk.loading")}</p>}
      {feed?.total === 0 && (ticket || view !== "all" || !feed.rules.length) && (
        <p className="py-3 text-center text-sm text-muted-foreground">
          {t(ticket ? "notices.resultUnavailable" : "inbox.empty")}
        </p>
      )}
      <div className="divide-y">
        {feed?.items.map((item) => {
          const subscription = feed.rules.find((r) => r.id === item.rule);
          const rule = subscription?.evidence_unavailable ? undefined : subscription;
          const paused =
            rule &&
            !rule.enabled &&
            rule.source === "local" &&
            ["portfolio_weight_pp", "portfolio_opposing", "portfolio_units"].includes(rule.topic);
          const actionable = !paused && !subscription?.evidence_unavailable && !item.evidence_unavailable;
          const bt =
            item.kind.endsWith("backtest") ||
            (item.kind === "agent" && typeof item.result?.total_return === "number");
          return (
            <article
              key={item.kind + item.id}
              ref={hasTicket ? focused : undefined}
              tabIndex={hasTicket ? -1 : undefined}
              className={
                "py-3 " +
                (hasTicket
                  ? "border-s-2 border-primary bg-primary/5 px-3"
                  : item.id === highlight
                    ? "bg-muted/40"
                    : "")
              }
            >
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span
                  className={
                    ["review", "failed", "interrupted"].includes(item.state)
                      ? "font-medium text-amber-600"
                      : "text-muted-foreground"
                  }
                >
                  {t(stateLabels[item.state] || "automation.partial")}
                </span>
                <strong className="break-all text-sm">
                  {name(item.kind)} · <bdi>{item.symbol}</bdi>
                </strong>
                <time className="me-auto text-muted-foreground">
                  {item.updated ? new Date(item.updated * 1000).toLocaleString(i18n.language) : ""}
                </time>
                {item.session && (
                  <Link className="underline" to={"/agent?session=" + encodeURIComponent(item.session)}>
                    {t("inbox.session")}
                  </Link>
                )}
                {bt && item.state === "completed" && item.run_id && (
                  <Link className="underline" to={"/runs/" + encodeURIComponent(item.run_id)}>
                    {t("reports.fullReport")}
                  </Link>
                )}
                {item.kind === "backtest" && item.state === "completed" && item.run_id && (
                  <LinkResearch evidence={{ run_id: item.run_id }} />
                )}
                {paused && <span className="text-warning">{t("automation.paused")}</span>}
                {actionable && item.state === "review" && act(item.id, "approve", "layout.confirm")}
                {item.tries != null &&
                  (["queued", "review"].includes(item.state) ||
                    (item.kind === "agent" && item.state === "running")) &&
                  act(item.id, "cancel", "layout.cancel")}
                {item.tries != null &&
                  actionable &&
                  !item.recovering &&
                  !item.kind.startsWith("chat_") &&
                  ["failed", "interrupted"].includes(item.state) &&
                  act(item.id, "retry", "runtime.retry")}
              </div>
              {item.evidence_unavailable ? (
                <p className="mt-1 text-xs text-warning">{t("inbox.evidenceUnavailable")}</p>
              ) : (
                (item.start || item.event || item.state === "failed") && (
                  <p className="mt-1 break-words text-xs text-muted-foreground">
                    {item.objective && <span className="block">{item.objective}</span>}
                    {item.start &&
                      !(item.kind === "research" && item.result && item.state === "completed") && (
                        <bdi className="block">
                          {t("inbox.window")} · {item.start} → {item.end}
                        </bdi>
                      )}
                    {item.event &&
                      (item.event.source === "local" &&
                      ["return_pct", "close_return_pct", "drawdown_pct"].includes(item.event.topic) ? (
                        <span>
                          {item.event.topic === "close_return_pct" &&
                            item.event.as_of &&
                            item.event.as_of + " · "}
                          {signal(item.event.topic)} <bdi>{percent(item.event.value, i18n.language)}</bdi>
                          {rule &&
                            " · " +
                              t("inbox.when") +
                              " " +
                              condition(rule.topic, rule.operator, String(rule.threshold), true, false)}
                          {item.state === "ignored" &&
                            item.reason &&
                            " · " + t("inbox." + item.reason, { defaultValue: t("inbox.ignored") })}
                        </span>
                      ) : (
                        <>
                          {item.event.source === "local" ? t("casebook.localSource") : item.event.source} ·{" "}
                          {signal(item.event.topic)}{" "}
                          {unitSignal(item.event.topic) && item.event.source === "local" ? null : item.event
                              .topic === "portfolio_weight_pp" && item.event.source === "local" ? (
                            <WeightChange value={item.event.value} />
                          ) : (
                            <bdi>{item.event.value.toFixed(3)}</bdi>
                          )}{" "}
                          {rule && " · " + ruleText(rule, true)}
                          {item.reason &&
                            item.state !== "failed" &&
                            !["retry", "cancel", "approve"].includes(item.reason) &&
                            " · " +
                              t("inbox." + item.reason, {
                                defaultValue: item.reason,
                              })}
                        </>
                      ))}
                    {item.state === "failed" && (
                      <>
                        {" "}
                        {item.reason === "model_truncated" || item.reason === "tool_call_as_text" ? (
                          t(`inbox.${item.reason}`)
                        ) : (
                          <>
                            {t("inbox.error")}
                            {item.reason && (
                              <span className="block text-xs text-muted-foreground">
                                {t("inbox." + item.reason, {
                                  defaultValue: "",
                                })}
                              </span>
                            )}
                          </>
                        )}
                      </>
                    )}
                  </p>
                )
              )}
              <WeightBreakdown effects={item.weight_effects} observed={item.event?.value} />
              <Result item={item} />
              {actionable &&
                item.kind === "agent" &&
                ["running", "queued", "completed"].includes(item.state) && (
                  <details className="mt-2 text-xs">
                    <summary className="cursor-pointer font-medium">
                      {t(item.state === "completed" ? "inbox.follow" : "inbox.steer")}{" "}
                      {!!item.pending && (
                        <>
                          {" "}
                          · {t("inbox.pending")} {item.pending}
                        </>
                      )}
                    </summary>
                    <form
                      className="mt-2 flex items-center gap-2"
                      onSubmit={async (e) => {
                        e.preventDefault();
                        const f = e.currentTarget;
                        const message = String(new FormData(f).get("message")).trim();
                        if (
                          message &&
                          (await post("items/" + encodeURIComponent(item.id) + "/steer", { message }))
                        )
                          f.reset();
                      }}
                    >
                      <input
                        name="message"
                        disabled={busy}
                        className={field + " min-w-0"}
                        aria-label={t("inbox.steer")}
                        maxLength={1200}
                        required
                      />
                      <button className={btn} disabled={busy}>
                        {t("layout.confirm")}
                      </button>
                    </form>
                    <p className="mt-1 text-muted-foreground">{t("inbox.agentCost")}</p>
                  </details>
                )}
            </article>
          );
        })}
      </div>
      {!ticket && feed && feed.total > pageSize && (
        <div className="flex items-center justify-end gap-2 text-xs">
          <button className={btn} disabled={!offset} onClick={() => page(offset - pageSize)}>
            ←
          </button>
          {offset + 1}–{offset + feed.items.length} / {feed.total}
          <button
            className={btn}
            disabled={offset + pageSize >= feed.total}
            onClick={() => page(offset + pageSize)}
          >
            →
          </button>
        </div>
      )}
    </section>
  );
}
