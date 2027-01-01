import { useTranslation } from "react-i18next";

import type { ReturnPeriod } from "@/lib/api";
export type { ReturnPeriod } from "@/lib/api";

export function ReturnPeriods({ periods }: { periods?: ReturnPeriod[] }) {
  const { t, i18n } = useTranslation();
  if (!periods?.length) return null;
  const pct = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 2 });
  return <div role="region" tabIndex={0} aria-label={t("portfolio.attribution.twr")} className="max-h-60 overflow-auto text-xs">
    <table className="w-full whitespace-nowrap tabular-nums [&_td]:p-2 [&_th]:p-2 [&_tr]:border-b">
      <caption className="whitespace-normal py-2 text-start text-muted-foreground">{t("portfolio.attribution.gapNote")}</caption>
      <thead className="sticky top-0 bg-card text-end">
        <tr><th className="text-start">{t("reports.startDate")} – {t("reports.endDate")}</th>
          <th>{t("portfolio.attribution.twr")}</th><th>{t("runDetail.maxDrawdown")}</th></tr>
      </thead>
      <tbody className="text-end">{periods.map(row => <tr key={row.start}>
        <th className="text-start font-normal" scope="row"><bdi>{row.start}{row.start !== row.end && " – " + row.end}</bdi></th>
        {row.funded ? <><td>{pct.format(row.twr)}</td><td>{pct.format(row.max_drawdown)}</td></>
          : <td className="bg-muted text-muted-foreground" colSpan={2}>{t("portfolio.attribution.gap")}</td>}
      </tr>)}</tbody>
    </table>
  </div>;
}


export function ShadowPeriods({ data }: { data: { real_periods?: ReturnPeriod[]; paper_periods?: ReturnPeriod[] } }) {
  const { t } = useTranslation();
  if (!data.real_periods?.length && !data.paper_periods?.length) return null;
  return <div className="grid gap-4 md:grid-cols-2">
    {(["real", "paper"] as const).map(side => <div key={side} className="min-w-0">
      <h4 className="font-medium">{t(side === "real" ? "paper.real" : "paper.shadow")}</h4>
      <ReturnPeriods periods={data[`${side}_periods`]} />
    </div>)}
  </div>;
}
