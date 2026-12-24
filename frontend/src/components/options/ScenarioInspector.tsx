import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { ScenarioGrid } from "@/lib/options";

/** Read original grid cells, including prices skipped by the heatmap. */
export function ScenarioInspector({ grid }: { grid: ScenarioGrid }) {
  const { t, i18n } = useTranslation();
  const { spot, iv_values: iv, pnl, delta_to_baseline: delta } = grid;
  const [price, setPrice] = useState<number>();
  const [vol, setVol] = useState<number>();
  if (!spot.length || !iv.length || !pnl.length) return null;
  function index(axis: number[], selected?: number) {
    const found = selected == null ? -1 : axis.indexOf(selected);
    return found < 0 ? Math.floor(axis.length / 2) : found;
  }
  const col = index(spot, price), row = index(iv, vol);
  const number = (value?: number, style: "decimal" | "percent" = "decimal") =>
    value != null && Number.isFinite(value)
      ? value.toLocaleString(i18n.language, { style, maximumSignificantDigits: 10 }) : "—";
  return <div className="grid gap-3 rounded-lg bg-muted/40 p-3 text-sm tabular-nums sm:grid-cols-2">
    {[
      { axis: spot, pos: col, set: setPrice, name: t("options.scenario.spotAxis"), text: number(spot[col]) },
      { axis: iv, pos: row, set: setVol, name: t("options.scenario.ivAxis"), text: number(iv[row], "percent") },
    ].map(({ axis, pos, set, name, text }) => <label key={name} className="min-w-0">
      {name} · <bdi>{text}</bdi>
      <input type="range" className="block h-8 w-full accent-primary" aria-label={name} aria-valuetext={text}
        min={0} max={axis.length - 1} value={pos} disabled={axis.length === 1}
        onChange={event => set(axis[event.target.valueAsNumber])} />
    </label>)}
    <output className="flex flex-wrap gap-x-5 font-medium sm:col-span-2">
      <span>{t("options.scenario.pnl")} · <bdi>{number(pnl[row]?.[col])}</bdi></span>
      {delta && <span>{t("options.comparison.deltaGrid")} · <bdi>{number(delta[row]?.[col])}</bdi></span>}
    </output>
  </div>;
}
