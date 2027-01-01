import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { request, type PortfolioHistoryPoint, type PortfolioSnapshot } from "@/lib/api";

const drivers = ["price", "fx", "inventory", "cash", "margin_equity", "residual"] as const;
type Effects = Record<Exclude<typeof drivers[number], "margin_equity">, number | null> & { margin_equity?: number };
type Change = Effects & {
  cash_scope?: "partial" | "excluded";
  status: "ok";
  opposing_instruments?: number;
  classification_conflicts?: string[];
  from_id: string;
  to_id: string;
  change: number;
  accounts?: Array<Effects & {
    account: string;
    unmatched_listings?: string[];
    cash_effects?: { fx: number; balance: number } | null;
    opening: number;
    closing: number;
    change: number;
  }>;
  contract_changes?: Array<{
    account: string;
    broker: string;
    instrument: string;
    symbol: string;
    opening_gross: number;
    closing_gross: number;
    opening_net: number;
    closing_net: number;
  }>;
  positions: Array<{
    account: string;
    instrument: string;
    market: string | null;
    currency: string;
    opening_quantity?: number;
    closing_quantity?: number;
    opposing_change?: boolean;
    quantity_change: number;
    price: number;
    fx: number;
    inventory: number;
    change: number;
  }>;
};
type Report = Change | { status: "unavailable"; reason?: string };

// The default USD endpoint predates selectable reporting currencies.
function normalizeReport(raw: unknown, currency: string): Report {
  if (!raw || typeof raw !== "object" || !("status" in raw)) return { status: "unavailable" };
  if (raw.status === "unavailable") return raw as Report;
  const unit = "reporting_currency" in raw ? raw.reporting_currency : "USD";
  if (unit !== currency || raw.status !== "ok") return { status: "unavailable" };
  if (currency !== "USD") return raw as Change;
  function stripUsd(value: unknown): unknown {
    if (Array.isArray(value)) return value.map(stripUsd);
    if (!value || typeof value !== "object") return value;
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k.replace(/_usd$/, ""), stripUsd(v)]));
  }
  return stripUsd(raw) as Change;
}

