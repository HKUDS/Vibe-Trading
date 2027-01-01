import { useTranslation } from "react-i18next";
import type { PortfolioConnectorCompatibility } from "@/lib/api";

const STYLE = {
  native: "bg-positive/10 text-positive",
  contract_tested: "bg-primary/10 text-primary",
  experimental: "bg-warning/10 text-warning",
} as const;

/** Explain how far a connector has been verified for portfolio aggregation. */
export function PortfolioCompatibilityBadge({
  compatibility,
}: {
  compatibility?: PortfolioConnectorCompatibility;
}) {
  const { t } = useTranslation();
  if (!compatibility) return null;
  const label = compatibility.level === "native"
    ? t("portfolio.compatibility.native")
    : compatibility.level === "contract_tested"
      ? t("portfolio.compatibility.contractTested")
      : t("portfolio.compatibility.experimental");
  const badge = `rounded-full px-2 py-1 text-xs ${STYLE[compatibility.level]}`;
  if (!compatibility.note) return <span className={badge}>{label}</span>;
  return (
    <details className="min-w-0 max-w-xs">
      <summary className={`w-fit cursor-pointer ${badge}`}>{label}</summary>
      <p dir="auto" className="mt-1 break-words text-xs text-muted-foreground">{compatibility.note}</p>
    </details>
  );
}
