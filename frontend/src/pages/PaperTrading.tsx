import { ShadowBranch } from "@/components/portfolio/ShadowBranch";
import { deskPage } from "@/components/desk/ui";
import { reportNumber } from "@/lib/tearsheet";
import i18n from "@/i18n";
import { ShadowEvidence } from "@/components/portfolio/ShadowEvidence";
import { shadowFigure, shadowWarning } from "@/lib/shadowComparison";
import { DividendBalance } from "@/components/portfolio/AccountHistory";
import { ReturnPeriods, ShadowPeriods } from "@/components/portfolio/ReturnPeriods";
import { ExecutionComparison } from "@/components/portfolio/ExecutionComparison";
import { LinkResearch } from "@/components/projects/LinkResearch";
import { PaperSnapshot } from "./PaperSnapshot";
import { AutomationPanel } from "./AutomationPanel";
import { PersonalStrategy, Curve } from "./PersonalStrategy";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate, useSearchParams } from "react-router";
import { MiniEquityChart } from "@/components/charts/MiniEquityChart";
import {
  paperApi,
  combineShadows,
  type CombinedComparison,
  type PaperAccount,
  type PaperSummary,
  type PaperPreview,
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
function fmt(value: unknown) {
  const n = reportNumber(value);
  if (n === null) return "—";
  const tiny = n !== 0 && Math.abs(n) < 1e-8;
  return n.toLocaleString(i18n.language, tiny ? { maximumSignificantDigits: 8 } : { maximumFractionDigits: 8 });
}
const percent = (n: number | null) =>
  n == null
    ? "—"
    : n.toLocaleString(undefined, {
        style: "percent",
        maximumFractionDigits: 2,
      });

import {Compatibility} from "@/components/projects/PanelTools"
function PinnedSimulation({ run, pin, onCreated }: {
  run: string; pin: string; onCreated: (id: string, binding?: { id: string; version: string }) => void;
}) {
  const { t } = useTranslation();
  const [preview, show] = useState<PaperPreview>();
  const [failed, fail] = useState("");
  const [busy, wait] = useState(false);
  const [created, finish] = useState("");
  const [requestId] = useState(() => crypto.randomUUID());
  const [automatic, enable] = useState(false);
  const valid = /^[a-f0-9]{64}$/.test(pin) && !!run;
  useEffect(() => {
    if (!valid) return;
    let current = true;
    paperApi.preview(run, pin)
      .then((result) => { if (current) show(result); })
      .catch(() => { if (current) fail("projects.changedEvidence"); });
    return () => { current = false; };
  }, [run, pin, valid]);

  if (!valid || (!preview && failed)) return <p role="alert">{t("projects.changedEvidence")}</p>;
  if (!preview) return <p role="status">{t("paper.working")}</p>;
  const market = preview.differences.market;
  const currency = currencies[market];
  const ref = { strategy_ref: run, report_sha256: pin, automatic, start: "next_session" };
  return <section className="space-y-3 rounded-xl border border-border bg-card p-4">
    <h2 className="font-medium">{t("paper.fromRun")} · {t(`paper.${market}`)}</h2>
    <Link className="break-all text-xs text-primary" to={`/runs/${encodeURIComponent(run)}?report_sha256=${pin}`}>
      {t("reports.fullReport")} · {run} · {pin.slice(0, 12)}
    </Link>
    <p className="break-words">{preview.symbols.join(", ")}</p>
    <p className="text-xs text-muted-foreground">
      {preview.differences.paper_slippage
        ? [t("thesisTrade.raw"), t("casebook.backtestSlip") + " " + (10000 * preview.differences.backtest_slippage),
           t("casebook.paperSlip") + " " + (10000 * preview.differences.paper_slippage)].join(" · ")
        : t("paper.execution", { rate: percent(preview.differences.backtest_slippage) })}
    </p>
    {created ? <p role="status">{t("paper.accounts")} · {created}</p> :
      <form onSubmit={async (event) => {
        event.preventDefault();
        if (busy) return;
        const fields = new FormData(event.currentTarget);
        wait(true);
        fail("");
        try {
          const result = await paperApi.write({
            action: "create", ...ref, base_currency: currency,
            label: String(fields.get("label")).trim(), cash: fields.get("cash"), request_id: requestId,
          });
          if (!result.id) throw new Error(t("projects.saveError"));
          finish(result.id);
          const bindings = result.versions?.filter(v => v.binding_id === result.binding_id);
          onCreated(result.id, result.binding_id && bindings?.length === 1 && bindings[0].sha256 === preview.version
            ? { id: result.binding_id, version: preview.version } : undefined);
        } catch (error) { fail((error as Error).message); }
        finally { wait(false); }
      }}>
        <fieldset disabled={busy} className="flex flex-wrap items-end gap-3">
          <label>{t("paper.label")}<input className={field} name="label" required maxLength={80} /></label>
          <label>{t("paper.cash")} · {currency}<input className={field} name="cash" type="number" min="0.01" step="0.01" required /></label>
          <label className="flex items-center gap-2 py-2">
            <input type="checkbox" checked={automatic} onChange={(e) => enable(e.target.checked)} />
            {t("paper.daily")}
          </label>
          <button className={primary} type="submit">{busy ? t("paper.working") : t("paper.create")} · {t("paper.nextSession")}</button>
          {!busy && <Link className="py-2 text-primary" to="/" state={{ paperDraft: t("paper.fromRun") + " · " + JSON.stringify(ref) }}>
            {t("paper.askAgent")} →
          </Link>}
        </fieldset>
        {automatic && <p className="mt-2 text-xs">{t("paper.executionNote")}</p>}
        {failed && <p role="alert" className="mt-2 text-destructive">{failed}</p>}
      </form>}
  </section>;
}

export function PaperTrading() {
  const { t } = useTranslation();
  const [query] = useSearchParams();
  const navigate = useNavigate();
  const setup = query.get("setup") === "tracking";
  const project = query.get("project");
  const idea = query.get("idea");
  const [automatic, setAutomatic] = useState(true);
  const [personal, setPersonal] = useState(query.has("personal"));
  const [accounts, setAccounts] = useState<PaperSummary[]>([]);
  const [hidden, showHidden] = useState(false);
  const linked = query.get("account") ?? "";
  const thesis = query.get("thesis");
  const trial = query.get("trial");
  const [requested, select] = useState(linked);
  const [listed, markListed] = useState(false);
  const selected = accounts.some(row => row.id === requested && (hidden || !row.hidden)) ? requested : "";
  useEffect(() => { select(linked); }, [linked]);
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
        markListed(true);
        select((id) => id || (setup ? "" : rows[0]?.id) || "");
      })
      .catch((e) => {
        if (current) {
          markListed(false);
          setAccounts([]);
          fail(e.message);
        }
      });
    return () => {
      current = false;
    };
  }, [hidden, refresh, setup]);
  useEffect(() => {
    let current = true;
    setAccount(current => current?.id === selected ? current : undefined);
    if (selected)
      paperApi
        .get(selected)
        .then((row) => {
          if (!current) return;
          if (row.id !== selected || (row.hidden && !hidden)) {
            setAccount(undefined);
            fail(t("paper.accountUnavailable"));
            return;
          }
          setAccount(row);
        })
        .catch((e) => {
          if (current) {
            setAccount(undefined);
            fail(e.message);
          }
        });
    return () => {
      current = false;
    };
  }, [selected, refresh, hidden]);
  const nav = account?.nav ?? [],
    last = nav[nav.length - 1];
  const gap = account?.report.gap;
  const matches = account?.binding_id
    ? account.versions.filter(row => row.binding_id === account.binding_id)
    : [];
  const binding = matches.length === 1 ? matches[0] : undefined;
  const pinned = selected === linked && !!linked && (query.has("binding") || query.has("version"));
  const changed = pinned && account?.id === selected && (
    account.mode !== "strategy" || account.hidden || !binding ||
    query.getAll("account").length !== 1 || query.getAll("binding").length !== 1 || query.getAll("version").length !== 1 ||
    binding.binding_id !== query.get("binding") || binding.sha256 !== query.get("version")
  );
  const latestBalance = last && balance(last);
  const confirmed = nav.filter(row => balance(row) != null);
  const latestConfirmed = confirmed[confirmed.length - 1];
  const pin = query.get("report_sha256");
  const run = query.get("run"),
    snapshot = query.get("snapshot"),
    source = query.get("source");
  const draft = run
    ? t("paper.fromRun") + " · run_id=" + JSON.stringify(run)
    : snapshot && source
      ? t("paper.track") +
        " · " +
        JSON.stringify({ snapshot_id: snapshot, portfolio_source: source })
      : t("paper.accountDraft");
  return (
    <main className={`${deskPage} pb-16 text-sm lg:pb-16`}>
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div className="space-y-2">
          <h1 className="text-2xl font-semibold">{t("paper.title")}</h1>
          <p className="max-w-xl text-muted-foreground">
            {t("paper.description")}
          </p>
        </div>
        {pin === null && !pinned && <div className="flex flex-wrap items-center gap-3">
        {!setup && !snapshot && <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={automatic} onChange={e=>setAutomatic(e.target.checked)}/>{t("paper.newAccount")} · {t("paper.daily")}</label>}
        {!setup && <Link className={primary} to="/" state={{ paperDraft: snapshot || automatic ? draft : draft + " " + t("paper.manualDraft") }}>
          {run
            ? t("paper.fromRun")
            : snapshot && source
              ? t("paper.track")
              : t("paper.newAccount")}{" "}
          · {t("paper.askAgent")} →
        </Link>}
        </div>}
      </header>
      {run&&pin&&<Compatibility run={run} report={pin}/>}
      {project&&idea&&query.get("panelTrial")&&<Link className={primary} to={"/projects/"+project+"?"+new URLSearchParams({idea,revision:query.get("panelTrial")!})}>{t("casebook.panelPaper")} ↗</Link>}
      {pin !== null && !query.get("panelTrial") && (
        <PinnedSimulation key={JSON.stringify([run, pin, project, idea])} run={run ?? ""} pin={pin}
          onCreated={(id, attachment) => {
            if (run && attachment) {
              const next = new URLSearchParams({
                account: id, binding: attachment.id, version: attachment.version,
                source_run: run, source_report: pin,
              });
              if (project) next.set("project", project);
              if (idea) next.set("idea", idea);
              navigate({ search: next.toString() }, { replace: true });
            }
            setPersonal(false);
            select(id);
            setRefresh((n) => n + 1);
          }} />
      )}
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
          <PaperSnapshot key={String(setup)} tracking={setup} onCreated={(id) => {
            select(id);
            if(setup) navigate("/paper-trading?account="+encodeURIComponent(id),{replace:true});
            setRefresh((n) => n + 1);
          }} />
          <Link to="/scheduled?view=tracking" className="inline-block text-primary underline underline-offset-2">{t("automation.tracking")}</Link>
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
                  // A different account must not inherit the original report or thesis pins.
                  if (!setup) navigate({ search: new URLSearchParams({account:e.target.value}).toString() }, {replace:true});
                }}
              >
                {!selected && <option value="" disabled>{listed && requested ? t("paper.accountUnavailable") : ""}</option>}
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
          {changed && <p role="alert" className="text-warning">
            {t("projects.changedEvidence")} · {t("projects.paperLinkError")}
          </p>}
          {!changed && account && account.id === selected && (
            <fieldset key={account.id} className="min-w-0 space-y-6">
              {pinned && project && thesis && trial && (
                <Link className="inline-block text-sm underline" to={`/projects/${encodeURIComponent(project)}?${new URLSearchParams({ idea: thesis, trial })}`}>
                  {t("thesisTrade.review")}
                </Link>
              )}
              <div className="flex flex-wrap items-center justify-between gap-3">
                <details className="text-xs text-muted-foreground">
                  <summary className="cursor-pointer">{account.label} · {account.base_currency}</summary>
                  <code className="block break-all">{account.id}</code>
                  {binding && <div className="mt-2 break-all">
                    {t("portfolio.attribution.sourceVersion")} · <time>{binding.stored_at_utc}</time>
                    <code className="block">{binding.binding_id}</code>
                    <code className="block">{binding.sha256}</code>
                    {account.binding_terms?.status === "verified" ? <>
                      <p className="mt-2">{t("casebook.firstSessionTerms")} · {account.binding_terms.first_session}</p>
                      <p>{account.binding_terms.market} · {account.binding_terms.schedule} · {account.binding_terms.price_basis}
                        {" · "}{t("casebook.slippage_bps")} {account.binding_terms.slippage_bps}</p>
                      {Object.entries(account.binding_terms.rates).map(([key, value]) =>
                        <p key={key}>{t("casebook." + key, {defaultValue:key})} · {value}</p>)}
                    </> : account.binding_terms?.status === "unverified" &&
                      <p role="alert">{t("projects.changedEvidence")}</p>}
                  </div>}
                </details>
                {!account.hidden && <Link className="text-xs underline" to={"/portfolio?paper_account="+encodeURIComponent(account.id)+"#review"}>{t("portfolioReview.title")} ↗</Link>}
                {pinned && project && idea && <Link className="text-xs underline" to={`/projects/${encodeURIComponent(project)}?idea=${encodeURIComponent(idea)}`}>{t("casebook.trail")}</Link>}
                {account.mode === "strategy" && !account.hidden && !account.comparison && binding?.sha256 &&
                  <LinkResearch origin={pinned && project && query.get("source_run") && query.get("source_report")
                    ? { project, idea, run: query.get("source_run")!, report: query.get("source_report")! }
                    : undefined} evidence={{
                    paper_account_id: account.id, binding_id: binding.binding_id, version: binding.sha256,
                  }} />}
                <div className="flex gap-3">
                  {!account.daily && !account.comparison?.stopped && (
                    <Link
                      className="text-primary"
                      to="/"
                      state={{
                        paperLabel: account.label,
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
                        paperLabel: account.label,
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
                    [t("paper.nav"), latestBalance != null ? fmt(latestBalance) : "—"],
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
                <ReturnPeriods periods={account.report.periods} />
                {gap && (
                  <p role="status" className="text-sm text-muted-foreground">
                    {gap.date} · {gap.reason === "invalid" ? t("portfolio.comparison.invalidClose")
                      : gap.reason === "pending" ? t("portfolio.comparison.pending")
                      : gap.reason === "nonpositive_base" ? t("paper.nonpositiveBase")
                      : t("paper.excluded")}
                  </p>
                )}
                {last?.dividend_receivable && latestBalance != null &&
                  <DividendBalance data={last.dividend_receivable} base={account.base_currency} />}
                {latestConfirmed && nav.length > 1 && (
                  <MiniEquityChart
                    data={nav.map((r) => ({
                      time: r.date,
                      equity: balance(r),
                    }))}
                    height={124}
                    currency={account.base_currency}
                  />
                )}
                <p className="text-muted-foreground">
                  {latestBalance == null && latestConfirmed ? <>
                    {t("paper.latestConfirmedNav")} · <bdi dir="ltr">{latestConfirmed.date} · {fmt(latestConfirmed.nav_base!)} {account.base_currency}</bdi>
                  </> : <bdi>{last?.date ?? t("paper.pending")} · {account.base_currency}</bdi>}
                </p>
              </section>

              {account.comparison && <>
                <Curve data={account.comparison} />
                <ShadowBranch key={[account.id,account.comparison.version,account.comparison.journal_version,account.comparison.through].join(":")} account={account.id} comparison={account.comparison} />
              </>}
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
                        <td><bdi>{fmt(f.price)} {f.currency}</bdi></td>
                        <td>{fmt(f.fee)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
              <PaperHistory account={account} />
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

type NavRow = PaperAccount["nav"][number];

function balance(row: NavRow) {
  return row.gap || row.provisional || row.hindsight ? null : row.nav_base;
}

function PaperHistory({ account }: { account: PaperAccount }) {
  const { t } = useTranslation();
  const { nav, drawdowns } = account;
  const [playing, play] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [day, select] = useState<string>();
  const index = day ? nav.findIndex(row => row.date === day) : -1;
  const current = nav[index];
  const next = nav[index + 1];
  useEffect(() => {
    if (!playing || !current || !next || document.hidden) return;
    const stop = () => play(false);
    const timer = window.setTimeout(() => {
      if (document.hidden) return stop();
      select(next.date);
      if (index + 2 === nav.length) stop();
    }, 1200 / speed);
    document.addEventListener("visibilitychange", stop);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", stop);
    };
  }, [playing, current, next, speed, index, nav.length]);

  const status = (row: NavRow) => row.gap === "invalid" ? t("portfolio.comparison.invalidClose")
    : row.gap === "pending" ? t("portfolio.comparison.pending")
    : row.provisional || row.hindsight ? t("paper.excluded")
    : row.isolation_level === "legacy" ? t("paper.legacy") : "";
  return <details onToggle={event => { if (!event.currentTarget.open) play(false); }}>
    <summary className="cursor-pointer font-semibold">{t("paper.history")}</summary>
    {nav.length > 1 && <div className="my-3 space-y-2 rounded-lg bg-muted/40 p-3 tabular-nums">
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={button} onClick={() => {
          if (!playing && (!current || !next)) select(nav[0].date);
          play(!playing);
        }}>{t(playing ? "history.pause" : "paper.replay")}</button>
        <input type="range" className="h-9 min-w-24 flex-1 accent-primary" aria-label={t("paper.date")}
          min={0} max={nav.length - 1} value={index < 0 ? nav.length - 1 : index}
          aria-valuetext={(current ?? nav[nav.length - 1]).date}
          onChange={event => { play(false); select(nav[event.target.valueAsNumber].date); }} />
        <button type="button" className={button} aria-label={t("paper.replaySpeed", { speed })}
          onClick={() => setSpeed(speed === 4 ? 1 : speed * 2)}>{speed}×</button>
      </div>
      {current && <div className="flex flex-wrap gap-x-4 text-sm">
        <bdi>{current.date}</bdi>
        <span>{status(current)}</span>
        <span>{t("paper.nav")} · <bdi>{fmt(balance(current))} {account.base_currency}</bdi></span>
        <span>{t("runDashboard.seriesDrawdown")} · <bdi>{percent(drawdowns?.[current.date] ?? null)}</bdi></span>
      </div>}
    </div>}
    {nav.slice().reverse().map(row => <p key={row.date} aria-current={current === row ? "date" : undefined}
      className="flex flex-wrap justify-between gap-x-3 border-b border-border py-2 tabular-nums aria-[current=date]:bg-muted">
      <span>{row.date}</span>
      <span>{status(row)}</span>
      <span>{fmt(row.nav_base)}</span>
      {drawdowns && <span>{t("runDashboard.seriesDrawdown")} <bdi>{percent(drawdowns[row.date] ?? null)}</bdi></span>}
    </p>)}
  </details>;
}

function ShadowAmounts({ group, currency }: {
  group: NonNullable<CombinedComparison["attribution"]>["by_currency"][string];
  currency: string;
}) {
  const { t } = useTranslation();
  const rows = [
    ["opening", t("portfolio.attribution.opening")],
    ["transfers", t("portfolio.comparison.netTransfers")],
    ["local_pnl", t("paper.localPnl")],
    ["fx_effect", t("paper.fxEffect")],
    ["closing", t("portfolio.attribution.closing")],
  ] as const;
  return (
    <>
    <table className={table}>
      <thead><tr>
        <th>{currency}</th><th>{t("paper.real")}</th><th>{t("paper.shadow")}</th>
      </tr></thead>
      <tbody>{rows.map(([key, label]) => (
        <tr key={key}>
          <th scope="row" className="whitespace-normal">{label}</th>
          {(["real", "paper"] as const).map(side => (
            <td key={side}><bdi dir="ltr">{fmt(group[side][key])}</bdi></td>
          ))}
        </tr>
      ))}</tbody>
    </table>
    {group.equity_gap && <ExecutionComparison comparison={{ attribution: { ...group.equity_gap, currency } }} />}
    </>
  );
}

function CombinedAttribution({ data, currency }: {
  data: NonNullable<CombinedComparison["attribution"]>;
  currency: string;
}) {
  return (
    <div className="mt-3 overflow-x-auto">
      <ShadowAmounts group={data} currency={currency} />
      {Object.entries(data.by_currency).map(([source, group]) => (
        <details key={source} className="mt-2">
          <summary className="cursor-pointer text-sm"><bdi dir="ltr">{source} → {currency}</bdi></summary>
          <ShadowAmounts group={group} currency={currency} />
        </details>
      ))}
    </div>
  );
}

function ShadowCoverage({ result, accounts }: { result: CombinedComparison; accounts: PaperSummary[] }) {
  const { t } = useTranslation();
  if (!result.accounts?.length) return null;
  return <section className="mt-4 space-y-2 text-sm">
    <h3 className="font-semibold">{t(result.through ? "paper.accountContributions" : "paper.accountCoverage")}</h3>
    {result.accounts.map(row => {
      const label = accounts.find(a => a.id === row.account_id)?.label;
      const gap = row.reporting?.equity_gap?.gap;
      const warning = row.reason ? t(shadowWarning(row.reason, row.evidence_break), { date: row.evidence_break?.date ?? "" }) : null;
      const header = <>
        <bdi className="font-medium">{label || row.account_id}</bdi> · {row.currency}
        {gap != null && <span> · {t("paper.equityGap")} <bdi dir="ltr">{fmt(gap)} {result.currency}</bdi></span>}
      </>;
      return <div key={row.account_id} className="rounded-lg border p-3">
        {row.reporting ? <details>
          <summary className="cursor-pointer">{header}</summary>
          <div className="mt-2 overflow-x-auto">
            <p className="text-xs text-muted-foreground"><bdi>{result.anchor} → {result.through}</bdi></p>
            <ShadowAmounts group={row.reporting} currency={result.currency} />
            {row.native && <details className="mt-2">
              <summary className="cursor-pointer font-medium">{row.currency}</summary>
              <ShadowAmounts group={row.native} currency={row.currency} />
            </details>}
          </div>
        </details> : header}
        <p className="mt-1 text-xs text-muted-foreground">
          {t("paper.accountCoverage")} · <bdi>{row.anchor} → {row.through ?? "—"}</bdi>
          {row.stopped && <> · {t("paper.trackingEnded")}</>}
        </p>
        <ShadowEvidence data={row} />
        {warning && <p className="mt-1 text-xs text-warning">{warning}</p>}
      </div>;
    })}
  </section>;
}

function CombinedShadows({ accounts }: { accounts: PaperSummary[] }) {
  const { t, i18n } = useTranslation();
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
          aria-label={t("portfolio.accounts.reportingCurrency")}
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
            {last.fx_date && <>
              {t("paper.fxDates")} <bdi dir="ltr">
                {result.attribution?.opening_fx_date && result.attribution.opening_fx_date + " → "}
                {last.fx_date}
              </bdi>
            </>}
          </p>
          <p>
            {t("paper.real")} {fmt(result.real_nav!)} ({shadowFigure(last.real, "return", i18n.language)}) ·{" "}
            {t("paper.shadow")} {fmt(result.paper_nav!)} ({shadowFigure(last.paper, "return", i18n.language)})
            · {t("paper.gap")} {shadowFigure(result.difference_pp, "pp", i18n.language)}
          </p>
          <ShadowPeriods data={result} />
          {result.attribution && <CombinedAttribution data={result.attribution} currency={result.currency} />}
        </div>
      )}
      {result && <ShadowCoverage result={result} accounts={accounts} />}
      {result?.conflict ? (
        <p role="alert">
          {result.reason === "journal_conflicting_split" ? t("portfolio.attribution.conflictingSplit") : t("portfolio.attribution.conflictingMark")}{" "}
          <bdi dir="ltr">{result.conflict.market.toUpperCase()} · {result.conflict.symbol} · {result.conflict.date}</bdi>
        </p>
      ) : result?.reason && (
        <p>
          {result.reason === "missing_fx"
            ? t("paper.missingFx")
            : result.reason === "unmatched_flow"
              ? t("paper.unmatchedFlow")
              : result.reason === "waiting_for_common_marks"
                ? t("paper.waiting")
                : result.reason === "nonpositive_base" ? t("paper.nonpositiveBase") : result.reason}
        </p>
      )}
    </details>
  );
}
