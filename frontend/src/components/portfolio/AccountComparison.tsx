import { ShadowEvidence } from "@/components/portfolio/ShadowEvidence";
import { shadowFigure, shadowWarning } from "@/lib/shadowComparison";
import { AccountHistory, CurrencyLegs, DividendBalance, type BalancePoint } from "./AccountHistory";
import { ShadowPeriods } from "@/components/portfolio/ReturnPeriods";
import { ExecutionComparison } from "@/components/portfolio/ExecutionComparison";
import { Fragment, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { request, type Comparison } from "@/lib/api";

type Account = {
  label: string;
  paper_id?: string;
  read_origin?: string;
  failure_kind?: "configuration" | "stale_fx";
  environment: "live" | "paper" | "shadow" | "import" | "unknown";
  currency: string;
  nav: number | null;
  valuation_basis?: "holdings_only" | "cash_excluded";
  included_value?: number | null;
  invested?: number | null;
  history?: (BalancePoint & { invested?: number | null; included_value?: number | null })[];
  dividend_receivable?: BalancePoint["dividend_receivable"];
  cash: number | null;
  cash_breakdown?: {
    basis: "ledger" | "reported";
    rate_date: string | null;
    legs: { currency: string; amount: number; value: number; rate: number; reserved_fx?: number }[];
    disclosures?: { reporting_currency: string; currency: string; available_cash?: number;
      withdraw_cash?: number; frozen_cash?: number; settling_cash?: number }[];
  } | null;
  exposure: number | null;
  comparison?: (Pick<Comparison, "first_late_decision" | "opening_basis" | "real_periods" | "paper_periods" | "evidence_break" | "anchor" | "through" | "stopped" | "reason" | "difference_pp" | "attribution" | "deviations" | "executions" | "risk" | "latest_gap"> & {
    real: number | null;
    paper: number | null;
  }) | null;
  risk?: {
    gross: number;
    long: number;
    short: number;
    largest: string | null;
    largest_weight: number;
    hhi: number | null;
    currency_net: Record<string, number>;
  } | null;
  as_of: string | null;
  status: "ok" | "error" | "pending";
};
type BrokerRisk = { status: "unavailable" } | (NonNullable<Account["risk"]> & {
  status: "ok";
  account_count: number;
  read_origin: string;
  environment: "live" | "paper";
  net: number;
  currency_excludes_contracts?: boolean;
  positions: { contract_scope?: string; symbol: string; currency: string; accounts: number; long: number; short: number; gross: number; net: number }[];
});
type Overview = { broker_risk?: BrokerRisk; accounts: Account[]; paper_status: "ok" | "unavailable" };

function CashDetails({ data, base }: { data: NonNullable<Account["cash_breakdown"]>; base: string }) {
  const { t, i18n } = useTranslation();
  const amount = (code: string, value?: number) => value == null ? "—" :
    new Intl.NumberFormat(i18n.language, { style: "currency", currency: code, currencyDisplay: "code",
      maximumFractionDigits: 8 }).format(value);
  return <div className="space-y-3 py-3 text-xs">
    <p className="text-muted-foreground">
      {t(data.basis === "ledger" ? "portfolio.comparison.frozenCash" : "portfolio.comparison.reportedCash")}
      {data.rate_date && <> · {t("paper.fxDates")} <bdi>{data.rate_date}</bdi></>}
    </p>
    <CurrencyLegs legs={data.legs} base={base} />
    {data.disclosures?.map((info, index) => <div key={index} className="flex flex-wrap gap-4 border-t pt-2">
      <bdi>{info.reporting_currency} / {info.currency}</bdi>
      {([["cashAvailable", info.available_cash], ["cashWithdrawable", info.withdraw_cash],
        ["cashFrozen", info.frozen_cash], ["cashSettling", info.settling_cash]] as const).map(([name, value]) =>
        <span key={name}>{t(`portfolio.accounts.${name}`)} <bdi>{amount(info.currency, value)}</bdi></span>)}
    </div>)}
  </div>;
}

export function AccountComparison({ snapshotId }: { snapshotId?: string }) {
  const { t, i18n } = useTranslation();
  const [expanded, expand] = useState<number | null>(null);
  const [cashRow, showCash] = useState<number | null>(null);
  const [chart, showChart] = useState<number | null>(null);
  const [overview, setOverview] = useState<Overview>();
  useEffect(() => {
    const controller = new AbortController();
    expand(null);
    showCash(null);
    showChart(null);
    setOverview(undefined);
    const query = snapshotId ? "?snapshot_id=" + encodeURIComponent(snapshotId) : "";
    request<Overview>("/api/portfolio/accounts" + query, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setOverview(data); })
      .catch(() => { if (!controller.signal.aborted) setOverview({ accounts: [], paper_status: "unavailable" }); });
    return () => controller.abort();
  }, [snapshotId]);

  if (!overview || (overview.paper_status === "ok" && !overview.accounts.length)) return null;
  const environment = {
    live: t("portfolio.env.live"), paper: t("portfolio.env.paper"), shadow: t("paper.shadow"),
    import: t("portfolio.imports.source"), unknown: "—",
  };
  const percent = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 2 });
  const combined = overview.broker_risk;
  return <section className="min-w-0 rounded-xl border bg-card p-5">
    <h2 className="font-semibold">{t("portfolio.comparison.title")}</h2>
    <p className="mt-1 text-xs text-muted-foreground">{t("portfolio.comparison.note")}</p>
    {combined?.status === "unavailable" && <p className="mt-3 text-xs text-muted-foreground">
      {t("portfolio.comparison.noCombined")}
    </p>}
    {combined?.status === "ok" && <details className="mt-3 rounded-lg bg-muted/40 p-3 text-sm tabular-nums">
      <summary className="cursor-pointer font-medium">
        {t("portfolio.comparison.combined")} · {combined.read_origin === "injected"
          ? t("portfolio.notices.injected") : environment[combined.environment]} · {combined.account_count} {t("paper.accounts")}
        <span className="ms-3">{t("portfolio.comparison.gross")} <bdi>{percent.format(combined.gross)}</bdi></span>
      </summary>
      <div className="my-3 flex flex-wrap gap-x-5 gap-y-2 text-xs">
        <span>{t("portfolio.comparison.sides")} <bdi>{percent.format(combined.long)} / {percent.format(combined.short)}</bdi></span>
        <span>{t("portfolio.comparison.net")} <bdi>{percent.format(combined.net)}</bdi></span>
        <span>{t("portfolio.comparison.hhi")} {combined.hhi?.toLocaleString(i18n.language, { maximumFractionDigits: 4 }) ?? "—"}</span>
        {Object.keys(combined.currency_net).length > 0 && <span>{t("portfolio.comparison.currencyNet")} {Object.entries(combined.currency_net).map(([code, value]) =>
          <bdi key={code} className="ms-2">{code} {percent.format(value)}</bdi>)}</span>}
      </div>
      {combined.currency_excludes_contracts && <p className="mb-3 text-xs text-muted-foreground">
        {t("portfolio.comparison.contractScope")}
      </p>}
      <div className="max-h-64 overflow-auto">
        <table className="w-full whitespace-nowrap text-end text-xs [&_th]:text-end [&_td]:ps-4 [&_tr]:border-b [&_th]:py-2">
          <thead className="sticky top-0 bg-card"><tr>
            <th className="!text-start">{t("runDetail.symbol")}</th><th>{t("paper.accounts")}</th>
            <th>{t("portfolio.comparison.sides")}</th><th>{t("portfolio.comparison.gross")}</th>
            <th>{t("portfolio.comparison.net")}</th>
          </tr></thead>
          <tbody>{combined.positions.map(row => <tr key={JSON.stringify([row.symbol, row.currency, row.contract_scope])}>
            <th scope="row" className="!text-start"><bdi>{row.symbol} · {row.currency}</bdi>
              {row.contract_scope && <bdi className="block text-xs font-normal text-muted-foreground">{row.contract_scope}</bdi>}
            </th>
            <td>{row.accounts}</td><td><bdi>{percent.format(row.long)} / {percent.format(row.short)}</bdi></td>
            <td>{percent.format(row.gross)}</td><td><bdi>{percent.format(row.net)}</bdi></td>
          </tr>)}</tbody>
        </table>
      </div>
    </details>}
    {overview.paper_status === "unavailable" && <p className="mt-2 text-sm text-warning" role="status">{t("portfolio.comparison.unavailable")}</p>}
    <div className="mt-3 max-h-80 overflow-auto">
      <table className="w-full whitespace-nowrap text-sm tabular-nums [&_td]:py-2 [&_td]:pe-4 [&_th]:pe-4 [&_th]:py-2 [&_th]:font-normal [&_tr]:border-b">
        <thead className="sticky top-0 bg-card text-xs text-muted-foreground"><tr>
          <th className="text-start">{t("paper.label")}</th>
          <th className="text-start">{t("portfolio.comparison.asOf")}</th>
          <th className="text-end">{t("paper.nav")}</th>
          <th className="text-end">{t("paper.cash")}</th>
          <th className="text-end">{t("portfolio.comparison.exposure")}</th>
          <th className="text-end">{t("portfolio.comparison.gross")}</th>
        </tr></thead>
        <tbody>{overview.accounts.map((row, index) => {
          const money = new Intl.NumberFormat(i18n.language, { style: "currency", currency: row.currency, currencyDisplay: "code" });
          const risk = row.risk;
          const open = expanded === index;
          const partial = !!row.valuation_basis;
          const field = row.valuation_basis === "cash_excluded" ? "included_value" : "invested";
          const valueLabel = field === "included_value" ? t("portfolio.metrics.cashExcluded") : t("portfolio.holdings.colValue");
          const chartLabel = partial ? row.label + " · " + valueLabel : row.label;
          const points = (row.history ?? []).map(p => partial ? { at: p.at, nav: p[field] ?? null } : p);
          const latest = row.history?.[row.history.length - 1];
          const pendingFlow = row.environment === "shadow" && row.status === "pending"
            && latest?.nav === null && latest.at === row.as_of ? latest.flow : null;
          const hasChart = points.length > 1 && points.some(p => p.nav != null);
          const amount = partial ? row[field] : row.nav;
          const balance = amount == null ? "—" : money.format(amount);
          const balanceCell = hasChart ? <button type="button"
              aria-expanded={chart === index} aria-label={chartLabel + " · " + t("portfolio.history.title") + " · " + balance}
              onClick={() => showChart(chart === index ? null : index)}
              className="text-primary underline decoration-dotted underline-offset-4 hover:decoration-solid">
              {balance} <span aria-hidden>{chart === index ? "−" : "+"}</span>
            </button> : balance;
          return <Fragment key={row.paper_id ?? index}><tr>
            <td><span className="me-2 text-xs text-muted-foreground">{row.read_origin === "injected" ? t("portfolio.notices.injected") : environment[row.environment]}</span>
              {row.paper_id ? <a className="text-primary underline-offset-4 hover:underline" href={"/paper-trading?account=" + encodeURIComponent(row.paper_id)}>{row.label}</a> : row.label}
              {partial && <div className="text-xs">{valueLabel} · {balanceCell}</div>}
            </td>
            <td className="text-xs text-muted-foreground">
              {row.status !== "ok" && <div className={row.status === "error" ? "text-warning" : undefined}>
                {row.status === "pending" ? t("portfolio.comparison.pending") :
                  row.paper_id ? t("portfolio.comparison.invalidClose") :
                  row.failure_kind === "stale_fx" ? t("portfolio.history.fxGap") :
                  row.failure_kind === "configuration" ? t("portfolio.accounts.overlapExcluded") : t("portfolio.accounts.failed")}
              </div>}
              {row.as_of && (row.status === "ok" || row.paper_id || row.failure_kind === "stale_fx") && <bdi>
                {row.as_of.includes("T") ? new Date(row.as_of).toLocaleString(i18n.language) : row.as_of}
              </bdi>}
              {pendingFlow != null && <div>
                {t("portfolio.comparison.netTransfers")} <bdi>{money.format(pendingFlow)}</bdi>
              </div>}
            </td>
            <td className="text-end">{partial ? "—" : balanceCell}</td>
            <td className="text-end">{row.cash == null ? "—" : row.cash_breakdown ? <button type="button"
              aria-expanded={cashRow === index} aria-label={row.label + " · " + t("paper.cash") + " · " + money.format(row.cash)}
              onClick={() => showCash(cashRow === index ? null : index)}
              className="text-primary underline decoration-dotted underline-offset-4 hover:decoration-solid">
              {money.format(row.cash)} <span aria-hidden>{cashRow === index ? "−" : "+"}</span>
            </button> : money.format(row.cash)}</td>
            <td className="text-end">{row.exposure == null ? "—" : percent.format(row.exposure)}</td>
            <td className="text-end">
              {risk ? <button type="button" aria-expanded={open}
                aria-label={row.label + " · " + t("portfolio.comparison.gross") + " " + percent.format(risk.gross)}
                onClick={() => expand(open ? null : index)}
                className="rounded border border-primary/30 px-2 py-1 text-primary hover:bg-primary/5">
                {percent.format(risk.gross)} <span aria-hidden>{open ? "−" : "+"}</span>
              </button> : "—"}
            </td>
          </tr>
          {row.dividend_receivable && chart !== index && <tr>
            <td className="whitespace-normal pt-0" colSpan={6}>
              <DividendBalance data={row.dividend_receivable} base={row.currency} />
            </td>
          </tr>}
          {row.cash_breakdown && cashRow === index && <tr>
            <td className="whitespace-normal bg-muted/40 ps-4" colSpan={6}>
              <CashDetails data={row.cash_breakdown} base={row.currency} />
            </td>
          </tr>}
          {hasChart && chart === index && <tr>
            <td colSpan={6} className="whitespace-normal bg-muted/40 ps-4">
              <AccountHistory points={points} money={money} label={chartLabel} />
            </td>
          </tr>}
          {risk && open && <tr>
            <td colSpan={6} className="whitespace-normal bg-muted/40 ps-4">
              <dl className="grid grid-cols-2 gap-4 py-2 md:grid-cols-4 [&_dt]:text-xs [&_dt]:text-muted-foreground">
                <div><dt>{t("portfolio.comparison.sides")}</dt>
                  <dd>{percent.format(risk.long)} / {percent.format(risk.short)}</dd></div>
                <div><dt>{t("portfolio.comparison.largest")}</dt>
                  <dd className="break-all">{risk.largest ? risk.largest + " · " + percent.format(risk.largest_weight) : "—"}</dd></div>
                <div><dt>{t("portfolio.comparison.hhi")}</dt>
                  <dd>{risk.hhi == null ? "—" : risk.hhi.toLocaleString(i18n.language, { maximumFractionDigits: 4 })}</dd></div>
                <div><dt>{t("portfolio.comparison.currencyNet")}</dt>
                  <dd>{Object.keys(risk.currency_net).length === 0 ? "—" : Object.entries(risk.currency_net).map(([currency, weight]) =>
                    <div key={currency}>{currency} · {percent.format(weight)}</div>)}</dd></div>
              </dl>
            </td>
          </tr>}</Fragment>;
        })}</tbody>
      </table>
    </div>
    <p className="mt-3 text-xs leading-5 text-muted-foreground">{t("portfolio.comparison.riskNote")}</p>
    {overview.accounts.some(row => row.environment === "shadow") && <div className="mt-5 border-t pt-4">
      <h3 className="text-sm font-medium">{t("paper.real")} / {t("paper.shadow")}</h3>
      <p className="mt-1 text-xs text-muted-foreground">{t("paper.independent")}</p>
      {overview.accounts.filter(row => row.environment === "shadow").map(row => {
        const c = row.comparison;
        const message = !c ? t("portfolio.comparison.unavailable")
          : c.reason ? t(shadowWarning(c.reason, c.evidence_break), { date: c.evidence_break?.date ?? "" })
          : !c.through ? t("paper.waiting") : null;
        return <div key={row.paper_id} className="mt-3 rounded-lg border px-4 py-3 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <a className="font-medium text-primary hover:underline" href={"/paper-trading?account=" + encodeURIComponent(row.paper_id!)}>
              {row.label}
            </a>
            {c && <span className="text-xs text-muted-foreground">{c.anchor} → {c.through ?? "—"} {c.stopped && t("settings.channels.stopped")}</span>}
          </div>
          {c && <ShadowEvidence data={c} />}
          {c?.first_late_decision && <p className="text-warning">{c.first_late_decision} · {t("casebook.late_decision")}</p>}
          {c && c.real != null && c.paper != null && c.difference_pp != null && <>
            <dl className="mt-3 grid grid-cols-2 gap-3 tabular-nums md:grid-cols-3 [&_dt]:text-xs [&_dt]:text-muted-foreground">
              <div><dt>{t("paper.real")}</dt><dd>{shadowFigure(c.real, "return", i18n.language)}</dd></div>
              <div><dt>{t("paper.shadow")}</dt><dd>{shadowFigure(c.paper, "return", i18n.language)}</dd></div>
              <div><dt><span>{t("paper.gap")}</span> · <bdi dir="ltr">{t("paper.shadow")} − {t("paper.real")}</bdi></dt><dd>{shadowFigure(c.difference_pp, "pp", i18n.language)}</dd></div>
              {c.risk && <div><dt>{t("runDashboard.kpiMaxDrawdown")}</dt>
                <dd>{shadowFigure(c.risk.real.max_drawdown, "return", i18n.language)} / {shadowFigure(c.risk.paper.max_drawdown, "return", i18n.language)}</dd></div>}
            </dl>
          </>}
          {c && <ShadowPeriods data={c} />}
          {c && (c.difference_pp != null || c.real_periods) && <ExecutionComparison comparison={c} />}
          {message && <p className="mt-2 text-xs text-warning">{message}</p>}
        </div>;
      })}
    </div>}
  </section>;
}
