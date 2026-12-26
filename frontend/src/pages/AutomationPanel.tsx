import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { request } from "@/lib/api";

const PAGE_SIZE = 25;

interface Task {
  id: string;
  revision: string;
  kind: "paper" | "shadow" | "thesis";
  label: string;
  enabled: number;
  ai: number;
  host: "api" | "worker" | null;
  running: boolean;
  queued: number;
  due: number | null;
  details: {
    last_success?: string;
    checked?: string;
    status?: string;
    reason?: string;
    horizons?: Record<string, string>;
    reviews?: string[];
  };
  history: {
    seq: number;
    ended: number;
    outcome: string;
    reason?: string;
    calls: number;
    tokens: number | null;
  }[];
}
type State = {
  total: number;
  tasks: Task[];
  research?: { enabled?: boolean; running?: boolean; paused?: boolean; executable?: boolean };
  allowed: boolean;
  paper_allowed: boolean;
};
const button =
  "rounded-md border border-border px-3 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-50";
const when = (s: number) =>
  new Date(s * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });

export function AutomationPanel({
  account,
  scheduleOnly = false,
  updated,
}: {
  account?: string;
  scheduleOnly?: boolean;
  updated?: () => void;
}) {
  const { t } = useTranslation();
  const [offset, setOffset] = useState(0);
  const [state, setState] = useState<State>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState("");
  const [revision, refresh] = useState(0);
  const latest = useRef<number | undefined>(undefined);
  const notify = useRef(updated);
  notify.current = updated;
  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    let first = true;
    let pending = false;
    async function load() {
      let delay = 30000;
      try {
        if (document.hidden && !first && !pending) return;
        first = false;
        const data = await request<State>(
          "/api/automations" +
            (account
              ? "?key=" + encodeURIComponent("paper:" + account)
              : "?offset=" + offset),
        );
        if (disposed) return;
        if (!account && offset > 0 && offset >= data.total) {
          setOffset(Math.max(0, Math.ceil(data.total / PAGE_SIZE) - 1) * PAGE_SIZE);
          return;
        }
        setState(data);
        pending = data.tasks.some((task) => task.running || task.queued);
        if (pending) delay = 1500;
        const seq = data.tasks[0]?.history[0]?.seq ?? 0;
        if (account && latest.current !== undefined && latest.current !== seq)
          notify.current?.();
        latest.current = seq;
      } catch {
        if (!disposed) setState(undefined);
      } finally {
        if (!disposed) {
          setLoading(false);
          timer = setTimeout(load, delay);
        }
      }
    }
    void load();
    const focus = () => {
      if (!document.hidden) refresh((n) => n + 1);
    };
    document.addEventListener("visibilitychange", focus);
    return () => {
      disposed = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", focus);
    };
  }, [account, revision, offset]);
  async function pauseResearch(paused: boolean) {
    setBusy("research");
    try {
      const research = await request<State["research"]>("/scheduled-runs/status", {
        method: "PUT", body: JSON.stringify({ paused }),
      });
      setState(current => current && { ...current, research });
      setError(false);
      refresh(n => n + 1);
    } catch {
      setError(true);
    } finally {
      setBusy("");
    }
  }
  async function act(task: Task, action: string) {
    setBusy(task.id);
    setError(false);
    try {
      if (!task.host && task.kind !== "thesis" && action === "check") {
        const reply = await request<{ status: string }>(
          "/api/paper-accounts",
          {
            method: "POST",
            body: JSON.stringify({
              action: "settle",
              account_id: task.id.slice(6),
            }),
          },
          35000,
        );
        notify.current?.();
        if (reply.status !== "settled") throw new Error(reply.status);
      } else
        await request(
          "/api/automations?" + new URLSearchParams({ key: task.id, action, revision: task.revision }),
          { method: "POST" },
        );
      refresh((n) => n + 1);
    } catch {
      setError(true);
    } finally {
      setBusy("");
    }
  }
  function reason(code?: string) {
    switch (code) {
      case undefined:
      case "":
        return null;
      case "journal_outdated":
        return t("automation.journal");
      case "strategy_digest_mismatch":
        return t("automation.strategyCheck");
      case "cashflow_break":
        return t("portfolio.comparison.flowBreak");
      case "ledger_evidence_break":
        return t("portfolio.comparison.ledgerBreak");
      case "nonpositive_base":
        return t("paper.nonpositiveBase");
      case "valuation_pending":
      case "not_ready":
        return t("automation.pricePending");
      default:
        return <details className="break-words text-xs">
          <summary className="cursor-pointer">{t("projects.col_detail")}</summary>
          {code}
        </details>;
    }
  }
  function result(code: string) {
    switch (code) {
      case "waiting":
      case "pending":
      case "settled":
      case "incident":
      case "catching_up":
        return t(`paper.daily_${code}`);
      case "partial":
      case "no_change":
        return t(`automation.${code}`);
      default:
        return t("scheduled.statusFailed");
    }
  }
  if (loading)
    return (
      <p className="text-sm text-muted-foreground">{t("scheduled.loading")}</p>
    );
  if (!state) return (
    <div role="status" className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
      {t("connection.requestFailed")}
      <button type="button" className={button} onClick={() => refresh(n => n + 1)}>{t("scheduled.retry")}</button>
    </div>
  );
  const service = state.research;
  const scheduler = service?.enabled === false ? "schedulerOff"
    : service?.enabled && service.running === false ? "schedulerStopped"
    : service?.running && service.paused ? "schedulerPaused"
    : service?.executable === true ? "schedulerRunning" : "schedulerUnknown";
  const empty = <p className="px-5 py-3 text-sm text-muted-foreground">{t("automation.empty")}</p>;
  if (account && !state.tasks.length) return empty;
  const attention = (item: Task) =>
    Boolean(
      item.enabled &&
      (!item.host ||
        item.details.reason ||
        ["failed", "partial", "pending"].includes(item.history[0]?.outcome)),
    );
  return (
    <section className="rounded-xl border border-border bg-card text-sm">
      {!account && (
        <header
          className={
            "flex flex-wrap items-center justify-between gap-2 px-5 py-3" + (scheduleOnly ? "" : " border-b")
          }
        >
          {!scheduleOnly && (
            <h2 className="font-semibold">
              {t("automation.tracking")} · {state.total}
            </h2>
          )}
          {!scheduleOnly && (
            <Link className={button+" bg-primary text-primary-foreground hover:bg-primary/90"} to="/paper-trading?setup=tracking">
              + {t("paper.newAccount")}
            </Link>
          )}
          {scheduleOnly && <><span
            role="status"
            className={
              scheduler === "schedulerRunning"
                ? "text-sm text-emerald-800 dark:text-emerald-300"
                : "text-sm text-amber-900 dark:text-amber-300"
            }
          >
            {t(`scheduled.${scheduler}`)}
          </span>
          {service?.enabled && service.running && typeof service.paused === "boolean" && (
            <>
              <button
                type="button"
                className={button}
                disabled={!!busy}
                onClick={() => void pauseResearch(!service.paused)}
              >
                {t(service.paused ? "scheduled.resumeResearch" : "scheduled.pauseResearch")}
              </button>
              {!service.paused && (
                <p className="w-full text-xs text-muted-foreground">{t("scheduled.pauseHint")}</p>
              )}
            </>
          )}
          </>}
        </header>
      )}
      {error && (
        <p role="alert" className="p-3 text-danger">
          {t("inbox.error")}
        </p>
      )}
      {!scheduleOnly && <>
      {state.total === 0 && empty}
      {!account && !state.allowed && <p className="px-5 py-2 text-xs text-warning">{t("scheduled.schedulerOff")}</p>}
      <div className="divide-y">
        {[...state.tasks]
          .sort((a, b) => Number(attention(b)) - Number(attention(a)))
          .map((item) => {
            const last = item.history[0];
            const active = !!(item.queued || item.running);
            const status = !item.host
              ? "offline"
              : item.running
                ? "running"
                : item.queued
                  ? "queued"
                  : !item.enabled
                    ? "paused"
                    : item.due == null
                      ? "done"
                      : item.due * 1000 < Date.now() - 60000
                        ? "late"
                        : "on";
            const paper = item.kind !== "thesis";
            return (
              <article key={item.id} className="space-y-3 px-5 py-4">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <strong className="break-all">
                    {account ? (
                      t("paper.daily")
                    ) : paper ? (
                      <Link
                        className="hover:underline"
                        to={"/paper-trading?account=" + item.id.slice(6)}
                      >
                        {item.label}
                      </Link>
                    ) : (
                      item.label
                    )}
                  </strong>
                  <span
                    className={
                      attention(item) || status === "late"
                        ? "text-danger"
                        : "text-muted-foreground"
                    }
                  >
                    {!item.host && !item.enabled
                      ? t("automation.paused") + " · "
                      : ""}
                    {t(`automation.${status}`)}

                  </span>
                </div>
                <div className="grid gap-3 tabular-nums sm:grid-cols-2">
                  <div>
                    <div className="text-xs text-muted-foreground">
                      {t("paper.checked")}
                    </div>
                    {last ? (
                      <>
                        {when(last.ended)} · {result(last.outcome)}
                      </>
                    ) : item.details.checked ? (
                      new Date(item.details.checked).toLocaleString() +
                      " · " +
                      result(item.details.status || "")
                    ) : (
                      t("automation.never")
                    )}
                  </div>
                  <div>
                    <div className="text-xs text-muted-foreground">
                      {t("automation.next")}
                      {item.enabled && item.host && item.due ? " · "+Intl.DateTimeFormat().resolvedOptions().timeZone : ""}
                    </div>
                    {item.enabled && item.host && item.due
                      ? when(item.due)
                      : "—"}
                  </div>
                </div>
                {paper && item.details.status === "waiting" && <p className="text-xs text-muted-foreground">{t("automation.firstClose")}</p>}
                {item.details.last_success && (
                  <p>
                    {t("paper.settledThrough")} {item.details.last_success}
                  </p>
                )}
                {item.details.horizons && (
                  <div className="flex flex-wrap gap-4">
                    {Object.entries(item.details.horizons).map(
                      ([label, date]) => (
                        <span key={label}>
                          {item.details.reviews?.some(
                            (r) => r.split("|")[1]?.trim() === label,
                          )
                            ? "✓ "
                            : ""}
                          {label} · {date}
                        </span>
                      ),
                    )}
                  </div>
                )}
                {!!item.details.reviews?.length && (
                  <div className="overflow-x-auto">
                    <table className="w-full whitespace-nowrap text-end text-xs tabular-nums">
                      <thead className="text-muted-foreground">
                        <tr>
                          {(
                            [
                              "alphaZoo.period",
                              "projects.col_date",
                              "projects.col_return",
                              "paper.benchmark",
                              "projects.col_excess",
                            ] as const
                          ).map((key) => (
                            <th
                              key={key}
                              scope="col"
                              className="px-2 py-1 text-end font-medium first:text-start"
                            >
                              {t(key)}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {item.details.reviews.map((row) => {
                          const fields = row.split("|").slice(1, -1);
                          return (
                            <tr key={row} className="border-t">
                              {Array.from({ length: 5 }, (_, i) => (
                                <td
                                  key={i}
                                  className="px-2 py-1.5 first:text-start"
                                >
                                  {fields[i]?.trim() || "—"}
                                </td>
                              ))}
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
                {item.details.reason && <div className="text-destructive">{reason(item.details.reason)}</div>}
                {!item.host && (account || state.allowed) && (
                  <p className="text-xs text-muted-foreground">
                    {!state.allowed ? t("scheduled.schedulerOff")
                      : paper && !state.paper_allowed
                        ? t("casebook.paperOff")
                        : t("automation.unknown")}
                  </p>
                )}
                <div className="flex flex-wrap items-center gap-2">
                  {!account && paper && <Link className={button} to={"/paper-trading?account="+encodeURIComponent(item.id.slice(6))}>{t("automation.viewAccount")}</Link>}
                  <button
                    className={button}
                    disabled={!!busy || active || (!item.host && !paper)}
                    onClick={() => void act(item, "check")}
                  >
                    {t(
                      !item.host && paper
                        ? "paper.advance"
                        : "automation.check",
                    )}
                  </button>
                  <button
                    className={button}
                    disabled={!!busy}
                    onClick={() =>
                      void act(item, item.enabled ? "pause" : "resume")
                    }
                  >
                    {t(item.enabled ? "automation.pause" : "automation.resume")}
                  </button>
                  {paper && (
                    <label className="flex items-center gap-2 text-xs text-muted-foreground">
                      <input
                        type="checkbox"
                        checked={!!item.ai}
                        disabled={!!busy}
                        onChange={() =>
                          void act(item, item.ai ? "ai_off" : "ai_on")
                        }
                      />
                      {t("automation.ai")}
                    </label>
                  )}
                </div>
                {last && (
                  <details className="text-xs text-muted-foreground">
                    <summary className="cursor-pointer">
                      {t("automation.history")}
                    </summary>
                    {item.history.map((r) => (
                      <div
                        key={r.seq}
                        className="mt-2 flex flex-wrap justify-between gap-2"
                      >
                        <span>{when(r.ended)}</span>
                        <div>
                          {result(r.outcome)} {reason(r.reason)}
                        </div>
                        {!!r.calls && (
                          <span>
                            AI × {r.calls} · {r.tokens ?? "—"}{" "}
                            {t("agent.tokenUsage.live")}
                          </span>
                        )}
                      </div>
                    ))}
                  </details>
                )}
              </article>
            );
          })}
      </div>
      {state.total > PAGE_SIZE && (
        <div className="flex items-center justify-end gap-3 px-5 py-2">
          <button
            className={button}
            aria-label={t("reports.previous")}
            disabled={!offset}
            onClick={() => setOffset(offset - PAGE_SIZE)}
          >
            ‹
          </button>
          {offset + 1}–{offset + state.tasks.length} / {state.total}
          <button
            className={button}
            aria-label={t("reports.next")}
            disabled={offset + PAGE_SIZE >= state.total}
            onClick={() => setOffset(offset + PAGE_SIZE)}
          >
            ›
          </button>
        </div>
      )}
      <p className="border-t px-5 py-3 text-xs leading-relaxed text-muted-foreground">
        {t("automation.host")}
      </p>
      </>}
    </section>
  );
}

export function ResearchControls({
  id,
  revision,
  paused,
  failed,
  refresh,
}: {
  id: string;
  revision: string;
  paused?: boolean;
  failed: boolean;
  refresh: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true);
    try {
      await request(
        "/scheduled-runs/" +
          encodeURIComponent(id) +
          "/automation?" +
          new URLSearchParams({ action: paused ? "resume" : failed ? "retry" : "pause", revision }),
        { method: "POST" },
      );
      setError(false);
      await refresh();
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {error && <span role="alert">{t("scheduled.statusFailed")}</span>}
      <button disabled={busy} className={button} onClick={() => void run()}>
        {t(
          paused
            ? "automation.resume"
            : failed
              ? "scheduled.retry"
              : "automation.pause",
        )}
      </button>
    </>
  );
}