export function PortfolioChanges({ snapshot, history, currency }: { currency: string; snapshot: PortfolioSnapshot; history: PortfolioHistoryPoint[] }) {
  const { t, i18n } = useTranslation();
  const earlier = history.filter(row => row.complete && !row.fx_stale && Date.parse(row.created_at) < Date.parse(snapshot.created_at)).reverse();
  const [opposingOnly, setOpposingOnly] = useState(false);
  const [selected, select] = useState("");
  const baseline = earlier.find(row => row.id === selected) ?? earlier[0];
  const [response, setResponse] = useState<{ currency: string; report: Report }>();
  const report = response?.currency === currency ? response.report : undefined;
  const end = snapshot.snapshot_id;
  const start = baseline?.id;
  useEffect(() => {
    setOpposingOnly(false);
    setResponse(undefined);
    if (!snapshot.complete || !start) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ snapshot_id: end, baseline_id: start });
    if (currency !== "USD") params.set("currency", currency);
    request<unknown>(`/api/portfolio/changes?${params}`, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setResponse({ currency, report: normalizeReport(data, currency) }); })
      .catch(() => { if (!controller.signal.aborted) setResponse({ currency, report: { status: "unavailable" } }); });
    return () => controller.abort();
  }, [end, start, snapshot.complete, currency]);

  if (!snapshot.complete || !start) return null;
  const stamp = (value: string) => new Date(value).toLocaleString(i18n.language);
  const money = new Intl.NumberFormat(i18n.language, { style: "currency", currency, signDisplay: "exceptZero" });
  const balance = new Intl.NumberFormat(i18n.language, { style: "currency", currency });
  const accountName = (alias: string) => {
    const account = snapshot.accounts[Number(alias.split("_")[1]) - 1];
    return account?.label || account?.broker || alias;
  };
  const reason = report?.status === "unavailable" ? report.reason : undefined;
  const units = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 8, signDisplay: "exceptZero" });
  const data = report?.status === "ok" && report.from_id === start && report.to_id === end ? report : null;
  const effects = drivers.filter(key => key !== "margin_equity" || data?.margin_equity != null);
  const accountColumns = [
    "holdings.colBroker", "attribution.opening", "attribution.closing", "changes.title",
    ...effects.map(key => `changes.${key}_usd` as const),
  ] as const;
  const scale = data && Math.max(...effects.map(key => Math.abs(data[key] ?? 0))) || 1;
  return <section className="min-w-0 rounded-xl border bg-card p-4 [overflow-wrap:anywhere] sm:p-5 max-sm:[&_summary]:min-h-11 max-sm:[&_summary]:py-2">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="font-semibold">{t("portfolio.changes.title")} · {currency}</h2>
      <label className="flex max-w-full flex-wrap items-center gap-2 text-xs text-muted-foreground">
        {t("portfolio.changes.from")}
        <select className="min-h-11 min-w-0 max-w-full rounded-md border bg-background px-2 py-1.5 text-base text-foreground sm:min-h-0 sm:text-xs" value={start} onChange={event => select(event.target.value)}>
          {earlier.map(row => <option key={row.id} value={row.id}>{stamp(row.created_at)}</option>)}
        </select>
        <span>→ {stamp(snapshot.created_at)}</span>
      </label>
    </header>
    {data ? <>
      <div className="mt-4 grid gap-x-10 gap-y-4 lg:grid-cols-[1fr_2fr]">
        <div>
          <div className="text-2xl font-semibold tabular-nums">{money.format(data.change)}</div>
          <p className="mt-2 max-w-sm text-xs leading-relaxed text-muted-foreground">{t("portfolio.changes.note")}</p>
        </div>
        <dl className="grid min-w-0 grid-cols-[minmax(0,1fr)_1.5rem_minmax(0,1fr)] items-center gap-x-2 gap-y-2 text-sm sm:grid-cols-[auto_minmax(2rem,1fr)_auto] sm:gap-x-3">
          {effects.map(key => <div className="contents" key={key}>
            <dt>{key === "cash" && data.cash_scope === "partial"
              ? t("portfolio.changes.includedCash") : t(`portfolio.changes.${key}_usd`)}</dt>
            <dd className="relative h-4" aria-hidden="true" dir="ltr">
              <span className="absolute inset-y-0 left-1/2 border-l" />
              <span className={`absolute inset-y-1 rounded-sm ${(data[key] ?? 0) < 0 ? "right-1/2 bg-muted-foreground" : "left-1/2 bg-primary"}`}
                style={{ width: `${50 * Math.abs(data[key] ?? 0) / scale}%` }} />
            </dd>
            <dd className="text-end tabular-nums">{data[key] == null ? "—" : money.format(data[key])}</dd>
          </div>)}
        </dl>
      </div>
      {data.margin_equity != null && <p className="mt-3 text-xs leading-relaxed text-muted-foreground">
        {t("portfolio.changes.marginNote")}
      </p>}
      {!!data.contract_changes?.length && <details className="mt-4 border-t pt-3 text-sm">
        <summary className="cursor-pointer font-medium">{t("portfolio.changes.contractChanges")} · {currency} ({data.contract_changes.length})</summary>
        <div className="mt-2 max-h-80 overflow-auto">
          <table className="w-full whitespace-nowrap text-xs tabular-nums [&_td]:px-2 [&_td]:py-2 [&_th]:px-2 [&_th]:py-2">
            <thead className="sticky top-0 bg-card text-muted-foreground">
              <tr><th className="text-start">{t("portfolio.holdings.colBroker")}</th>
                <th className="text-start">{t("runDetail.symbol")}</th>
                <th className="text-end">{t("portfolio.changes.grossBridge")}</th>
                <th className="text-end">{t("portfolio.changes.netBridge")}</th></tr>
            </thead>
            <tbody>{data.contract_changes.map(row => <tr className="border-t text-end" key={JSON.stringify([row.account, row.instrument])}>
              <th scope="row" className="text-start font-medium">{accountName(row.account)}</th>
              <td className="text-start"><bdi>{row.symbol}{row.broker === "etoro" ? " · " + row.instrument : ""}</bdi></td>
              <td><bdi dir="ltr">{balance.format(row.opening_gross)} → {balance.format(row.closing_gross)}</bdi></td>
              <td><bdi dir="ltr">{money.format(row.opening_net)} → {money.format(row.closing_net)}</bdi></td>
            </tr>)}</tbody>
          </table>
        </div>
      </details>}
      {!!data.classification_conflicts?.length && <p role="note" className="mt-4 rounded-lg bg-muted px-3 py-2 text-sm leading-relaxed">
        {t("portfolio.changes.classificationConflict", { symbols: data.classification_conflicts.join(", ") })}
      </p>}
      {!!data.accounts?.length && <details className="mt-4 border-t pt-3 text-sm">
        <summary className="cursor-pointer font-medium">{t("portfolio.changes.byAccount")} ({data.accounts.length})</summary>
        <div className="mt-2 max-h-80 overflow-auto">
          <table className="w-full whitespace-nowrap text-end text-xs tabular-nums">
            <thead className="sticky top-0 bg-card text-muted-foreground">
              <tr>{accountColumns.map(key =>
                <th scope="col" key={key} className="px-2 py-2 text-end font-medium first:text-start">{t(`portfolio.${key}`)}</th>)}</tr>
            </thead>
            <tbody>{data.accounts.map(row => <tr className="border-t" key={row.account}>
              <th scope="row" className="sticky start-0 bg-card px-2 py-2 text-start font-medium">{accountName(row.account)}</th>
              <td className="px-2">{balance.format(row.opening)}</td>
              <td className="px-2">{balance.format(row.closing)}</td>
              <td className="px-2 font-semibold">{money.format(row.change)}</td>
              {effects.map(key => <td key={key} className="px-2 py-2">
                {row[key] == null ? "—" : money.format(row[key])}
                {key === "residual" && row.unmatched_listings?.length ? (
                  <bdi dir="ltr" className="mt-1 block text-muted-foreground">{row.unmatched_listings.join(", ")}</bdi>
                ) : null}
                {key === "cash" && row.cash_effects && <dl className="mt-1 grid grid-cols-[auto_auto] gap-x-3 text-muted-foreground">
                  <dt className="text-start">{t("portfolio.changes.cashFx")}</dt>
                  <dd>{money.format(row.cash_effects.fx)}</dd>
                  <dt className="text-start">{t("portfolio.changes.cashBalance")}</dt>
                  <dd>{money.format(row.cash_effects.balance)}</dd>
                </dl>}
              </td>)}
            </tr>)}</tbody>
          </table>
        </div>
      </details>}
      {data.positions.length > 0 && <details className="mt-4 border-t pt-3 text-sm">
        <summary className="cursor-pointer font-medium">{t("portfolio.changes.details")} ({data.positions.length})
          {!!data.opposing_instruments && <span className="ms-3 text-xs text-primary">
            {t("portfolio.changes.opposing")} ({data.opposing_instruments})
          </span>}
        </summary>
        {!!data.opposing_instruments && <label className="mt-3 flex items-center gap-2 text-xs">
          <input type="checkbox" checked={opposingOnly} onChange={event => setOpposingOnly(event.target.checked)} />
          {t("portfolio.changes.onlyOpposing")}
        </label>}
        <div className="mt-2 max-h-80 overflow-auto">
          <table className="w-full whitespace-nowrap text-end text-xs tabular-nums">
            <thead className="sticky top-0 bg-card text-muted-foreground">
              <tr>{(["holdings.colBroker", "holdings.colSymbol", "changes.units", "changes.quantity", "changes.price_usd", "changes.fx_usd", "changes.inventory_usd", "changes.title"] as const).map(key =>
                <th key={key} className="px-2 py-2 text-end font-medium first:text-start">{t(`portfolio.${key}`)}</th>)}</tr>
            </thead>
            <tbody>{data.positions.filter(row => !opposingOnly || row.opposing_change).map((row, index) => {
              return <tr className="border-t" key={index}>
                <td className="px-2 py-2 text-start">{accountName(row.account)}</td>
                <td className="px-2 text-end">{row.instrument} · {row.currency}</td>
                <td className="px-2 text-end"><bdi dir="ltr">
                  {row.opening_quantity == null || row.closing_quantity == null ? "—"
                    : `${units.format(row.opening_quantity)} → ${units.format(row.closing_quantity)}`}
                </bdi></td>
                <td className="px-2 text-end">
                  <bdi dir="ltr">{units.format(row.quantity_change)}</bdi>
                  {row.opposing_change && <span className="ms-2 font-medium text-primary" role="img"
                    aria-label={t("portfolio.changes.opposing")} title={t("portfolio.changes.opposing")}>⇅</span>}
                </td>
                {[row.price, row.fx, row.inventory, row.change].map((amount, i) =>
                  <td className="px-2 text-end" key={i}>{money.format(amount)}</td>)}
              </tr>;
            })}</tbody>
          </table>
        </div>
      </details>}
    </> : <p className="mt-3 text-sm text-muted-foreground" role="status">{report ? t(`portfolio.changes.${reason === "missing_fx" || reason === "stale_fx" ? reason : "unavailable"}`) : "…"}</p>}
  </section>;
}
