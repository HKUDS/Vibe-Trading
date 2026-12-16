import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { Comparison } from "@/lib/api";

export function ExecutionComparison({ comparison }: {
  comparison: Pick<Comparison, "deviations" | "executions" | "latest_gap"> & Partial<Pick<Comparison, "curve" | "through">> & {
    attribution?: NonNullable<Comparison["attribution"]> & {
      opening_gap?: number; position_change?: number; fx_effect?: number;
    };
  };
}) {
  const { t, i18n } = useTranslation();
  const money = new Intl.NumberFormat(i18n.language, {
    minimumFractionDigits: 2, maximumFractionDigits: 4, signDisplay: "exceptZero",
  });
  const [selected, select] = useState("");
  const { attribution: total, latest_gap, through } = comparison;
  const sessions = comparison.curve?.flatMap(point => point.session_gap ? [{ date: point.date, session_gap: point.session_gap }] : []).reverse()
    ?? (latest_gap && through ? [{ date: through, session_gap: latest_gap }] : []);
  const day = sessions.find(point => point.date === selected)?.session_gap;
  const { deviations, executions } = day ?? comparison;
  const attribution: typeof total = day && total ? { ...day, currency: total.currency } : total;
  const dividends = attribution?.dividends;
  const coverage = attribution?.execution_coverage;
  const turnover = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 4 });
  const percent = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 2 });
  if (!executions && !deviations && !attribution) return null;
  const components = attribution ? [
    [t("paper.openingGap"), attribution.opening_gap],
    [t("paper.feesSaved"), attribution.fees_saved],
    [t("paper.priceEffect", { groups: attribution.matched_sides ?? 0 }), attribution.price_effect],
    [t("paper.unmatchedCash"), attribution.unmatched_cash],
    [t("paper.closingPositions"), attribution.closing_positions],
    [t(day ? "paper.sessionPositions" : "paper.positionChange"), attribution.position_change],
    [t("paper.dividendEffect"), attribution.dividend_effect],
    [t("paper.fractionalCash"), attribution.fractional_cash],
    [t("paper.gapFx"), attribution.fx_effect],
    [t("paper.residual"), attribution.unexplained],
  ] as const : [];
  return (
    <div className="mt-3 space-y-1 text-xs text-muted-foreground">
      {attribution && <div className="mb-3 border-y py-2">
        {sessions.length > 0 && <label className="mb-3 flex flex-wrap items-center justify-between gap-2">
          {t("paper.sessionGap")}
          <select value={day ? selected : ""} dir="ltr" onChange={event => select(event.target.value)}
            className="max-w-full rounded-md border bg-background px-2 py-1.5 tabular-nums text-foreground">
            <option value="">{t("portfolio.attribution.fullPeriod")}</option>
            {sessions.map(point => <option value={point.date} key={point.date}>
              {point.date} · {money.format(point.session_gap.change)} {attribution.currency}
            </option>)}
          </select>
        </label>}
        {day && <p className="mb-1 flex flex-wrap justify-between gap-2 text-foreground">
          <span>{t("paper.sessionGap")} · {selected}</span>
          <bdi>{money.format(day.change)} {attribution.currency}</bdi>
        </p>}
        {attribution.gap != null && <p className="flex flex-wrap justify-between gap-2 font-semibold text-foreground">
          <span>{t("paper.equityGap")} · {t("paper.shadow")} − {t("paper.real")}</span>
          <bdi className="tabular-nums">{money.format(attribution.gap)} {attribution.currency}</bdi>
        </p>}
        <dl className="mt-2 space-y-1">
          {components.map(([label, amount]) => amount != null && (
            <div className="flex justify-between gap-3" key={label}>
              <dt>{label}</dt>
              <dd className="shrink-0 tabular-nums text-foreground"><bdi>{money.format(amount)} {attribution.currency}</bdi></dd>
            </div>
          ))}
        </dl>
        {coverage && <details className="mt-2 rounded-md bg-muted/50 px-2 py-1.5">
          <summary className="cursor-pointer font-medium text-foreground">{t("paper.executionCoverage")}</summary>
          <p className="mt-1">{t("paper.executionCoverageHint")}</p>
          <dl className="mt-2 space-y-1">
            {(["real", "paper"] as const).map(book => {
              const { matched, gross, ratio } = coverage[book];
              return <div className="flex flex-wrap justify-between gap-2" key={book}>
                <dt>{t(book === "real" ? "paper.real" : "paper.shadow")}</dt>
                <dd className="tabular-nums text-foreground">{ratio == null ? "—" : <bdi>
                  {turnover.format(matched)} / {turnover.format(gross)} {attribution.currency} · {percent.format(ratio)}
                </bdi>}</dd>
              </div>;
            })}
            {([[t("paper.buy"), coverage.buy_effect], [t("paper.sell"), coverage.sell_effect]] as const)
              .map(([label, amount]) => amount != null && <div className="flex justify-between gap-2" key={label}>
                <dt>{label}</dt>
                <dd className="tabular-nums text-foreground"><bdi>{money.format(amount)} {attribution.currency}</bdi></dd>
              </div>)}
          </dl>
        </details>}
        {dividends && <details className="mt-2 rounded-md bg-muted/50 px-2 py-1.5">
          <summary className="cursor-pointer font-medium text-foreground">{t("paper.dividendDetails")}</summary>
          <dl className="mt-2 space-y-1">
            {([
              [t("paper.dividendEarned"), dividends.earned],
              [t("paper.dividendJournal"), dividends.journal],
              [t("paper.dividendPaid"), dividends.paid],
              [t("paper.dividendOutstanding"), dividends.outstanding],
            ] as const).map(([label, amount]) => (
              <div className="flex flex-wrap justify-between gap-2" key={label}>
                <dt>{label}</dt>
                <dd className="tabular-nums text-foreground"><bdi>{money.format(amount)} {attribution.currency}</bdi></dd>
              </div>
            ))}
          </dl>
        </details>}
        {attribution.matched_sides === 0 && <p className="mt-2">{t("paper.noPriceMatch")}</p>}
        {attribution.unmatched_cash != null && <p className="mt-2">{t("paper.cashPositionNote")}</p>}
      </div>}
      {deviations && <p>
        {t("portfolio.comparison.entries")} · <bdi dir="ltr">{deviations.real_only} / {deviations.paper_only} / {deviations.same_day}</bdi>
      </p>}
      {executions && <>
        <p>{t("portfolio.comparison.fills")}</p>
        <dl className="flex flex-wrap gap-x-4 gap-y-1">
          {(["same_units", "different_units", "different_sides", "real_only", "paper_only"] as const).map(key => (
            <div className="flex gap-1" key={key}>
              <dt>{t(`portfolio.comparison.${key}`)}</dt>
              <dd className="font-medium tabular-nums text-foreground">{executions[key]}</dd>
            </div>
          ))}
        </dl>
      </>}
    </div>
  );
}
