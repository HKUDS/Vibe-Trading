import { useTranslation } from "react-i18next";
import type { Comparison } from "@/lib/api";

export function ShadowEvidence({ data }: { data: Pick<Comparison, "opening_basis" | "segments"> }) {
  const { t } = useTranslation();
  const checked = data.opening_basis === "portfolio_snapshot";
  const opening = data.segments?.[0];
  const label = checked ? t("paper.openingChecked") : data.opening_basis === "journal"
    ? t("paper.openingJournal") : t("paper.openingUnknown");
  return <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
    {label}
    {checked && opening?.portfolio_captured_at && <> · <bdi dir="ltr">{opening.portfolio_captured_at}</bdi></>}
    {data.opening_basis && data.opening_basis !== "unknown" && opening?.opening_journal_version &&
      <> · <bdi dir="ltr">{opening.opening_journal_version.slice(0, 10)}</bdi></>}
    {" · "}{t("paper.activityJournal")}
  </p>;
}
