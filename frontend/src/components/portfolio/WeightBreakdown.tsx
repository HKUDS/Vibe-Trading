import { useTranslation } from "react-i18next";

const keys = ["price", "fx", "inventory", "denominator"] as const;
type Effects = Record<typeof keys[number], number>;

function isBreakdown(value: unknown): value is Effects {
  return !!value && typeof value === "object" &&
    keys.every(key => Number.isFinite((value as Partial<Effects>)[key]));
}

// Older filed investigations also carry the signed percentage-point trigger.
export function WeightChange({ value }: { value: number }) {
  const { t, i18n } = useTranslation();
  const signed = (n: number) => n.toLocaleString(i18n.language, {
    maximumFractionDigits: 8, signDisplay: "exceptZero",
  });
  return <>
    <bdi className="font-medium tabular-nums">{signed(value)}</bdi>
    {" · "}{t("inbox.weightBasisPoints")} <bdi className="tabular-nums">{signed(value * 100)}</bdi>
  </>;
}

export function WeightBreakdown({ effects, observed }: { effects: unknown; observed?: unknown }) {
  const { t, i18n } = useTranslation();
  if (!isBreakdown(effects)) return null;
  const ranked = keys.slice().sort((a, b) => Math.abs(effects[b]) - Math.abs(effects[a]));
  const sum = keys.reduce((total, key) => total + effects[key], 0);
  const mismatch = typeof observed === "number" && Math.abs(sum - observed) > 1e-6;
  const signed = (value: number) => value.toLocaleString(i18n.language, {
    maximumFractionDigits: 8, signDisplay: "exceptZero",
  });
  const largest = Math.abs(effects[ranked[0]]);
  return (
    <div className="my-2 space-y-1 text-xs">
      <p className="font-medium">{t("portfolio.changes.effects")}</p>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {ranked.map(key => (
          <div key={key} className={Math.abs(effects[key]) === largest ? "font-semibold" : ""}>
            <dt className="text-muted-foreground">{t(key === "denominator"
              ? "portfolio.changes.denominator" : `portfolio.changes.${key}_usd`)}</dt>
            <dd className="tabular-nums"><bdi>{signed(effects[key])}</bdi></dd>
          </div>
        ))}
      </dl>
      <p className="flex justify-between border-t pt-1 font-semibold">
        {t("inbox.weightSum")} <bdi className="tabular-nums">{signed(sum)}</bdi>
      </p>
      {mismatch && <p role="alert" className="text-destructive">{t("inbox.weightMismatch")}</p>}
      <p className="text-muted-foreground">{t("inbox.weightCaution")}</p>
    </div>
  );
}
