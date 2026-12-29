import { JournalEvidence, journalLabel } from "./JournalEvidence";
import { ContributionTable } from "./ContributionTable";
import { AttributionError, SessionAttribution, type SessionPoint } from "./SessionAttribution";
import { ReturnPeriods, type ReturnPeriod } from "./ReturnPeriods";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { personalApi, request, type PersonalVersion } from "@/lib/api";
import { CombinedJournals } from "./CombinedJournals";
import { MiniEquityChart } from "@/components/charts/MiniEquityChart";

type Effects = { price: number; dividends: number; fees: number; net: number };
type Report = Effects & {
  currency: string; version: string; start: string; end: string; opening_close: string | null;
  converted_records?: Record<string, number>;
  opening: number; closing: number; cash_flow: number; asset_flow: number;
  twr: number | null; max_drawdown: number | null;
  positions: (Effects & { symbol: string })[];
  return_periods?: ReturnPeriod[];
  curve: SessionPoint[];
};
const input = "min-h-11 min-w-0 max-w-full rounded-md border bg-background px-2 py-1.5 text-base sm:min-h-0 sm:text-xs";
const lines = ["opening", "cash_flow", "asset_flow", "price", "dividends", "fees", "closing"] as const;

type Check = {
  matched: boolean;
  checked: number;
  daily?: { sessions: number; fields: string[]; mismatched_sessions: number; first_difference: string | null };
  differences: {field: string; journal: string; statement: string; difference: string}[];
};

type Translation = Omit<Report, "version" | "start" | "end" | "opening_close" | "positions"> & {
  fx_effect: number;
  cash_fx: number;
  positions: (Effects & { symbol: string; fx_effect: number })[];
  opening_rate: string;
  closing_rate: string;
};

function CurrencyCheck({ report }: { report: Report }) {
  const { t, i18n } = useTranslation();
  const [result, show] = useState<Translation>();
  const [busy, wait] = useState(false);
  const [failed, fail] = useState<string>();
  const rates = useRef<HTMLTextAreaElement>(null);
  const { version, start, end, currency, opening_close, curve } = report;
  const template = [currency, opening_close ?? "opening", ...curve.map(row => row.date)]
    .map(value => value + ",").join("\n");
  const amount = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const percent = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 2 });
  return <details className="rounded-lg border p-3 text-xs">
    <summary className="cursor-pointer font-semibold">{t("portfolio.attribution.translate")}</summary>
    <div className="mt-3 grid items-start gap-4 md:grid-cols-2">
      <form className="grid gap-3" onChange={() => { show(undefined); fail(undefined); }} onSubmit={async event => {
        event.preventDefault();
        const fx_csv = new FormData(event.currentTarget).get("rates");
        wait(true);
        fail(undefined);
        show(undefined);
        try {
          show(await request<Translation>("/api/portfolio/attribution/fx", {
            method: "POST", body: JSON.stringify({ version, start, end, fx_csv }),
          }));
        } catch (error) {
          const day = error instanceof Error
            ? /^journal_fx_invalid: expected (opening|\d{4}-\d{2}-\d{2}),/.exec(error.message)?.[1]
            : undefined;
          fail(day ?? "");
          const area = rates.current;
          if (day && area) {
            const row = day === (opening_close ?? "opening") ? 1 : 2 + curve.findIndex(point => point.date === day);
            const entries = area.value.split("\n");
            const offset = entries.slice(0, row).join("\n").length + 1;
            area.focus();
            area.setSelectionRange(offset, offset + (entries[row]?.length ?? 0));
          }
        }
        finally { wait(false); }
      }}>
        <label className="grid gap-2 leading-relaxed text-muted-foreground">
          {t("portfolio.attribution.rateHint", { currency })}
          <textarea ref={rates} name="rates" required maxLength={131072} rows={9} dir="ltr" spellCheck={false}
            defaultValue={template} readOnly={busy} className={input + " w-full font-mono text-foreground"} />
        </label>
        <button disabled={busy} className="justify-self-start rounded-md bg-primary px-3 py-1.5 text-primary-foreground">
          {busy ? "…" : t("portfolio.attribution.translate")}
        </button>
        {failed !== undefined && <p role="alert" className="text-warning">
          {t("portfolio.attribution.rateError")} {failed && <bdi>{failed}</bdi>}
        </p>}
      </form>
      <div className="space-y-3">
        <p className="leading-relaxed text-muted-foreground">{t("portfolio.attribution.fxMethod")}</p>
        {result && <div role="status" className="space-y-2">
          <p className="font-semibold"><bdi>{currency} → {result.currency} · {result.opening_rate} → {result.closing_rate}</bdi></p>
          <dl>{([...lines.slice(0, -1), "fx_effect", "closing", "net"] as const).map(key =>
            <div key={key} className="flex justify-between gap-2 border-b py-1.5 last:font-semibold">
              <dt>{key === "fx_effect" ? t("paper.fxEffect") : t(`portfolio.attribution.${key}`)}</dt>
              <dd><bdi>{amount.format(key === "fees" && result.fees ? -result.fees : result[key])}</bdi></dd>
            </div>)}</dl>
          <p>{t("portfolio.attribution.twr")} {result.twr == null ? "—" : percent.format(result.twr)} · {t("runDetail.maxDrawdown")} {result.max_drawdown == null ? "—" : percent.format(result.max_drawdown)}</p>
          <ReturnPeriods periods={result.return_periods} />
        </div>}
      </div>
    </div>
    {result && <SessionAttribution curve={result.curve} currency={result.currency} />}
    {result?.positions && result.cash_fx != null && <div className="mt-4 space-y-2">
      <p className="leading-relaxed text-muted-foreground">{t("portfolio.attribution.fxAllocation")}</p>
      <ContributionTable report={result} />
    </div>}
  </details>;
}

