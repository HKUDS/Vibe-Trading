import { useTranslation } from "react-i18next";

export type Contributions = {
  currency: string;
  cash_fx?: number;
  positions: {
    market?: string; symbol: string; price: number; dividends: number;
    fees: number; fx_effect?: number; net: number;
  }[];
};

export function ContributionTable({ report, caption }: { report: Contributions; caption?: string }) {
  const { t, i18n } = useTranslation();
  const format = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const translated = report.cash_fx != null;
  return <div role="region" tabIndex={0} aria-label={caption ?? t("portfolio.attribution.net")} className="max-h-80 overflow-auto">
    <table className="w-full whitespace-nowrap text-xs [&_th]:text-end [&_th]:p-2 [&_td]:text-end [&_td]:p-2 [&_tr]:border-b">
      <caption className="pb-1 text-start font-semibold">{caption ?? t("portfolio.attribution.net")} · {report.currency}</caption>
      <thead className="sticky top-0 bg-card text-muted-foreground"><tr>
        <th>{t("runDetail.symbol")}</th>
        {(["price", "dividends", "fees"] as const).map(key => <th key={key}>{t(`portfolio.attribution.${key}`)}</th>)}
        {translated && <th>{t("paper.fxEffect")}</th>}
        <th>{t("portfolio.attribution.net")}</th>
      </tr></thead>
      <tbody>{report.positions.map(row => <tr key={JSON.stringify([row.market, row.symbol])}>
        <th scope="row" className="font-medium"><bdi>{row.market && row.market.toUpperCase() + " · "}{row.symbol}</bdi></th>
        <td>{format.format(row.price)}</td><td>{format.format(row.dividends)}</td>
        <td>{format.format(row.fees ? -row.fees : 0)}</td>
        {translated && <td>{row.fx_effect == null ? "—" : format.format(row.fx_effect)}</td>}
        <td className="font-semibold">{format.format(row.net)}</td>
      </tr>)}</tbody>
      {report.cash_fx != null && <tfoot><tr>
        <th scope="row" colSpan={4}>{t("portfolio.changes.cashFx")}</th>
        <td>{format.format(report.cash_fx)}</td>
        <td className="font-semibold">{format.format(report.cash_fx)}</td>
      </tr></tfoot>}
    </table>
  </div>;
}
