import { useTranslation } from "react-i18next";
import type { ObservedPrices } from "@/types/agent";

export function LiveObservations({ series }: { series: ObservedPrices[] }) {
  const { t, i18n } = useTranslation();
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
  </div>;
}
