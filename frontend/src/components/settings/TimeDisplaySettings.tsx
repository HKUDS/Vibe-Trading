import { useTranslation } from "react-i18next";
import { Clock } from "lucide-react";
import { cn } from "@/lib/utils";
import { setBarTimeMode, useBarTimeMode, type BarTimeMode } from "@/lib/barTime";

const MODES: BarTimeMode[] = ["local", "exchange"];

/** Chooses whether intraday bar times show on the viewer's clock or the exchange's. */
export function TimeDisplaySettings() {
  const { t } = useTranslation();
  const mode = useBarTimeMode();
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;

  return (
    <section className="rounded-lg border bg-card p-5 shadow-sm">
      <div className="mb-3 flex items-center gap-2">
        <Clock className="h-4 w-4 text-primary" />
        <h2 className="text-base font-semibold">{t("settings.timeDisplay.title")}</h2>
      </div>
      <p className="mb-4 text-sm text-muted-foreground">{t("settings.timeDisplay.description")}</p>
      <div role="radiogroup" aria-label={t("settings.timeDisplay.title")} className="flex flex-wrap gap-2">
        {MODES.map((option) => (
          <button
            key={option}
            type="button"
            role="radio"
            aria-checked={mode === option}
            onClick={() => setBarTimeMode(option)}
            className={cn(
              "rounded-md border px-3 py-1.5 text-sm transition-colors",
              mode === option ? "border-primary bg-primary/10 text-primary" : "hover:bg-muted",
            )}
          >
            {option === "local"
              ? t("settings.timeDisplay.local", { zone })
              : t("settings.timeDisplay.exchange")}
          </button>
        ))}
      </div>
    </section>
  );
}
