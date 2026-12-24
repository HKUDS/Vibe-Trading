import { useTranslation } from "react-i18next";

export function NoMatchingRecords({ onClear }: { onClear: () => void }) {
  const { t } = useTranslation();
  return <div className="flex flex-wrap items-center justify-center gap-3 py-6 text-sm">
    <span role="status" className="text-muted-foreground">{t("reports.noMatchingRecords")}</span>
    <button type="button" className="min-h-11 rounded-lg border px-3 hover:bg-muted" onClick={onClear}>
      {t("reports.clearFilters")}
    </button>
  </div>;
}
