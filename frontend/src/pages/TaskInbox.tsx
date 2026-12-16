import type { ParseKeys } from "i18next";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";
import { Inbox, RefreshCw } from "lucide-react";
import { DeskMarkdown } from "@/components/desk/DeskMarkdown";
import { NotificationHistory } from "@/components/settings/NotificationPanel";
import { request } from "@/lib/api";

type Rule = {
  id: string;
  enabled: boolean;
  symbol: string;
  kind: string;
  topic: string;
  operator: string;
  source: string;
  mode: string;
  threshold: number;
  days: number;
  daily_limit: number;
  cooldown: number;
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
  fast: number;
  slow: number;
  run_id: string;
  total_return?: number;
  max_drawdown?: number;
};
type Item = {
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
  rule?: string;
  objective?: string;
  result?: Record<
    string,
    number | Study | string | string[] | Step[] | Variant[] | null
  >;
  start?: string;
  end?: string;
  tries?: number;
  recovering?: boolean;
};
type Feed = {
  items: Item[];
  rules: Rule[];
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
  review: "inbox.review",
  ignored: "inbox.ignored",
  paused: "automation.paused",
  pending: "automation.queued",
  no_change: "automation.no_change",
  partial: "automation.partial",
  settled: "automation.done",
};
const pageSize = 6;
function Result({ item }: { item: Item }) {
  const { t } = useTranslation();
  const metrics = item.result;
  if (!metrics) return null;
  const steps = Array.isArray(metrics.timeline)
    ? (metrics.timeline as Step[])
    : [];
  const variants = Array.isArray(metrics.variants)
    ? (metrics.variants as Variant[])
    : [];
  const fmt = (x: number) =>
    x.toLocaleString(undefined, { maximumFractionDigits: 3 });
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
            {t("inbox.progress")} · {steps.length} ·{" "}
            <bdi>{steps[steps.length - 1].tool}</bdi> ·{" "}
            {t(stateLabels[steps[steps.length - 1].status])}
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
        <Link
          key={v.run_id}
          to={"/runs/" + encodeURIComponent(v.run_id)}
          className="w-full underline underline-offset-2"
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
      ))}
      {Object.entries(metrics).map(([k, v]) =>
        v == null ||
        typeof v === "string" ||
        Array.isArray(v) ||
        (typeof v === "number" && !labels[k]) ? null : typeof v === "number" ? (
          <span key={k}>
            {t(labels[k])}{" "}
            <b>
              {["sharpe", "trade_count"].includes(k)
                ? fmt(v)
                : fmt(v * 100) + "%"}
            </b>
          </span>
        ) : (
          <div key={k}>
            <bdi>
              {k} · {v.first_time.slice(0, 10)} → {v.last_time.slice(0, 10)} ·{" "}
              {fmt(v.first_close)} → {fmt(v.last_close)} ·{" "}
              <b>{fmt(v.return_pct)}%</b>
            </bdi>
          </div>
        ),
      )}
      {typeof metrics.summary === "string" && (
        <details className="w-full min-w-0">
          <summary className="cursor-pointer text-muted-foreground">
            {t("inbox.findings")}{" "}
            {typeof metrics.model === "string" && metrics.model}{" "}
            {Array.isArray(metrics.evidence) && metrics.evidence.join(" · ")}
          </summary>
          <div className="mt-2 max-h-96 overflow-auto break-words text-sm leading-relaxed">
            {item.kind === "agent" ? (
              <DeskMarkdown>{metrics.summary}</DeskMarkdown>
            ) : (
              <pre className="whitespace-pre-wrap">{metrics.summary}</pre>
            )}
          </div>
        </details>
      )}
    </div>
  );
}

