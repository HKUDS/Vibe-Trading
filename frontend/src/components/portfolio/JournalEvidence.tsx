import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import type { PersonalVersion } from "@/lib/api";

export function journalLabel(row: PersonalVersion, index: number, t: TFunction) {
  const market = row.market === "cn_a" || row.market === "hk" || row.market === "us"
    ? t(`paper.${row.market}`) : row.market.toUpperCase();
  return [t("portfolio.attribution.recordLabel", { index: index + 1 }), market, row.through]
    .filter(Boolean).join(" · ");
}

export function JournalEvidence({ row }: { row: PersonalVersion }) {
  const { t } = useTranslation();
  return <details className="min-w-0 text-xs text-muted-foreground">
    <summary className="cursor-pointer py-2">{t("portfolio.attribution.sourceVersion")}</summary>
    <bdi dir="ltr" className="select-all break-all">{row.source_id} / {row.version}</bdi>
  </details>;
}
