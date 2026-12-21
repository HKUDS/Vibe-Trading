import { useState } from "react";
import { useTranslation } from "react-i18next";

import type { DividendReceivable } from "@/lib/api";

export function CurrencyLegs({ legs, base }: {
  legs: (DividendReceivable["legs"][number] & { reserved_fx?: number })[];
  base: string;
}) {
  const { t, i18n } = useTranslation();
  const amount = (currency: string, value: number) =>
    new Intl.NumberFormat(i18n.language, { style: "currency", currency, currencyDisplay: "code",
      maximumFractionDigits: 8 }).format(value);
  const rate = new Intl.NumberFormat(i18n.language, { maximumSignificantDigits: 10 });
  return <ul className="space-y-2">{legs.map(leg =>
      <li key={leg.currency} className="flex flex-wrap items-baseline justify-between gap-2">
        <bdi dir="ltr" className="font-medium">{amount(leg.currency, leg.amount)}
          {leg.currency !== base && <> × {rate.format(leg.rate)} = {amount(base, leg.value)}</>}
        </bdi>
        {leg.reserved_fx != null && leg.reserved_fx > 0 && <span>
          {t("portfolio.comparison.fxReserved")} <bdi>{amount(leg.currency, leg.reserved_fx)}</bdi>
        </span>}
      </li>)}</ul>;
}

export function DividendBalance({ data, base }: { data: DividendReceivable; base: string }) {
  const { t, i18n } = useTranslation();
  const total = new Intl.NumberFormat(i18n.language, { style: "currency", currency: base, currencyDisplay: "code" });
  return <details className="space-y-2 rounded-md bg-muted/50 px-3 py-2 text-xs tabular-nums">
    <summary className="cursor-pointer font-medium">
      {t("paper.dividendOutstanding")} · <bdi>{total.format(data.total)}</bdi>
    </summary>
    {data.rate_date && <p className="text-muted-foreground">{t("paper.fxDates")} · <bdi>{data.rate_date}</bdi></p>}
    <CurrencyLegs legs={data.legs} base={base} />
  </details>;
}

export type BalancePoint = { dividend_receivable?: DividendReceivable; at: string; invalid?: boolean; closed?: string[]; nav: number | null; flow?: number; cash?: number; cash_by_currency?: Record<string, number> };

export function AccountHistory({ points, money, label, onSelect }: {
  points: BalancePoint[];
  money: Intl.NumberFormat;
  label: string;
  onSelect?: (at: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const [index, setIndex] = useState(points.length - 1);
  const select = (next: number) => {
    setIndex(next);
    onSelect?.(points[next].at);
  };
  const date = (at: string) => at.includes("T") ? new Date(at).toLocaleString(i18n.language) : at;
  if (!points.length) return <p role="status" className="py-3 text-sm text-muted-foreground">{t("portfolio.history.empty")}</p>;
  const selectedIndex = Math.min(Math.max(0, index),points.length - 1);
  const values = points.flatMap(point => point.nav == null ? [] : [point.nav]);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const x = (i: number) => (points.length > 1 ? i / (points.length - 1) : 0.5) * 600;
  const y = (nav: number) => low === high ? 50 : 94 - 88 * (nav - low) / (high - low);
  const path = points.map(({ nav }, i) =>
    nav == null ? "" : (points[i - 1]?.nav == null ? "M" : "L") + x(i) + " " + y(nav)
  ).join(" ");
  const active = points[selectedIndex];
  const balances = Object.entries(active.cash_by_currency ?? {}).map(([currency, amount]) =>
    new Intl.NumberFormat(i18n.language, { style: "currency", currency, currencyDisplay: "code",
      maximumFractionDigits: 8 }).format(amount));
  const cash = active.nav != null && active.cash != null && balances.length
    ? " · " + t("paper.cash") + " " + money.format(active.cash)
      + (balances.length === 1 && active.cash_by_currency?.[money.resolvedOptions().currency ?? ""] === active.cash
        ? "" : " (" + balances.join(" · ") + ")")
    : "";
  const caption = date(active.at) + " · " + (active.invalid ? t("portfolio.comparison.invalidClose") : active.nav == null ? "—" : money.format(active.nav))
    + (active.flow == null ? "" : " · " + t("portfolio.comparison.netTransfers") + " " + money.format(active.flow)) + cash
    + (active.closed?.length ? " · " + t("portfolio.attribution.closedMarkets", { markets: active.closed.join(", ").toUpperCase() }) : "");

  return <div className="space-y-2 py-3">
    <div className="flex flex-wrap justify-between gap-1 text-xs">
      <span className="font-medium">{label} · {t("portfolio.history.title")}</span>
      <output className="min-w-0 break-words tabular-nums">{caption}</output>
    </div>
    {active.dividend_receivable && <DividendBalance data={active.dividend_receivable}
      base={money.resolvedOptions().currency!} />}
    <div className="flex items-stretch gap-3" dir="ltr">
      <div className="max-w-[40%] break-all flex flex-col justify-between text-[11px] text-muted-foreground">
        <span>{values.length ? money.format(high) : "—"}</span>
        {high !== low && <span>{values.length ? money.format(low) : "—"}</span>}
      </div>
      <div className="min-w-0 flex-1">
        <svg viewBox="0 0 600 100" preserveAspectRatio="none" aria-hidden="true"
          className="h-28 w-full cursor-crosshair overflow-visible text-primary"
          onPointerMove={event => {
            const box = event.currentTarget.getBoundingClientRect();
            if (!box.width) return;
            const fraction = Math.min(1, Math.max(0, (event.clientX - box.left) / box.width));
            select(Math.round(fraction * (points.length - 1)));
          }}>
          <path d="M0 6H600 M0 50H600 M0 94H600" stroke="currentColor" strokeOpacity=".12" />
          <path d={path} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" />
          {points.map((point, i) => point.nav == null
            ? <path key={i} d={`M${x(i)} 0V100`} stroke="currentColor" strokeDasharray="3 4" opacity=".4" />
            : <circle key={i} cx={x(i)} cy={y(point.nav)} r={i === selectedIndex ? 4 : 2} fill="currentColor"
                className={point.flow ? "text-warning" : undefined} />)}
          <path d={`M${x(selectedIndex)} 0V100`} stroke="currentColor" opacity=".5" />
        </svg>
        <input type="range" disabled={points.length < 2} min={0} max={points.length - 1} value={selectedIndex}
          onChange={event => select(event.currentTarget.valueAsNumber)}
          aria-label={label + " · " + t("portfolio.history.title")} aria-valuetext={caption}
          className="block w-full accent-primary" />
        <div className="flex flex-wrap justify-between text-[11px] text-muted-foreground">
          <span>{date(points[0].at)}</span><span>{date(points[points.length - 1].at)}</span>
        </div>
      </div>
    </div>
    <p className="text-xs text-muted-foreground">{t("portfolio.comparison.historyNote")}</p>
  </div>;
}
