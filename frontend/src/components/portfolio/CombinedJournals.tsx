import { JournalEvidence, journalLabel } from "./JournalEvidence";
import { AttributionError, SessionAmounts, type SessionPoint } from "./SessionAttribution";
import { ReturnPeriods, type ReturnPeriod } from "./ReturnPeriods";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { request, type PersonalVersion } from "@/lib/api";
import { ContributionTable, type Contributions } from "./ContributionTable";
import { AccountHistory } from "./AccountHistory";

const columns = ["net", "opening", "cash_flow", "asset_flow", "price", "dividends", "fees", "fx_effect", "closing"] as const;
type Totals = Record<typeof columns[number], number>;
type Allocation = Pick<Contributions, "positions" | "cash_fx">;
type Daily = Totals & Allocation & {
  date: string;
  accounts: (Totals & Partial<Allocation> & {
    version: string; market: string; native_currency: string;
    source_opening: string; source_close: string; native_opening: string; native_closing: string;
    opening_rate: string; closing_rate: string;
  })[];
};
type Combined = Totals & Allocation & {
  daily_detail?: Daily;
  status: "ok";
  accounts: (Totals & Partial<Allocation> & { version: string; market: string; native_currency: string })[];
  currency: string;
  twr: number | null;
  max_drawdown: number | null;
  return_periods?: ReturnPeriod[];
  curve: (SessionPoint & { closed: string[] })[];
};
const field = "rounded-md border bg-background px-2 py-1.5";

function CombinedResult({ report, inputs, labels }: { report: Combined; inputs: object; labels: Map<string, string> }) {
  const [version, choose] = useState("");
  const [date, select] = useState(report.curve[report.curve.length - 1].date);
  const [detail, show] = useState<Daily>();
  const [pending, wait] = useState(false);
  const [failed, fail] = useState<string>();
  const active = detail?.date === date ? detail : undefined;
  const period = active ?? report;
  const breakdown = period.accounts.find(row => row.version === version) ?? period;
  async function inspect() {
    wait(true);
    fail(undefined);
    try {
      const result = await request<Combined>("/api/portfolio/attribution/combine", {
        method: "POST", body: JSON.stringify({ ...inputs, detail_date: date }),
      });
      // This is a second calculation. Never attach new account rows to a
      // different curve, set of rates or full-period breakdown.
      const { daily_detail, ...recomputed } = result;
      if (daily_detail?.date === date && JSON.stringify(recomputed) === JSON.stringify(report)) {
        show(daily_detail);
      } else fail(date);
    } catch { fail(date); }
    finally { wait(false); }
  }
  const { t, i18n } = useTranslation();
  const money = new Intl.NumberFormat(i18n.language, { style: "currency", currency: report.currency });
  const amount = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const pct = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 2 });
  const native = (value: string) => <span title={value}>{amount.format(Number(value))}</span>;
  const cells = (row: Totals) => columns.map(key =>
    <td key={key}>{amount.format(key === "fees" && row.fees ? -row.fees : row[key])}</td>);
  return <div className="min-w-0 space-y-2 border-t pt-3">
    <div className="flex flex-wrap items-baseline gap-x-5 gap-y-1 tabular-nums">
      <strong className="text-base">{t("portfolio.attribution.net")} {money.format(report.net)}</strong>
      <span>{t("portfolio.attribution.twr")} {report.twr == null ? "—" : pct.format(report.twr)}</span>
      <span>{t("runDetail.maxDrawdown")} {report.max_drawdown == null ? "—" : pct.format(report.max_drawdown)}</span>
    </div>
    <p className="text-muted-foreground">{t("portfolio.attribution.anchorNote", {
      day: report.curve[0].date, value: money.format(report.opening),
    })}</p>
    <ReturnPeriods periods={report.return_periods} />
    <AccountHistory points={report.curve.map(point => ({ ...point, at: point.date }))}
      label={report.currency} money={money} onSelect={select} />
    <SessionAmounts point={report.curve.find(row => row.date === date)} currency={report.currency} />
    <div className="flex flex-wrap items-center gap-2">
      <button className={field} disabled={pending || date === report.curve[0].date}
        onClick={active ? () => show(undefined) : inspect}>
        {active ? t("portfolio.attribution.fullPeriod") : t("portfolio.attribution.inspectDay")} · {date}
        {pending && " …"}
      </button>
      {failed === date && <span role="alert">{t("portfolio.attribution.error")}</span>}
    </div>
    <div className="overflow-auto">
      <table className="w-full whitespace-nowrap text-end tabular-nums [&_th]:p-2 [&_td]:p-2 [&_tr]:border-b">
        <caption className="text-start font-semibold">{active ? active.date + " · " + money.format(active.net) : t("portfolio.attribution.fullPeriod")}</caption>
        <thead><tr><th>{t("runtime.account")} · {report.currency}</th>
          {columns.map(key => <th key={key}>{key === "fx_effect" ? t("paper.fxEffect") : t(`portfolio.attribution.${key}`)}</th>)}
        </tr></thead>
        <tbody>{(active ?? report).accounts.map(row => <tr key={row.version}>
          <th scope="row" title={row.version}><bdi>{labels.get(row.version) ?? row.version} · {row.market.toUpperCase()} · {row.native_currency}</bdi>
            {"source_close" in row && <div dir="ltr" className="text-start font-normal text-muted-foreground">
              <div>{row.source_opening} · {native(row.native_opening)} {row.native_currency} × {row.opening_rate}</div>
              <div>{row.source_close} · {native(row.native_closing)} {row.native_currency} × {row.closing_rate}</div>
            </div>}
          </th>
          {cells(row)}
        </tr>)}</tbody>
        <tfoot className="font-semibold"><tr><th>{report.currency}</th>{cells(active ?? report)}</tr></tfoot>
      </table>
    </div>
    {period.accounts.some(row => row.positions) && <label className="flex flex-wrap items-center gap-2">
      {t("runtime.account")}
      <select className={field} value={version} onChange={event => choose(event.target.value)}>
        <option value="">{t("portfolio.attribution.combine")} · {report.currency}</option>
        {period.accounts.map(row => <option key={row.version} value={row.version}>
          {labels.get(row.version) ?? row.version} · {row.market.toUpperCase()} · {row.native_currency}
        </option>)}
      </select>
      <bdi className="font-medium tabular-nums">{money.format(breakdown.net)}</bdi>
    </label>}
    {breakdown.positions && <ContributionTable
      report={{ currency: report.currency, positions: breakdown.positions, cash_fx: breakdown.cash_fx }}
      caption={t("portfolio.attribution.byInstrument") + " · " + (active?.date ?? t("portfolio.attribution.fullPeriod"))}
    />}
    <p className="text-muted-foreground">{t("portfolio.attribution.fxMethod")}</p>
  </div>;
}