export function TaskInbox() {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const ticket = params.get("task") ?? "";
  const focused = useRef<HTMLElement>(null);
  function leaveTicket() {
    if (!ticket) return;
    const next = new URLSearchParams(params);
    next.delete("task");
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
  const [symbol, setSymbol] = useState("AAPL.US");
  const [kind, setKind] = useState("research");
  const [source, setSource] = useState("local");
  const [topic, setTopic] = useState("return_pct");
  const [workerChange, changing] = useState("");
  const [actionError, setActionError] = useState(false);
  const [highlight, mark] = useState("");
  useEffect(() => {
    let live = true,
      timer: number;
    async function load() {
      let wait = 20000;
      try {
        const data = await request<Feed>(
          ticket ? `/api/inbox?ticket=${encodeURIComponent(ticket)}&limit=1`
            : `/api/inbox?view=${view}&offset=${offset}&limit=${pageSize}`,
        );
        if (!live) return;
        if (!ticket && offset && offset >= data.total) {
          page(0);
          return;
        }
        // An older server may ignore the filter. Never present a different task.
        if (ticket && data.items.some(item => item.id !== ticket)) {
          setLoaded(undefined);
          fail(true);
          return;
        }
        setLoaded({ ticket, data });
        fail(false);
        if (workerChange && data.worker === (workerChange === "start"))
          changing("");
        if (
          workerChange ||
          (data.counts.active &&
            (data.worker ||
              data.items.some((item) => item.state === "running")))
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
      setActionError(true);
    }, 20000);
    return () => window.clearTimeout(id);
  }, [workerChange, feed?.stopping]);
  async function post(path: string, data?: object) {
    if (busy) return;
    setBusy(true);
    setActionError(false);
    try {
      const res = await request<{ id?: string; requested?: string }>(
        "/api/inbox/" + path,
        { method: "POST", body: data ? JSON.stringify(data) : undefined },
      );
      if (res.requested) changing(res.requested);
      if (res.id) {
        leaveTicket();
        mark(res.id);
        filter("all");
        page(0);
        if (path === "tasks") show("");
      }
      refresh((n) => n + 1);
      return true;
    } catch {
      setActionError(true);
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
          research: "reports.return",
          chat_get_market_data: "reports.return",
          chat_backtest: "tools.backtest",
          backtest: "tools.backtest",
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
    k === "return_pct"
      ? t("reports.return") + " %"
      : k === "drawdown_pct"
        ? t("runDetail.maxDrawdown") + " %"
        : k;
  const ruleText = (r: Rule, compact = false) =>
    [
      r.symbol,
      r.source,
      signal(r.topic),
      r.operator === "lte" ? "≤" : r.operator === "gte" ? "≥" : "|x| ≥",
      r.threshold,
      "→",
      name(r.kind),
      ...(compact
        ? []
        : [t(r.mode === "auto" ? "automation.on" : "inbox.review")]),
    ].join(" ");
  const today = new Date().toISOString().slice(0, 10);
  const prior = new Date(Date.now() - 365 * 86400000)
    .toISOString()
    .slice(0, 10);
  return (
    <section
      className="space-y-3 rounded-xl border bg-card p-4"
      aria-label={t("inbox.title")}
    >
      <header className="flex flex-wrap items-center gap-2">
        <Inbox className="size-4" />
        <h2 className="me-auto font-semibold">{t("inbox.title")}</h2>
        <button
          className={btn}
          onClick={() => refresh((n) => n + 1)}
          aria-label={t("projects.refresh")}
        >
          <RefreshCw className="size-3.5" />
        </button>
        <button
          className={btn}
          aria-expanded={form === "rules"}
          onClick={() => show(form === "rules" ? "" : "rules")}
        >
          {t("inbox.rules")} ·{" "}
          {feed?.rules.filter((r) => r.enabled).length ?? 0}
        </button>
        <button
          className={
            btn + " bg-primary text-primary-foreground hover:bg-primary/90"
          }
          aria-expanded={form === "tasks"}
          onClick={() => show(form === "tasks" ? "" : "tasks")}
        >
          + {t("inbox.new")}
        </button>
      </header>
      {feed && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg bg-muted/60 p-3 text-xs">
          <span className={feed.worker ? "text-emerald-600" : "text-amber-600"}>
            ● {t("automation.worker")} ·{" "}
            {t(feed.worker ? "inbox.online" : "automation.offline")}
          </span>
          <span className="min-w-40 flex-1 text-muted-foreground">
            {t(
              feed.worker
                ? feed.managed
                  ? "inbox.managed"
                  : "inbox.hint"
                : "inbox.offline",
            )}
          </span>
          {!feed.managed && (
            <button
              disabled={
                busy || !!workerChange || (feed.worker && feed.stopping)
              }
              className={btn}
              onClick={() =>
                void post(feed.worker ? "worker/stop" : "worker/start")
              }
            >
              {workerChange || feed.stopping
                ? t("desk.loading")
                : t(feed.worker ? "inbox.stop" : "inbox.start")}
            </button>
          )}
        </div>
      )}
      <NotificationHistory />
      {(error || actionError) && (
        <p
          role={actionError ? "alert" : "status"}
          className="text-sm text-destructive"
        >
          {t("inbox.error")}
        </p>
      )}
      {form && (
        <form
          className="space-y-3 rounded-lg border p-3 text-xs"
          onSubmit={(e) => {
            e.preventDefault();
            const values = Object.fromEntries(new FormData(e.currentTarget));
            const spec = {
              symbol: symbol.trim().toUpperCase(),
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
                    cooldown: Number(values.cooldown),
                    topic: source === "local" ? topic : values.customTopic,
                    mode: values.mode,
                    threshold: Number(values.threshold),
                    operator: values.operator,
                    days: Number(values.days),
                    daily_limit: Number(values.limit),
                  },
            );
          }}
        >
          {form === "rules" && (
            <p className="text-muted-foreground">{t("inbox.localHint")}</p>
          )}
          <div className="grid gap-2 sm:grid-cols-2 md:grid-cols-4">
            <label>
              {t("runDetail.symbol")}
              <input
                className={field}
                value={symbol}
                required
                onChange={(e) => setSymbol(e.target.value)}
                placeholder="AAPL.US"
              />
            </label>
            <label>
              {t("inbox.new")}
              <select
                className={field}
                value={kind}
                onChange={(e) => setKind(e.target.value)}
              >
                <option value="agent">{t("inbox.agent")}</option>
                <option value="research">{t("reports.return")}</option>
                <option value="backtest">{t("tools.backtest")} MA20/60</option>
              </select>
            </label>
            {kind === "agent" && (
              <label className="col-span-full">
                {t("inbox.objective")}
                <textarea
                  name="objective"
                  className={field}
                  maxLength={1200}
                  required
                />
                <span className="text-muted-foreground">
                  {t("inbox.agentCost")}
                </span>
              </label>
            )}
            {form === "tasks" ? (
              <>
                <label>
                  {t("reports.startDate")}
                  <input
                    className={field}
                    type="date"
                    name="start"
                    defaultValue={prior}
                    max={today}
                    required
                  />
                </label>
                <label>
                  {t("reports.endDate")}
                  <input
                    className={field}
                    type="date"
                    name="end"
                    defaultValue={today}
                    max={today}
                    required
                  />
                </label>
              </>
            ) : (
              <>
                <label>
                  {t("inbox.source")}
                  <input
                    className={field}
                    value={source}
                    required
                    maxLength={96}
                    onChange={(e) => setSource(e.target.value.trim())}
                  />
                </label>
                <label>
                  {t("inbox.topic")}
                  {source !== "local" ? (
                    <input
                      className={field}
                      required
                      maxLength={96}
                      name="customTopic"
                      placeholder="earnings.surprise"
                    />
                  ) : (
                    <select
                      className={field}
                      value={topic}
                      onChange={(e) => setTopic(e.target.value)}
                    >
                      <option value="return_pct">{signal("return_pct")}</option>
                      <option value="drawdown_pct">
                        {signal("drawdown_pct")}
                      </option>
                    </select>
                  )}
                </label>
                <label>
                  {t("scheduled.modeLabel")}
                  <select className={field} name="mode">
                    <option value="review">{t("inbox.review")}</option>
                    <option value="auto">{t("automation.on")}</option>
                  </select>
                </label>
                <label>
                  {t("inbox.topic")}
                  <select className={field} name="operator">
                    <option value="abs_gte">|x| ≥</option>
                    <option value="gte">≥</option>
                    <option value="lte">≤</option>
                  </select>
                </label>
                <label>
                  {t("inbox.value")} {source === "local" && "%"}
                  <input
                    className={field}
                    type="number"
                    name="threshold"
                    step="any"
                    defaultValue="10"
                    required
                  />
                </label>
                <label>
                  {t("inbox.interval")}
                  <input
                    className={field}
                    type="number"
                    min={0}
                    max={86400}
                    name="cooldown"
                    defaultValue="3600"
                    required
                  />
                </label>
                <label>
                  {t("inbox.days")}
                  <input
                    className={field}
                    type="number"
                    min={7}
                    max={3660}
                    name="days"
                    defaultValue="365"
                    required
                  />
                </label>
                <label>
                  {t("inbox.limit")}
                  <input
                    className={field}
                    type="number"
                    min={1}
                    max={20}
                    name="limit"
                    defaultValue="2"
                    required
                  />
                </label>
              </>
            )}
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>
              yfinance · 1D · USD{" "}
              {kind === "backtest" && "100,000 · MA20/60 · 5 bps"}
            </span>
            <button className={btn} disabled={busy}>
              {t(form === "tasks" ? "inbox.run" : "settings.save")}
            </button>
          </div>
          {form === "rules" &&
            feed?.rules.map((r) => (
              <div
                key={r.id}
                className={
                  "flex flex-wrap items-center justify-between gap-2 border-t pt-2 " +
                  (highlight === r.id ? "text-primary" : "")
                }
              >
                <span>
                  {ruleText(r)} · {t("inbox.days")} {r.days} ·{" "}
                  {t("inbox.limit")} {r.daily_limit} · {t("inbox.interval")}{" "}
                  {r.cooldown}
                </span>
                {act(
                  r.id,
                  r.enabled ? "pause" : "resume",
                  r.enabled ? "automation.pause" : "automation.resume",
                )}
              </div>
            ))}
        </form>
      )}
      <div className="flex flex-wrap gap-1">
        {(["all", "attention", "active", "history"] as const).map((k) => (
          <button
            key={k}
            aria-pressed={!ticket && view === k}
            className={
              "rounded-md px-2 py-1 text-xs " +
              (!ticket && view === k
                ? "bg-muted font-semibold"
                : "text-muted-foreground hover:bg-muted")
            }
            onClick={() => {
              leaveTicket();
              filter(k);
              page(0);
            }}
          >
            {t(k === "history" ? "automation.history" : `inbox.${k}`)}{" "}
            {feed?.counts[k] ?? ""}
          </button>
        ))}
      </div>
      {!feed && !error && <p>{t("desk.loading")}</p>}
      {feed?.total === 0 && (
        <p className="py-3 text-center text-sm text-muted-foreground">
          {t(ticket ? "notices.resultUnavailable" : "inbox.empty")}
        </p>
      )}
      <div className="divide-y">
        {feed?.items.map((item) => {
          const rule = feed.rules.find((r) => r.id === item.rule);
          const bt =
            item.kind.endsWith("backtest") ||
            (item.kind === "agent" &&
              typeof item.result?.total_return === "number");
          return (
            <article
              key={item.kind + item.id}
              ref={hasTicket ? focused : undefined}
              tabIndex={hasTicket ? -1 : undefined}
              className={"py-3 " + (hasTicket ? "border-s-2 border-primary bg-primary/5 px-3" : item.id === highlight ? "bg-muted/40" : "")}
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
                  {item.updated
                    ? new Date(item.updated * 1000).toLocaleString()
                    : ""}
                </time>
                {item.session && (
                  <Link
                    className="underline"
                    to={"/agent?session=" + encodeURIComponent(item.session)}
                  >
                    {t("inbox.session")}
                  </Link>
                )}
                {bt && item.state === "completed" && item.run_id && (
                  <Link
                    className="underline"
                    to={"/runs/" + encodeURIComponent(item.run_id)}
                  >
                    {t("runDetail.trust.tools.backtest")}
                  </Link>
                )}
                {item.state === "review" &&
                  act(item.id, "approve", "layout.confirm")}
                {item.tries != null &&
                  (["queued", "review"].includes(item.state) ||
                    (item.kind === "agent" && item.state === "running")) &&
                  act(item.id, "cancel", "layout.cancel")}
                {item.tries != null &&
                  !item.recovering &&
                  !item.kind.startsWith("chat_") &&
                  ["failed", "interrupted"].includes(item.state) &&
                  act(item.id, "retry", "runtime.retry")}
              </div>
              {(item.start || item.event || item.state === "failed") && (
                <p className="mt-1 break-words text-xs text-muted-foreground">
                  {item.objective && (
                    <span className="block">{item.objective}</span>
                  )}
                  {item.start && (
                    <bdi>
                      {item.start} → {item.end}{" "}
                    </bdi>
                  )}
                  {item.event && (
                    <>
                      {item.event.source} · {signal(item.event.topic)}{" "}
                      {item.event.value.toFixed(3)}{" "}
                      {rule && " · " + ruleText(rule, true)}
                      {item.reason &&
                        item.state !== "failed" &&
                        !["retry", "cancel", "approve"].includes(item.reason) &&
                        " · " +
                          t("inbox." + item.reason, {
                            defaultValue: item.reason,
                          })}
                    </>
                  )}
                  {item.state === "failed" && (
                    <>
                      {" "}
                      {t("inbox.error")} {item.reason}
                    </>
                  )}
                </p>
              )}
              <Result item={item} />
              {item.kind === "agent" &&
                ["running", "queued", "completed"].includes(item.state) && (
                  <details className="mt-2 text-xs">
                    <summary className="cursor-pointer font-medium">
                      {t(
                        item.state === "completed"
                          ? "inbox.follow"
                          : "inbox.steer",
                      )}{" "}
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
                        const message = String(
                          new FormData(f).get("message"),
                        ).trim();
                        if (
                          message &&
                          (await post(
                            "items/" + encodeURIComponent(item.id) + "/steer",
                            { message },
                          ))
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
                    <p className="mt-1 text-muted-foreground">
                      {t("inbox.agentCost")}
                    </p>
                  </details>
                )}
            </article>
          );
        })}
      </div>
      {!ticket && feed && feed.total > pageSize && (
        <div className="flex items-center justify-end gap-2 text-xs">
          <button
            className={btn}
            disabled={!offset}
            onClick={() => page(offset - pageSize)}
          >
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