const statementLimit = 131072;

function StatementCheck({ report }: { report: Report }) {
  const { t } = useTranslation();
  const [result, show] = useState<Check>();
  const [busy, wait] = useState(false);
  const [failed, fail] = useState<string>();
  const area = useRef<HTMLTextAreaElement>(null);
  const [hasCredits, setHasCredits] = useState(false);
  const [hasFills, setHasFills] = useState(false);
  const [hasTrades, setHasTrades] = useState(false);
  const [hasDaily, setHasDaily] = useState(false);
  const [hasHoldings, setHasHoldings] = useState(false);

  const picker = useRef<HTMLInputElement>(null);
  const [fileText, setFileText] = useState<string>();
  const [fileError, setFileError] = useState(false);
  const [loadingFile, setLoadingFile] = useState(false);

  async function readStatement(file: File | undefined) {
    show(undefined);
    fail(undefined);
    setFileError(false);
    setFileText(undefined);
    if (!file) {
      if (picker.current) picker.current.value = "";
      return;
    }
    setLoadingFile(true);
    try {
      // Bound allocation before decoding. Count characters after newline normalization.
      if (file.size > 4 * statementLimit + 3) throw new Error();
      const text = new TextDecoder("utf-8", { fatal: true })
        .decode(await file.arrayBuffer()).replace(/\r\n?/g, "\n");
      if (!text.trim() || text.includes("\0") || text.length > statementLimit) throw new Error();
      setFileText(text);
    } catch {
      setFileError(true);
    } finally {
      setLoadingFile(false);
    }
  }

  const usingFile = loadingFile || fileError || fileText !== undefined;
  function updateRows(text: string) {
    setHasCredits(/^\s*credits\s*,/m.test(text));
    setHasFills(/^\s*fills\s*,/m.test(text));
    setHasTrades(/^\s*trades\s*,/m.test(text));
    setHasDaily(/^\s*daily\s*,/m.test(text));
    setHasHoldings(/^\s*(?:holdings|valued)\s*,/m.test(text));
  }

  function appendRows(kind: "daily" | "holdings" | "valued" | "trades" | "fills" | "credits") {
    const box = area.current;
    if (!box) return;
    const before = box.value.trimEnd() + "\n";
    const rows = report.curve.map(({ date }) => kind === "daily" ? `daily,${date},,` : `${kind},${date},`);
    const next = before + rows.join("\n") + "\n";
    show(undefined);
    if (next.length > box.maxLength) { fail(""); return; }
    box.value = next;
    updateRows(next);
    fail(undefined);
    box.focus();
    const offset = before.length + rows[0].length - (kind === "daily" ? 1 : 0);
    box.setSelectionRange(offset, offset);
  }

  function label(field: string) {
    const credit = /^daily\.(\d{4}-\d{2}-\d{2})\.credit\|([^|]+)\|([\d.]+)\|([\d.]+)$/.exec(field);
    if (credit) {
      return <><bdi>{credit[1]}</bdi> · <bdi>{credit[2]}</bdi>
        <br />{t("portfolio.attribution.dividends")} <bdi>{credit[3]}</bdi> · {t("paper.fee")} <bdi>{credit[4]}</bdi></>;
    }
    const fill = /^daily\.(\d{4}-\d{2}-\d{2})\.fill\|([^|]+)\|(buy|sell)\|(\d+)\|([\d.]+)\|([\d.]+)$/.exec(field);
    if (fill) {
      return <><bdi>{fill[1]}</bdi> · <bdi>{fill[2]}</bdi> · {fill[3] === "buy" ? t("paper.buy") : t("paper.sell")}
        <br />{t("portfolio.attribution.qty")} <bdi>{fill[4]}</bdi> · {t("paper.price")} <bdi>{fill[5]}</bdi> · {t("paper.fee")} <bdi>{fill[6]}</bdi></>;
    }
    const trade = /^daily\.(\d{4}-\d{2}-\d{2})\.(buy|sell)\.(qty|gross|fees)\.(.+)$/.exec(field);
    if (trade) {
      const side = trade[2] === "buy" ? t("paper.buy") : t("paper.sell");
      const metric = trade[3] === "gross" ? t("portfolio.attribution.tradeGross") :
        trade[3] === "qty" ? t("portfolio.attribution.qty") : t("portfolio.attribution.fees");
      return <><bdi>{trade[1]}</bdi> · <bdi>{trade[4]}</bdi> · {side} · {metric}</>;
    }
    const holding = /^daily\.(\d{4}-\d{2}-\d{2})\.(qty|market_value)\.(.+)$/.exec(field);
    if (holding) {
      const metric = holding[2] === "qty" ? t("portfolio.attribution.qty") : t("portfolio.attribution.market_value");
      return <><bdi>{holding[1]}</bdi> · <bdi>{holding[3]}</bdi> · {metric}</>;
    }
    const daily = /^daily\.(\d{4}-\d{2}-\d{2})\.(\w+)$/.exec(field);
    if (!daily) return <bdi>{field}</bdi>;
    return <><bdi>{daily[1]}</bdi> · {t(`portfolio.attribution.${daily[2]}`, { defaultValue: daily[2] })}</>;
  }
  const template = [
    `start,${report.start}`, `end,${report.end}`, `currency,${report.currency}`,
    "opening,", "cash_flow,", "asset_flow,", "dividends,", "fees,", "closing,", "closing_cash,", "positions,",
  ].join("\n") + "\n";
  return <details className="rounded-lg border p-3 text-xs">
    <summary className="cursor-pointer font-semibold">{t("portfolio.attribution.check")}</summary>
    <form className="mt-3 space-y-3" onChange={() => { show(undefined); fail(undefined); }} onSubmit={async event => {
      event.preventDefault();
      if (busy || loadingFile || fileError) return;
      const statement_csv = fileText ?? new FormData(event.currentTarget).get("statement");
      const { version, start, end } = report;
      wait(true);
      fail(undefined);
      show(undefined);
      try {
        show(await request<Check>("/api/portfolio/attribution/statement", {
          method: "POST", body: JSON.stringify({ version, start, end, statement_csv }),
        }));
      } catch (error) {
        const day = error instanceof Error
          ? /^statement_session_mismatch: (\d{4}-\d{2}-\d{2})$/.exec(error.message)?.[1] : undefined;
        fail(day ?? "");
      }
      finally { wait(false); }
    }}>
      <p className="leading-relaxed text-muted-foreground">{t("portfolio.attribution.instructions")}</p>
      <div className="flex flex-wrap items-center gap-2">
        <label className="grid min-w-0 max-w-full gap-1">
          {t("portfolio.attribution.statementFile")}
          <input ref={picker} type="file" accept=".csv,text/csv" disabled={busy || loadingFile} className={input}
            onChange={event => void readStatement(event.currentTarget.files?.[0])} />
        </label>
        {usingFile && <button type="button" disabled={busy || loadingFile}
          className="text-primary underline" onClick={() => void readStatement(undefined)}>
          {t("portfolio.attribution.manual")}
        </button>}
      </div>
      {fileError && <p role="alert" className="text-warning">{t("portfolio.attribution.fileError")}</p>}
      <div className="grid gap-3 sm:grid-cols-2">
        {usingFile && <textarea aria-label={t("portfolio.attribution.statement")} value={fileText ?? ""}
          readOnly rows={12} dir="ltr" spellCheck={false} className={input + " w-full font-mono"} />}
        <textarea ref={area} hidden={usingFile} disabled={usingFile} name="statement" onChange={e => updateRows(e.currentTarget.value)} required maxLength={statementLimit} rows={12} dir="ltr" spellCheck={false}
          aria-label={usingFile ? undefined : t("portfolio.attribution.statement")} defaultValue={template} readOnly={busy}
          className={input + " w-full font-mono"} />
        <dl className="space-y-1">
          {(["opening", "cash_flow", "asset_flow", "dividends", "fees", "closing", "closing_cash", "positions"] as const)
            .map(key => <div key={key} className="flex flex-wrap justify-between gap-1 border-b py-1">
              <dt><code>{key}</code></dt><dd>{t(`portfolio.attribution.${key}`)}</dd>
            </div>)}
        </dl>
      </div>
      <div className="space-y-1 text-muted-foreground">
        <p>{t("portfolio.attribution.dailyHint")}</p>
        <code dir="ltr" className="block break-all">daily,YYYY-MM-DD,closing,closing_cash[,cash_flow,asset_flow,dividends,fees]</code>
        <button type="button" disabled={busy || usingFile || hasDaily || !report.curve.length}
          className="font-medium text-primary underline underline-offset-2 disabled:opacity-50"
          onClick={() => appendRows("daily")}>{t("portfolio.attribution.addDaily", { days: report.curve.length })}</button>
      </div>
      <div className="space-y-1 text-muted-foreground">
        <p>{t("portfolio.attribution.holdingsHint")}</p>
        <code dir="ltr" className="block break-all">holdings,YYYY-MM-DD,1,AAPL.US,8</code>
        <button type="button" disabled={busy || usingFile || hasHoldings || !report.curve.length}
          className="font-medium text-primary underline underline-offset-2 disabled:opacity-50"
          onClick={() => appendRows("holdings")}>{t("portfolio.attribution.addHoldings", { days: report.curve.length })}</button>
        <p className="pt-2">{t("portfolio.attribution.valuedHint")}</p>
        <code dir="ltr" className="block break-all">valued,YYYY-MM-DD,1,AAPL.US,8,440.00</code>
        <button type="button" disabled={busy || usingFile || hasHoldings || !report.curve.length}
          className="font-medium text-primary underline underline-offset-2 disabled:opacity-50"
          onClick={() => appendRows("valued")}>{t("portfolio.attribution.addValued", { days: report.curve.length })}</button>
      </div>
      <div className="space-y-1 text-muted-foreground">
        <p>{t("portfolio.attribution.tradesHint")}</p>
        <code dir="ltr" className="block break-all">trades,YYYY-MM-DD,2,AAPL.US,buy,4,108.00,1.00,AAPL.US,sell,4,110.00,1.00</code>
        <button type="button" disabled={busy || usingFile || hasTrades || !report.curve.length}
          className="font-medium text-primary underline underline-offset-2 disabled:opacity-50"
          onClick={() => appendRows("trades")}>{t("portfolio.attribution.addTrades", { days: report.curve.length })}</button>
      </div>
      <div className="space-y-1 text-muted-foreground">
        <p>{t("portfolio.attribution.fillHint")}</p>
        <code dir="ltr" className="block break-all">fills,YYYY-MM-DD,2,AAPL.US,buy,1,27.25,0.50,AAPL.US,buy,3,27.50,0.50</code>
        <button type="button" disabled={busy || usingFile || hasFills || !report.curve.length}
          className="font-medium text-primary underline underline-offset-2 disabled:opacity-50"
          onClick={() => appendRows("fills")}>{t("portfolio.attribution.addFills", { days: report.curve.length })}</button>
      </div>
      <div className="space-y-1 text-muted-foreground">
        <p>{t("portfolio.attribution.creditHint")}</p>
        <code dir="ltr" className="block break-all">credits,YYYY-MM-DD,1,AAPL.US,12.00,1.00</code>
        <button type="button" disabled={busy || usingFile || hasCredits || !report.curve.length}
          className="font-medium text-primary underline underline-offset-2 disabled:opacity-50"
          onClick={() => appendRows("credits")}>{t("portfolio.attribution.addCredits", { days: report.curve.length })}</button>
      </div>
      <button className="rounded-md bg-primary px-3 py-1.5 text-primary-foreground" disabled={busy || fileError || loadingFile}>
        {busy || loadingFile ? "…" : t("portfolio.attribution.check")}
      </button>
    </form>
    {failed !== undefined && <p role="alert" className="mt-2 text-warning">
      {t("portfolio.attribution.invalid")} {t("portfolio.attribution.dailyError")} {failed && <bdi>{failed}</bdi>}
    </p>}
    {result && <div role="status" className="mt-3 max-h-96 max-w-full space-y-2 overflow-auto overscroll-x-contain">
      <p className={result.matched ? "font-medium" : "font-medium text-warning"}>
        {t(result.matched ? "portfolio.attribution.matched" : "portfolio.attribution.delta")} · {result.matched ? result.checked : result.differences.length + " / " + result.checked}
      </p>
      {result.daily && <p>
        {t("portfolio.attribution.dailyDiff", { days: result.daily.sessions, changed: result.daily.mismatched_sessions })}
        {result.daily.fields?.includes("qty") && <> · {t("portfolio.attribution.dailyHoldings")}</>}
        {result.daily.fields?.includes("market_value") && <> · {t("portfolio.attribution.market_value")}</>}
        {result.daily.fields?.includes("trade_groups") && <> · {t("portfolio.attribution.trade_groups")}</>}
        {result.daily.fields?.includes("fill_count") && <> · {t("portfolio.attribution.fill_count")}</>}
        {result.daily.fields?.includes("credit_count") && <> · {t("portfolio.attribution.credit_count")}</>}
        {result.daily.first_difference && <> · {t("portfolio.attribution.firstDiff")} <bdi>{result.daily.first_difference}</bdi></>}
      </p>}
      {!result.matched && <table className="w-full whitespace-nowrap text-end [&_th]:p-2 [&_td]:p-2 [&_tr]:border-b">
        <thead><tr><th /><th>{t("portfolio.attribution.title")}</th><th>{t("portfolio.attribution.statement")}</th><th>Δ</th></tr></thead>
        <tbody>{result.differences.map(row => <tr key={row.field}>
          <th scope="row" className="text-start">{label(row.field)}</th>
          <td><bdi>{row.journal}</bdi></td><td><bdi>{row.statement}</bdi></td><td><bdi>{row.difference}</bdi></td>
        </tr>)}</tbody>
      </table>}
    </div>}
  </details>;
}