export function CombinedJournals({ rows, currencies }: { rows: PersonalVersion[]; currencies?: string[] }) {
  const { t } = useTranslation();
  const [versions, select] = useState<string[]>([]);
  const [busy, wait] = useState(false);
  const [template, setTemplate] = useState("");
  const [error, fail] = useState("");
  const [report, show] = useState<{ data: Combined; inputs: object }>();
  const labels = new Map(rows.map((row, index) => [row.version, t("portfolio.attribution.recordLabel", { index: index + 1 })]));
  const sources = new Set(rows.filter(r => versions.includes(r.version)).map(r => r.source_id));
  return <details className="rounded-lg border p-3 text-xs">
    <summary className="cursor-pointer font-semibold">{t("portfolio.attribution.combine")}</summary>
    <form className="my-3 space-y-2" onChange={event => {
      if (event.target.getAttribute("name") !== "rates") setTemplate("");
      show(undefined);
      fail("");
    }} onSubmit={async event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      wait(true);
      fail("");
      show(undefined);
      try {
        const inputs = {
          versions, account_breakdown: true, currency: data.get("currency"), anchor: data.get("anchor") || undefined,
          through: data.get("through") || undefined, fx_csv: data.get("rates") ?? undefined,
        };
        const result = await request<Combined | { status: "rates_required"; template: string }>(
          "/api/portfolio/attribution/combine", { method: "POST", body: JSON.stringify(inputs) });
        if (result.status === "rates_required") setTemplate(result.template);
        else show({ data: result, inputs });
      } catch (err) {
        fail(err instanceof Error && err.message ? err.message : "error");
      } finally { wait(false); }
    }}>
      <fieldset className="grid min-w-0 gap-3" disabled={busy}>
        <legend className="mb-2 text-muted-foreground">{t("portfolio.attribution.combineHint")}</legend>
        <div className="grid max-h-44 gap-2 overflow-auto lg:grid-cols-2">
          {rows.map((row, index) => {
            const checked = versions.includes(row.version);
            return <div key={row.version} className="min-w-0">
              <label className="flex items-center gap-2 has-disabled:opacity-50">
                <input type="checkbox" checked={checked} disabled={!checked && (sources.has(row.source_id) || versions.length >= 20)}
                  onChange={() => select(checked ? versions.filter(v => v !== row.version) : [...versions, row.version])} />
                <bdi title={`${row.source_id} / ${row.version}`}>{journalLabel(row, index, t)}</bdi>
              </label>
              <JournalEvidence row={row} />
            </div>;
          })}
        </div>
        <div className="flex flex-wrap gap-3">
          <label className="grid gap-1">{t("portfolio.accounts.reportingCurrency")}
            <select name="currency" className={field} defaultValue="USD">
              {(currencies?.length ? currencies : ["USD"]).map(code => <option key={code}>{code}</option>)}
            </select>
          </label>
          <label className="grid gap-1">{t("reports.startDate")}<input name="anchor" type="date" className={field} /></label>
          <label className="grid gap-1">{t("reports.endDate")}<input name="through" type="date" className={field} /></label>
        </div>
        {template && <label className="grid gap-2">{t("portfolio.attribution.combineRates")}
          <textarea dir="ltr" name="rates" defaultValue={template} rows={6} maxLength={131072}
            className={field + " w-full font-mono"} required />
        </label>}
        <button disabled={versions.length < 2} className="w-fit rounded-md bg-primary px-3 py-2 text-primary-foreground disabled:opacity-50">
          {busy ? "…" : t("portfolio.attribution.combine")}
        </button>
      </fieldset>
      {error && <p role="alert" className="text-warning"><AttributionError message={error} /></p>}
    </form>
    {report && <CombinedResult labels={labels} report={report.data} inputs={report.inputs} />}
  </details>;
}
