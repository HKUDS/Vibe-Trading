import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Assign } from "./Evidence";
import { Grid3X3 } from "lucide-react";
import { formatBarTime, useBarTimeMode } from "@/lib/barTime";

const factors = [.8, .9, 1, 1.1, 1.2];

export function Scenarios({ symbol, close, date, currency, ask }: {
  symbol: string; close: number; date: string; currency: string | null; ask: (prompt: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const timeMode = useBarTimeMode();
  const [eps, earnings] = useState("");
  const [multiple, price] = useState("");
  const [cell, select] = useState([2, 2]);
  const format = new Intl.NumberFormat(i18n.language, { maximumSignificantDigits: 5 });
  const pct = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 1, signDisplay: "exceptZero" });
  const base = Number(eps) * Number(multiple);
  const valid = Number(eps) > 0 && Number(multiple) > 0 && close > 0 &&
    [Number(eps), Number(multiple), base, base / close].every(v => Number.isFinite(1.44 * v) && .64 * v > 0);
  const selectedEps = Number(eps) * factors[cell[0]];
  const selectedPE = Number(multiple) * factors[cell[1]];
  const implied = base * (factors[cell[0]] * factors[cell[1]]);
  const formula = "EPS " + format.format(selectedEps) + " × P/E " + format.format(selectedPE) + " ≈ " +
    format.format(implied) + " " + (currency ?? "") + " (" + pct.format(implied / close - 1) + ")";
  return <details className="group mb-4 rounded-xl border text-xs">
    <summary className="fold-summary flex cursor-pointer items-center gap-2 p-3 font-medium">
      <Grid3X3 size={15} aria-hidden/>{t("studio.scenarios")}
    </summary>
    <div className="space-y-3 p-3 pt-0">
      <p className="leading-relaxed text-muted-foreground">{t("studio.assumptions")}</p>
      <div className="grid grid-cols-2 gap-2" dir="ltr">
        {(["EPS", "P/E"] as const).map((name, index) => <label key={name} className="min-w-0">
          {name} {index === 0 && currency}
          <input type="number" min="0" step="any" inputMode="decimal" value={index ? multiple : eps}
            onChange={e => { (index ? price : earnings)(e.target.value); select([2, 2]); }}
            className="mt-1 min-h-11 w-full rounded-lg border bg-muted/30 p-2 text-sm tabular-nums"/>
        </label>)}
      </div>
      <p dir="ltr" className="tabular-nums">{symbol} · <time dateTime={date} title={date}>{formatBarTime(date,timeMode)}</time> · {format.format(close)} {currency}</p>
      {valid && <>
        <div className="overflow-auto"><table dir="ltr" className="min-w-[22rem] w-full table-fixed border-separate border-spacing-0.5 text-center text-[11px] tabular-nums">
          <thead><tr><th scope="col">EPS ↓ / P/E →</th>{factors.map(f => <th scope="col" key={f} className="pb-1 font-medium">{format.format(f * Number(multiple))}×</th>)}</tr></thead>
          <tbody>{factors.map((a, i) => <tr key={a}>
            <th scope="row" className="font-medium">{format.format(a * Number(eps))}</th>
            {factors.map((b, j) => {
              const value = base * (a * b);
              const delta = value / close - 1;
              return <td key={b}><button type="button" aria-pressed={cell[0] === i && cell[1] === j}
                aria-label={"EPS "+format.format(a*Number(eps))+" × P/E "+format.format(b*Number(multiple))+" ≈ "+format.format(value)+" "+(currency ?? "")+" ("+pct.format(delta)+")"}
                title={pct.format(delta)} className={"min-h-11 w-full rounded-md px-0.5 py-3 aria-pressed:ring-1 aria-pressed:ring-foreground " +
                  (delta > 0 ? "text-emerald-700 dark:text-emerald-400" : delta < 0 ? "text-rose-700 dark:text-rose-400" : "")}
                style={{ background: "color-mix(in srgb, currentColor " + (6 + Math.min(22, Math.abs(delta) * 55)) + "%, transparent)" }}
                onClick={() => select([i, j])}>{format.format(value)}</button></td>;
            })}
          </tr>)}</tbody>
        </table></div>
        <output dir="ltr" className="block tabular-nums">{formula}</output>
        <Assign fact={{ symbol, text: [t("studio.scenarios"), date, formula].join(" · ") }} />
        <button type="button" className="min-h-10 rounded-lg bg-foreground px-3 py-2 text-background" onClick={() => ask(
          [t("studio.scenarios"), symbol, date, formula, t("desk.bull") + " / " + t("desk.bear") + " · " + t("desk.evidence"),
            t("studio.cases")].join("\n"))}>{t("paper.askAgent")}</button>
      </>}
    </div>
  </details>;
}
