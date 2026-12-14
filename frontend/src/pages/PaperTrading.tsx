import { PaperSnapshot } from "./PaperSnapshot";
import { AutomationPanel } from "./AutomationPanel";
import { PersonalStrategy, Curve } from "./PersonalStrategy";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";
import { MiniEquityChart } from "@/components/charts/MiniEquityChart";
import {
  paperApi,
  combineShadows,
  type CombinedComparison,
  type PaperAccount,
  type PaperSummary,
} from "@/lib/api";

const field =
  "block w-full min-w-0 rounded-lg border border-border bg-background px-3 py-2 text-sm";
const button =
  "rounded-lg border border-border px-3 py-2 text-sm hover:bg-muted disabled:opacity-50";
const primary =
  "rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50";
const table =
  "w-full whitespace-nowrap text-start text-sm tabular-nums [&_td]:p-2 [&_th]:p-2 [&_th]:text-start [&_th]:font-normal [&_th]:text-muted-foreground [&_tr]:border-b [&_tr]:border-border";
const currencies = { us: "USD", hk: "HKD", cn_a: "CNY" };
const fmt = (n: number | string) =>
  Number(n).toLocaleString(undefined, { maximumFractionDigits: 4 });
const percent = (n: number | null) =>
  n == null
    ? "—"
    : n.toLocaleString(undefined, {
        style: "percent",
        maximumFractionDigits: 2,
      });

