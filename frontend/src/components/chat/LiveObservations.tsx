import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { ObservedPrices } from "@/types/agent";

export function LiveObservations({ series }: { series: ObservedPrices[] }) {
  const { t, i18n } = useTranslation();
  const [inspect, setInspect] = useState(false);
  const dated = series.every(s => s.dates?.length === s.closes.length && s.dates[0] === s.start &&
    s.dates[s.dates.length - 1] === s.end && s.dates.every((day, i, dates) => (!i || day > dates[i - 1]) &&
      Number.isFinite(s.closes[i]) && s.closes[i] > 0));
  const price = new Intl.NumberFormat(i18n.language, { maximumSignificantDigits: 8 });
  return <div className="border-t px-3 py-2 text-xs tabular-nums">
    {series.map(({ symbol, source, currency, start, end, closes }) => {
      const min = Math.min(...closes);
      const span = Math.max(...closes) - min;
      const points = closes.map((v, i) =>
        `${160 * i / (closes.length - 1)},${span ? 30 - 28 * (v - min) / span : 16}`).join(" ");
      return <figure key={symbol} className="flex flex-wrap items-center gap-2 py-1">
        <figcaption className="min-w-0 break-words">
          <bdi>{symbol}</bdi> · {t("toolProgress.closes")} · <bdi>{source}</bdi>
          <div dir="ltr" className="text-muted-foreground">{start} → {end}</div>
        </figcaption>
        <svg aria-hidden="true" viewBox="0 0 160 32" className="h-8 w-40 max-w-full text-primary">
          <polyline fill="none" stroke="currentColor" strokeWidth="1.5" points={points} />
        </svg>
        <bdi dir="ltr">{price.format(closes[0])} → {price.format(closes[closes.length - 1])} {currency}</bdi>
      </figure>;
    })}
    {dated && series.length > 0 && <details onToggle={event => setInspect(event.currentTarget.open)}>
      <summary className="cursor-pointer py-2 font-medium">{t("toolProgress.closes")} · {t("compare.periodChange")}</summary>
      {inspect && <CloseWindow series={series} price={price} />}
    </details>}
  </div>;
}

// Compare recorded session dates only. Do not carry a close across a holiday.
function CloseWindow({ series, price }: { series: ObservedPrices[]; price: Intl.NumberFormat }) {
  const { t, i18n } = useTranslation();
  const [end, select] = useState<string>();
  const prices = series.map(s => new Map(s.dates!.map((date, i) => [date, s.closes[i]])));
  const dates = series[0].dates!.filter(day => prices.every(row => row.has(day)));
  if (dates.length < 2) return <p>{t("compare.noOverlap")}</p>;
  const selected = end ? dates.indexOf(end) : -1;
  const index = selected < 0 ? dates.length - 1 : selected;
  const percent = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 2, signDisplay: "exceptZero" });
  return <div className="space-y-2 rounded-md bg-muted/40 p-3">
    <label className="block">
      <bdi dir="ltr">{dates[0]} → {dates[index]}</bdi>
      <input type="range" className="block h-8 w-full accent-primary" min={0} max={dates.length - 1}
        aria-label={t("reports.endDate")} aria-valuetext={dates[index]} value={index}
        onChange={event => select(dates[event.target.valueAsNumber])} />
    </label>
    {series.map((s, i) => {
      const first = prices[i].get(dates[0])!;
      const last = prices[i].get(dates[index])!;
      const change = last / first - 1;
      return <div key={s.symbol} className="flex flex-wrap justify-between gap-2">
        <bdi className="font-medium">{s.symbol}</bdi>
        <bdi dir="ltr">{price.format(first)} → {price.format(last)} {s.currency}</bdi>
        <bdi dir="ltr">{Number.isFinite(change) ? percent.format(change) : "—"}</bdi>
      </div>;
    })}
  </div>;
}