function Period({ version }: { version: string }) {
  const { t, i18n } = useTranslation();
  const [query, setQuery] = useState("");
  const [report, setReport] = useState<Report>();
  const [error, setError] = useState<string>();
  const [range, setRange] = useState<string[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    setReport(undefined);
    setError(undefined);
    request<Report>(`/api/portfolio/attribution?version=${encodeURIComponent(version)}${query}`, { signal: controller.signal })
      .then(result => {
        if (controller.signal.aborted) return;
        if (result.version !== version) throw new Error();
        if (!query) setRange([result.start, result.end]);
        setReport(result);
      })
      .catch(err => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "");
      });
    return () => controller.abort();
  }, [query, version]);

  const format = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const percent = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 2 });
  return <div className="space-y-4 text-sm tabular-nums">
    {range.length > 0 && <form className="flex flex-wrap items-end gap-3" onSubmit={event => {
      event.preventDefault();
      const fields = new FormData(event.currentTarget);
      setQuery("&" + new URLSearchParams({ start: String(fields.get("start")), end: String(fields.get("end")) }));
    }}>
      {(["start", "end"] as const).map((field, i) => <label key={field} className="grid min-w-0 max-w-full gap-1 text-xs">
        {t(`reports.${field}Date`)}
        <input className={input} name={field} type="date" required defaultValue={range[i]} min={range[0]} max={range[1]} />
      </label>)}
      <button className="rounded-md bg-primary px-3 py-1.5 text-xs text-primary-foreground">{t("reports.refresh")}</button>
    </form>}
    {error !== undefined ? <p role="alert" className="text-warning"><AttributionError message={error} /></p> : !report ? "…" : <>
      <div className="grid items-start gap-6 lg:grid-cols-2">
        <div>
          <p className="text-xs text-muted-foreground">{t("portfolio.attribution.net")} · {report.currency} · {report.start} → {report.end}</p>
          {report.opening_close&&report.twr!=null&&<button type="button" className="text-primary underline" onClick={()=>window.dispatchEvent(new CustomEvent("portfolio-relative",{detail:{versions:[report.version],currency:report.currency,start:report.opening_close,end:report.end,total_return:report.twr}}))}>{t("portfolioReview.relative")}</button>}
          <div className="my-2 text-2xl font-semibold">{format.format(report.net)}</div>
          <p className="mb-3 text-xs">{t("portfolio.attribution.twr")} {report.twr == null ? "—" : percent.format(report.twr)} · {t("runDetail.maxDrawdown")} {report.max_drawdown == null ? "—" : percent.format(report.max_drawdown)}</p>
          {report.twr != null && <MiniEquityChart data={[{ time: report.opening_close ?? report.start, equity: 0 },
            ...report.curve.map(point => ({ time: point.date, equity: Number(point.twr) }))]} />}
          <p className="mt-3 text-xs leading-relaxed text-muted-foreground">{t("portfolio.attribution.note")}</p>
        </div>
        <dl>{lines.map(key => <div className="flex flex-wrap justify-between gap-2 border-b py-1.5 last:font-semibold" key={key}>
          <dt>{t(`portfolio.attribution.${key}`)}{key === "opening" && report.opening_close ? " · " + report.opening_close : ""}</dt>
          <dd>{format.format(key === "fees" && report.fees ? -report.fees : report[key])}</dd>
        </div>)}</dl>
      </div>
      {report.converted_records && <div className="flex flex-wrap items-center gap-3 text-xs">
        <span className="text-muted-foreground">{t("portfolio.attribution.convertedRows")}</span>
        {Object.entries(report.converted_records).map(([code, count]) =>
          <bdi key={code} className="rounded bg-muted px-2 py-1" dir="ltr">{code} → {report.currency} · {count}</bdi>)}
      </div>}
      <ReturnPeriods periods={report.return_periods} />
      <SessionAttribution key={report.start + report.end} curve={report.curve} currency={report.currency} />
      <CurrencyCheck key={"fx" + report.start + report.end} report={report} />
      <StatementCheck key={report.start + report.end} report={report} />
      <ContributionTable report={report} />
    </>}
  </div>;
}