export function PaperTrading() {
  const { t } = useTranslation();
  const [query] = useSearchParams();
  const [automatic, setAutomatic] = useState(true);
  const [personal, setPersonal] = useState(query.has("personal"));
  const [accounts, setAccounts] = useState<PaperSummary[]>([]);
  const [hidden, showHidden] = useState(false);
  const [selected, select] = useState(query.get("account") ?? "");
  const [account, setAccount] = useState<PaperAccount>();
  const [error, fail] = useState("");
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    const update = () => {
      if (!document.hidden) setRefresh((n) => n + 1);
    };
    const timer = window.setInterval(update, 300_000);
    document.addEventListener("visibilitychange", update);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, []);
  useEffect(() => {
    let current = true;
    fail("");
    paperApi
      .list(hidden)
      .then((rows) => {
        if (!current) return;
        setAccounts(rows);
        select((id) =>
          rows.some((r) => r.id === id) ? id : (rows[0]?.id ?? ""),
        );
      })
      .catch((e) => {
        if (current) fail(e.message);
      });
    return () => {
      current = false;
    };
  }, [hidden, refresh]);
  useEffect(() => {
    let current = true;
    if (!selected) setAccount(undefined);
    if (selected)
      paperApi
        .get(selected)
        .then((row) => {
          if (current) setAccount(row);
        })
        .catch((e) => {
          if (current) fail(e.message);
        });
    return () => {
      current = false;
    };
  }, [selected, refresh]);
  const nav = account?.nav ?? [],
    last = nav[nav.length - 1];
  const run = query.get("run"),
    snapshot = query.get("snapshot"),
    source = query.get("source");
  const draft = run
    ? t("paper.fromRun") + " · run_id=" + JSON.stringify(run)
    : snapshot && source
      ? t("paper.track") +
        " · " +
        JSON.stringify({ snapshot_id: snapshot, portfolio_source: source })
      : t("paper.newAccount");
  return (
    <main className="mx-auto max-w-5xl space-y-6 p-4 pb-16 text-sm sm:p-8">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div className="space-y-2">
          <h1 className="text-2xl font-semibold">{t("paper.title")}</h1>
          <p className="max-w-xl text-muted-foreground">
            {t("paper.description")}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
        {!snapshot && <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={automatic} onChange={e=>setAutomatic(e.target.checked)}/>{t("paper.daily")}</label>}
        <Link className={primary} to="/" state={{ paperDraft: snapshot || automatic ? draft : draft+" · automatic=false" }}>
          {run
            ? t("paper.fromRun")
            : snapshot && source
              ? t("paper.track")
              : t("paper.newAccount")}{" "}
          · {t("paper.askAgent")} →
        </Link>
        </div>
      </header>
      {!accounts.length && <p className="text-xs text-muted-foreground">{t("automation.host")}</p>}
      <div className="flex gap-2">
        <button
          className={!personal ? primary : button}
          onClick={() => setPersonal(false)}
        >
          {t("paper.accounts")}
        </button>
        <button
          className={personal ? primary : button}
          onClick={() => setPersonal(true)}
        >
          {t("paper.personal")}
        </button>
      </div>
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {personal ? (
        <PersonalStrategy />
      ) : (
        <>
          <PaperSnapshot onCreated={(id) => { select(id); setRefresh((n) => n + 1); }} />
          {accounts.filter((a) => a.shadow).length >= 2 && (
            <CombinedShadows accounts={accounts.filter((a) => a.shadow)} />
          )}
          <div className="flex flex-wrap items-end gap-4 border-b border-border pb-4">
            <label className="min-w-48 flex-1">
              {t("paper.accounts")}
              <select
                className={field}
                value={selected}
                disabled={!accounts.length}
                onChange={(e) => {
                  fail("");
                  select(e.target.value);
                }}
              >
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.shadow ? t("paper.shadow") + " · " : ""}
                    {a.label} · {a.base_currency}{a.interval === "5m" ? " · 5m" : ""}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex items-center gap-2 py-2">
              <input
                type="checkbox"
                checked={hidden}
                onChange={(e) => showHidden(e.target.checked)}
              />
              {t("paper.showHidden")}
            </label>
          </div>
          {account && account.id === selected && (
            <fieldset key={account.id} className="min-w-0 space-y-6">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <code className="break-all text-xs text-muted-foreground">
                  {account.id}
                </code>
                <div className="flex gap-3">
                  {!account.daily && !account.comparison?.stopped && (
                    <Link
                      className="text-primary"
                      to="/"
                      state={{
                        paperDraft:
                          t("paper.updatePrompt") + " · id=" + account.id,
                      }}
                    >
                      {t("paper.advance")} · {t("paper.askAgent")} →
                    </Link>
                  )}
                  {account.comparison && !account.comparison.stopped && (
                    <Link
                      className="text-muted-foreground"
                      to="/"
                      state={{
                        paperDraft:
                          t("paper.stopTracking") + " · id=" + account.id,
                      }}
                    >
                      {t("paper.stopTracking")} →
                    </Link>
                  )}
                </div>
              </div>
              {!account.comparison?.stopped && <AutomationPanel key={account.id} account={account.id} updated={()=>setRefresh(n=>n+1)} />}
              {(account.daily?.diagnosis || account.daily?.agent_error) && !account.comparison?.stopped && (
                <section role="status" className="rounded-lg bg-muted/50 px-4 py-3">
                  {account.daily.diagnosis && <p>{account.daily.diagnosis}</p>}
                  {account.daily.agent_error && (
                    <p>{t("paper.diagnosisUnavailable")}</p>
                  )}
                </section>
              )}
              <section className="space-y-4">
                <div className="grid grid-cols-2 gap-4 tabular-nums sm:grid-cols-4">
                  {[
                    [t("paper.nav"), last ? fmt(last.nav_base) : "—"],
                    [t("paper.cash"), fmt(account.cash[account.base_currency])],
                    [
                      t("runDashboard.kpiTotalReturn"),
                      percent(account.report.total_return),
                    ],
                    [
                      t("runDashboard.kpiMaxDrawdown"),
                      percent(account.report.max_drawdown),
                    ],
                  ].map(([label, value]) => (
                    <div key={label}>
                      <p className="text-muted-foreground">{label}</p>
                      <p className="mt-1 text-xl font-medium">{value}</p>
                    </div>
                  ))}
                </div>
                {nav.length > 1 && (
                  <MiniEquityChart
                    data={nav.map((r) => ({
                      time: r.date,
                      equity: r.nav_base,
                    }))}
                    height={124}
                  />
                )}
                <p className="text-muted-foreground">
                  {last?.date ?? t("paper.pending")} · {account.base_currency}
                </p>
              </section>

              {account.comparison && <Curve data={account.comparison} />}
              {Object.entries(account.cash)
                .filter(([ccy]) => ccy !== account.base_currency)
                .map(([ccy, value]) => (
                  <p key={ccy}>
                    {t("paper.cash")} · {ccy} {fmt(value)}
                  </p>
                ))}
              {account.fx_orders?.map((o) => (
                <p key={o.id}>
                  {o.from_ccy} → {o.to_ccy} · {o.status}
                </p>
              ))}
              <section className="overflow-auto">
                <h2 className="font-semibold">{t("paper.positions")}</h2>
                <table className={table}>
                  <thead>
                    <tr>
                      <th>{t("paper.symbol")}</th>
                      <th>{t("paper.quantity")}</th>
                      <th>{t("paper.cost")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {account.positions.map((p, i) => (
                      <tr key={i}>
                        <td>{p.symbol}</td>
                        <td>{fmt(p.qty)}</td>
                        <td>{fmt(p.avg_cost)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
              <section className="overflow-auto">
                <h2 className="font-semibold">{t("paper.orders")}</h2>
                <table className={table}>
                  <tbody>
                    {account.orders.map((o) => (
                      <tr key={o.id}>
                        <td>{o.symbol}</td>
                        <td>
                          {t(o.side === "buy" ? "paper.buy" : "paper.sell")}
                        </td>
                        <td>{fmt(o.qty)}</td>
                        <td>{o.reason_code || o.status}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
              <section className="overflow-auto">
                <h2 className="font-semibold">{t("paper.fills")}</h2>
                <table className={table}>
                  <thead>
                    <tr>
                      {(
                        [
                          "date",
                          "symbol",
                          "side",
                          "quantity",
                          "price",
                          "fee",
                        ] as const
                      ).map((k) => (
                        <th key={k}>{t(`paper.${k}`)}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {account.fills.map((f) => (
                      <tr key={f.id}>
                        <td>{account.interval === "5m" && f.fill_instant ? new Date(f.fill_instant).toLocaleString() : f.session_date}</td>
                        <td>{f.symbol}</td>
                        <td>
                          {t(f.side === "buy" ? "paper.buy" : "paper.sell")}
                        </td>
                        <td>{fmt(f.qty)}</td>
                        <td>{fmt(f.price)}</td>
                        <td>{fmt(f.fee)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
              <details>
                <summary className="cursor-pointer font-semibold">
                  {t("paper.history")}
                </summary>
                {nav
                  .slice()
                  .reverse()
                  .map((r) => (
                    <p
                      className="flex justify-between border-b border-border py-2 tabular-nums"
                      key={r.date}
                    >
                      <span>{r.date}</span>
                      <span>
                        {r.isolation_level === "legacy"
                          ? t("paper.legacy")
                          : r.hindsight || r.provisional
                            ? t("paper.excluded")
                            : ""}
                      </span>
                      {fmt(r.nav_base)}
                    </p>
                  ))}
              </details>
              <details>
                <summary className="cursor-pointer font-semibold">
                  {t("paper.events")}
                </summary>
                {account.events.map((e) => (
                  <p className="border-b border-border py-2" key={e.id}>
                    {e.instant.slice(0, 10)} · {e.code}
                  </p>
                ))}
              </details>
            </fieldset>
          )}
        </>
      )}
    </main>
  );
}

function CombinedShadows({ accounts }: { accounts: PaperSummary[] }) {
  const { t } = useTranslation();
  const [ids, pick] = useState<string[]>([]);
  const [ccy, base] = useState("USD");
  const [pending, wait] = useState(false);
  const [result, show] = useState<CombinedComparison>();
  const [error, fail] = useState("");
  const last = result?.curve[result.curve.length - 1];
  return (
    <details className="rounded-xl border border-border bg-card p-4">
      <summary className="cursor-pointer font-medium">
        {t("paper.combine")}
      </summary>
      <fieldset
        disabled={pending}
        className="mt-3 flex flex-wrap items-center gap-4"
        onChange={() => {
          show(undefined);
          fail("");
        }}
      >
        {accounts.map((a) => (
          <label key={a.id}>
            <input
              type="checkbox"
              checked={ids.includes(a.id)}
              onChange={(e) =>
                pick(
                  e.target.checked
                    ? [...ids, a.id]
                    : ids.filter((i) => i !== a.id),
                )
              }
            />{" "}
            {a.label} · {a.base_currency}{a.interval === "5m" ? " · 5m" : ""}
          </label>
        ))}
        <select
          aria-label={t("paper.fx")}
          className={field + " w-auto"}
          value={ccy}
          onChange={(e) => base(e.target.value)}
        >
          {Object.values(currencies).map((c) => (
            <option key={c}>{c}</option>
          ))}
        </select>
        <button
          className={primary}
          disabled={ids.length < 2}
          onClick={async () => {
            wait(true);
            fail("");
            show(undefined);
            try {
              show(await combineShadows(ids, ccy));
            } catch (e) {
              fail((e as Error).message);
            } finally {
              wait(false);
            }
          }}
        >
          {t(pending ? "paper.working" : "paper.combine")}
        </button>
      </fieldset>
      {error && <p role="alert">{error}</p>}
      {result && last && (
        <div className="mt-4 space-y-1 tabular-nums">
          <p>
            {result.anchor} → {last.date} · {result.currency}{" "}
            {last.fx_date && t("paper.fx") + " " + last.fx_date}
          </p>
          <p>
            {t("paper.real")} {fmt(result.real_nav!)} ({percent(last.real)}) ·{" "}
            {t("paper.shadow")} {fmt(result.paper_nav!)} ({percent(last.paper)})
            · {t("paper.gap")} {result.difference_pp?.toFixed(2)}
          </p>
        </div>
      )}
      {result?.reason && (
        <p>
          {result.reason === "missing_fx"
            ? t("paper.missingFx")
            : result.reason === "unmatched_flow"
              ? t("paper.unmatchedFlow")
              : result.reason === "waiting_for_common_marks"
                ? t("paper.waiting")
                : result.reason}
        </p>
      )}
    </details>
  );
}
