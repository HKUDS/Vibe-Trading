import { Assign } from "../research/Evidence";
import { Scenarios } from "../research/Scenarios";

import { useTranslation } from "react-i18next";
import { ArrowUpRight, Pin } from "lucide-react";
import type { Curve } from "./workspacePrices";

export type Selection = { index: number; anchor?: number };
export function WorkspaceChart({ curve, ask, selection, set }: {
  curve: Curve; ask: (text: string) => void; selection?: Selection; set: (value: Selection) => void;
}) {
  const { symbol, bars, adjustment } = curve;
  const { t, i18n } = useTranslation();
  const basis = [curve.basis, adjustment === "split_dividend" ? t("home.adjustedClose") : adjustment].filter(Boolean).join(" · ");
  const last = bars.length - 1;
  const { index, anchor } = selection ?? { index: last };
  const select = (next: number) => set({ index: next, anchor });
  const pin = (next?: number) => set({ index, anchor: next });
  const left = Math.min(anchor ?? index, index);
  const right = Math.max(anchor ?? index, index);
  const format = new Intl.NumberFormat(i18n.language, { maximumSignificantDigits: 7 });
  const min = Math.min(...bars.map(b => b.close));
  const span = Math.max(...bars.map(b => b.close)) - min;
  const x = (i: number) => last ? 400 * i / last : 200;
  const y = (v: number) => span ? 130 - 120 * (v - min) / span : 70;
  const points = bars.map((b, i) => x(i) + "," + y(b.close)).join(" ");
  const range = left !== right;
  const selected = range ? [bars[left], bars[right]] : [bars[index]];
  const change = bars[right].close / bars[left].close - 1;
  const evidence = [
    [t("toolProgress.closes"), basis].filter(Boolean).join(" · "),
    selected.map(b => b.trade_date + " · " + Number(b.close.toPrecision(7))).join(" → "),
  ].join("\n");
  const prompt = t(range ? "home.periodPrompt" : "home.researchSymbol", { symbol }) + "\n" + evidence;
  return <div className="space-y-2 tabular-nums">
    <div className="flex flex-wrap items-baseline justify-between gap-1">
      <bdi className="break-all text-sm font-semibold">{symbol}</bdi>
      <bdi className="break-all text-muted-foreground">{basis}</bdi>
    </div>
    <div dir="ltr" className="flex flex-wrap items-center gap-2">
      {selected.map(b => <div key={b.trade_date}>
        <span className="text-muted-foreground">{b.trade_date}</span>
        <strong className="ms-2 text-base">{format.format(b.close)}</strong>
      </div>)}
      {range && Number.isFinite(change) && <span className="ms-auto">{change.toLocaleString(i18n.language,
        { style: "percent", signDisplay: "exceptZero", maximumFractionDigits: 2 })}</span>}
    </div>
    <div dir="ltr">
      <svg viewBox="0 0 400 140" className="block w-full cursor-crosshair overflow-visible text-orange-700 dark:text-orange-400"
        aria-hidden="true" onClick={e => {
          const rect = e.currentTarget.getBoundingClientRect();
          if (rect.width) select(Math.max(0, Math.min(last, Math.round(last * (e.clientX - rect.left) / rect.width))));
        }}>
        {[10, 50, 90, 130].map(v => <path key={v} d={"M0 " + v + "h400"} className="stroke-border" strokeDasharray="3 4" />)}
        <polygon points={"0,140 " + points + " 400,140"} fill="currentColor" opacity=".07" />
        {range && <rect x={x(left)} width={x(right) - x(left)} height="140" fill="currentColor" opacity=".12" />}
        <polyline points={points} stroke="currentColor" strokeWidth="2" fill="none" strokeLinejoin="round" />
        {(range ? [left, right] : [index]).map(i => <g key={i}>
          <line x1={x(i)} x2={x(i)} y2="140" stroke="currentColor" strokeDasharray="3 3" />
          <circle cx={x(i)} cy={y(bars[i].close)} r="4" stroke="currentColor" strokeWidth="2" className="fill-card" />
        </g>)}
      </svg>
      {last > 0 && <input type="range" className="h-6 w-full accent-orange-700 dark:accent-orange-400" min={0} max={last} value={index}
        aria-label={t("toolProgress.closes")} aria-valuetext={bars[index].trade_date + " · " + bars[index].close}
        onChange={e => select(e.target.valueAsNumber)} />}
      <div className="flex justify-between text-muted-foreground"><span>{bars[0].trade_date}</span>{last > 0 && bars[last].trade_date}</div>
    </div>
    <div className="flex flex-wrap justify-between gap-2">
      {last > 0 && <button type="button" aria-pressed={anchor !== undefined}
        className="flex items-center gap-1 rounded-lg border px-2 py-2 hover:bg-muted aria-pressed:bg-primary/10"
        onClick={() => pin(anchor === undefined ? index : undefined)}>
        <Pin size={13} />{anchor === undefined ? t("home.pinPrice") : t("options.reset")}
      </button>}
      <button type="button" className="ms-auto flex items-center gap-1 rounded-lg bg-primary px-3 py-2 font-medium text-primary-foreground"
        onClick={() => ask(prompt)}>{t("paper.askAgent")}<ArrowUpRight size={14}/></button>
    </div>
    <Assign fact={{ symbol, text: evidence }}/>
    {curve.currency && !symbol.startsWith("^") && symbol !== "000300.SH" &&
      <Scenarios symbol={symbol} date={bars[right].trade_date} close={bars[right].close} currency={curve.currency} ask={ask}/>}
  </div>;
}