export function JournalWarning({ rows }: { rows: PersonalVersion[] }) {
  const { t } = useTranslation();
  const failed = rows.filter(row => row.error);
  if (!failed.length) return null;
  return <div role="alert" className="space-y-1 rounded-lg border border-border bg-muted/50 p-3 text-sm">
    <p>{t("paper.journalUnavailable")}</p>
    {failed.map(row => <div key={row.version}>
      <bdi>{row.market.toUpperCase()} · {row.through}</bdi>
      <JournalEvidence row={row} />
    </div>)}
  </div>;
}

function JournalSelector({ currencies }: { currencies?: string[] }) {
  const { t } = useTranslation();
  const [rows, setRows] = useState<PersonalVersion[]>();
  const [version, setVersion] = useState("");
  const [error, setError] = useState(false);
  useEffect(() => {
    let active = true;
    personalApi.list().then(items => {
      if (active) { setRows(items); setVersion(items.find(item => !item.error)?.version ?? ""); }
    }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, []);
  if (error) return <p role="alert">{t("portfolio.attribution.error")}</p>;
  if (!rows) return <>…</>;
  const usable = rows.filter(row => !row.error);
  const current = usable.find(row => row.version === version);
  if (!usable.length) return <><JournalWarning rows={rows} /><a className="text-primary" href="/paper-trading?personal">{t("paper.learn")} →</a></>;
  return <>
    <JournalWarning rows={rows} />
    {usable.length > 1 && <CombinedJournals rows={usable} currencies={currencies} />}
    <select value={version} className={input} aria-label={t("paper.file")} onChange={event => setVersion(event.target.value)}>
      {usable.map((row, index) => <option key={row.version} value={row.version}>{journalLabel(row, index, t)}</option>)}
    </select>
    {current && <JournalEvidence row={current} />}
    <Period version={version} key={version} />
  </>;
}

export function JournalAttribution({ version, currencies }: { version?: string; currencies?: string[] }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return <details className="min-w-0 rounded-xl border bg-card p-4 [overflow-wrap:anywhere] sm:p-5 max-sm:[&_button]:min-h-11 max-sm:[&_summary]:min-h-11 max-sm:[&_summary]:py-2" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold">{t("portfolio.attribution.title")}</summary>
    {open && <div className="mt-4 space-y-4">{version ? <Period key={version} version={version} /> : <JournalSelector currencies={currencies} />}</div>}
  </details>;
}
