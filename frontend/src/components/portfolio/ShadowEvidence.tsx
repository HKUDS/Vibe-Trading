import { useTranslation } from "react-i18next";
import type { Comparison } from "@/lib/api";

export function ShadowEvidence({ data }: { data: Pick<Comparison, "opening_basis" | "segments" | "first_late_decision"> }) {
  const { t, i18n } = useTranslation();
  const checked = data.opening_basis === "portfolio_snapshot";
  const opening = data.segments?.[0];
  const capturedAt = checked && opening?.portfolio_captured_at;
  const captured = capturedAt ? new Date(capturedAt) : null;
  const label = checked ? t("paper.openingChecked") : data.opening_basis === "journal"
    ? t("paper.openingJournal") : t("paper.openingUnknown");
  return <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
    {data.first_late_decision && <span className="block text-warning">{data.first_late_decision} · {t("casebook.late_decision")}</span>}
    {label}
    {capturedAt && captured && <> · {Number.isFinite(captured.getTime())
      ? <time dateTime={capturedAt} title={capturedAt}><bdi>{captured.toLocaleString(i18n.language, { timeZoneName: "short" })}</bdi></time>
      : "—"}</>}
    {data.opening_basis && data.opening_basis !== "unknown" && opening?.opening_journal_version &&
      <> · <bdi dir="ltr" title={opening.opening_journal_version}>{opening.opening_journal_version.slice(0, 10)}</bdi></>}
    {" · "}{t("paper.activityJournal")}
  </p>;
}
