import { useState } from "react";
import { useTranslation } from "react-i18next";
import { AccountHistory } from "./AccountHistory";

export function AttributionError({ message }: { message: string }) {
  const { t } = useTranslation();
  const funding = /^journal_nonpositive_capital: (\d{4}-\d{2}-\d{2})$/.exec(message);
  if (funding) return <>
    {t("paper.unfundedActivity")} <bdi dir="ltr">{funding[1]}</bdi>
  </>;
  const conflict = /^journal_conflicting_(?:mark|split): ([a-z_]+) (\S+) (\d{4}-\d{2}-\d{2})$/.exec(message);
  if (conflict) return <>
    {message.startsWith("journal_conflicting_split:") ? t("portfolio.attribution.conflictingSplit") : t("portfolio.attribution.conflictingMark")}
    {" "}<bdi dir="ltr">{conflict[1].toUpperCase()} · {conflict[2]} · {conflict[3]}</bdi>
  </>;
  const close = /^journal_(missing|unexpected)_close: ([a-z_]+) (\d{4}-\d{2}-\d{2})$/.exec(message);
  if (close) return <>
    {t(close[1] === "missing" ? "portfolio.attribution.missingClose" : "portfolio.attribution.unexpectedClose")}
    {" "}<bdi dir="ltr">{close[2].toUpperCase()} · {close[3]}</bdi>
  </>;
  const hint = message.includes("journal_fx") ? "rateError"
    : message.includes("distinct_journal") || message.includes("common_closes") ? "combineHint" : "error";
  const date = message.match(/\d{4}-\d{2}-\d{2}(?:,[A-Z]{3})?/)?.[0];
  return <>{t(`portfolio.attribution.${hint}`)} {date && <bdi>{date}</bdi>}</>;
}

export type SessionPoint = {
  date: string; nav: number; flow: number; twr: number | null;
  opening?: number; cash_flow?: number; asset_flow?: number; net?: number;
  price?: number; dividends?: number; fees?: number; fx_effect?: number;
  opening_rate?: string; rate?: string;
};

export function SessionAmounts({ point, currency }: { point?: SessionPoint; currency: string }) {
  const { t, i18n } = useTranslation();
  if (point?.net == null) return null; // A combined opening mark has no day's activity.
  const money = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const fields = ["opening", "cash_flow", "asset_flow", "price", "dividends", "fees", "fx_effect", "net", "nav"] as const;
  return <div className="space-y-2 text-xs tabular-nums" aria-live="polite">
    <div className="flex flex-wrap items-center gap-2 font-medium">
      <bdi>{point.date} · {currency}</bdi>
      {point.rate && <bdi dir="ltr" className="text-muted-foreground">{point.opening_rate} → {point.rate}</bdi>}
    </div>
    <dl className="grid grid-cols-2 gap-x-5 gap-y-2 sm:grid-cols-3">
      {fields.map(key => {
        const value = point[key];
        if (value == null) return null;
        const label = key === "fx_effect" ? t("paper.fxEffect") : t(`portfolio.attribution.${key === "nav" ? "closing" : key}`);
        return <div className="border-t pt-1" key={key}>
          <dt className="text-muted-foreground">{label}</dt>
          <dd className={key === "net" || key === "nav" ? "font-semibold" : ""}>
            <bdi title={String(key === "fees" ? -value : value)}>{money.format(key === "fees" && value ? -value : value)}</bdi>
          </dd>
        </div>;
      })}
    </dl>
  </div>;
}

export function SessionAttribution({ curve, currency }: { curve: SessionPoint[]; currency: string }) {
  const { t, i18n } = useTranslation();
  const [selected, select] = useState("");
  if (!curve?.length || curve[0].net == null) return null;
  const point = curve.find(row => row.date === selected) ?? curve[curve.length - 1];
  const money = new Intl.NumberFormat(i18n.language, { style: "currency", currency });
  return <details className="rounded-lg border p-3 text-xs">
    <summary className="cursor-pointer font-semibold">{t("portfolio.attribution.inspectDay")} · {currency}</summary>
    {curve.length > 1 && <AccountHistory points={curve.map(row => ({ ...row, at: row.date }))}
      money={money} label={currency} onSelect={select} />}
    <div className="mt-2"><SessionAmounts point={point} currency={currency} /></div>
  </details>;
}
