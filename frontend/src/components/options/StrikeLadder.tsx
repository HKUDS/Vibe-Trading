import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { OptionsChainData, OptionsContractRow } from "@/lib/options";

type Field = "volume" | "open_interest";

function matchStrikes(chain: OptionsChainData, showAll: boolean) {
  type Pair = { strike: number; calls?: OptionsContractRow; puts?: OptionsContractRow };
  if (!chain.calls.length || !chain.puts.length || chain.expiration == null) return [];
  const pairs = new Map<number, Pair>();
  for (const side of ["calls", "puts"] as const) {
    for (const contract of chain[side]) {
      if (!(contract.strike > 0) || !Number.isFinite(contract.strike) || contract.expiration !== chain.expiration) continue;
      const pair: Pair = pairs.get(contract.strike) ?? { strike: contract.strike };
      // Non-standard contracts can share a strike. Keep the full tables instead
      // of silently picking one of multiple contracts for this comparison.
      if (pair[side]) return [];
      pair[side] = contract;
      pairs.set(contract.strike, pair);
    }
  }
  const rows = [...pairs.values()];
  const atm = chain.atm_strike;
  if (!showAll && atm != null && Number.isFinite(atm) && atm > 0) {
    rows.sort((a, b) => Math.abs(a.strike - atm) - Math.abs(b.strike - atm));
    rows.splice(15);
  }
  return rows.sort((a, b) => a.strike - b.strike);
}

export function StrikeLadder({ data, showAll }: { data: OptionsChainData; showAll: boolean }) {
  const { t, i18n } = useTranslation();
  const [field, setField] = useState<Field>("open_interest");
  const [selected, select] = useState<number>();
  const rows = useMemo(() => matchStrikes(data, showAll), [data, showAll]);
  const active = rows.find(r => r.strike === selected) ?? rows.find(r => r.strike === data.atm_strike) ?? rows[0];
  const ladder = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const box = ladder.current;
    const button = box?.querySelector<HTMLButtonElement>('[aria-pressed="true"]');
    if (box && button) box.scrollTop += button.getBoundingClientRect().top - box.getBoundingClientRect().top
      - (box.clientHeight - button.offsetHeight) / 2;
  }, [rows]);
  if (!active) return null;
  const format = new Intl.NumberFormat(i18n?.language, { maximumFractionDigits: 4 });
  const fmt = (v: number | null | undefined) => v != null && Number.isFinite(v) ? format.format(v) : "—";
  const peak = rows.reduce((max, r) => Math.max(max, r.calls?.[field] ?? 0, r.puts?.[field] ?? 0), 0);
  const sides = ["calls", "puts"] as const;
  const bar = (value: number | null | undefined, call: boolean) => (
    <span className={'relative isolate px-2 py-1 ' + (call ? "text-right" : "text-left")}>
      {value != null && value > 0 && peak > 0 && <span aria-hidden className="absolute inset-y-0.5 -z-10 rounded-sm opacity-30 motion-safe:transition-[width]"
        style={{ width: value / peak * 100 + "%", [call ? "right" : "left"]: 0, background: call ? "var(--chart-compare-a)" : "var(--chart-compare-b)" }} />}
      {fmt(value)}
    </span>
  );
  return <div className="min-w-0 rounded-xl border text-xs tabular-nums">
    <div className="flex flex-wrap items-center justify-between gap-2 border-b p-3">
      <strong>{t("options.chain.strike")} · <bdi>{fmt(active.strike)}</bdi></strong>
      <div className="flex max-w-full rounded-lg bg-muted p-1">
        {(["open_interest", "volume"] as const).map(key =>
          <button type="button" key={key} aria-pressed={field === key} onClick={() => setField(key)}
            className="min-w-0 rounded-md px-3 py-1.5 [overflow-wrap:anywhere] [@media(pointer:coarse)]:min-h-11 aria-pressed:bg-background aria-pressed:shadow-sm">
            {t(key === "volume" ? "options.chain.volume" : "options.chain.openInterest")}
          </button>)}
      </div>
    </div>
    <div dir="ltr" className="grid grid-cols-2 divide-x" aria-live="polite">
      {sides.map(side => {
        const contract = active[side];
        return <div key={side} className="min-w-0 p-3">
          <strong dir="auto" style={{ color: side === "calls" ? "var(--chart-compare-a)" : "var(--chart-compare-b)" }}>{t(`options.chain.${side}`)}</strong>
          <p className="my-1 break-all font-mono text-[10px] text-muted-foreground">{contract?.contract_symbol ?? "—"}</p>
          <dl className="flex flex-wrap gap-x-2 gap-y-1">
            {(["bid", "ask", "iv"] as const).map(key => <div key={key}>
              <dt dir="auto" className="text-muted-foreground">{t(`options.chain.${key}`)}</dt>
              <dd className="font-medium">{key !== "iv" ? fmt(contract?.[key]) :
                contract?.implied_volatility != null ? fmt(100 * contract.implied_volatility) + "%" : "—"}</dd>
            </div>)}
          </dl>
          {contract?.bid != null && contract.ask != null && contract.bid > contract.ask &&
            <p dir="auto" className="mt-1 font-medium text-warning">{t("options.chain.crossed")}</p>}
        </div>;
      })}
    </div>
    <div ref={ladder} dir="ltr" className="max-h-72 overflow-y-auto border-t py-1" onKeyDown={e => {
      const keys = ["ArrowDown", "ArrowUp", "Home", "End"];
      if (!keys.includes(e.key)) return;
      e.preventDefault();
      const items = Array.from(e.currentTarget.querySelectorAll("button"));
      const index = items.indexOf(e.target as HTMLButtonElement);
      const next = e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : index + (e.key === "ArrowDown" ? 1 : -1);
      if (items[next]) {
        select(rows[next].strike);
        items[next].focus();
      }
    }}>
      {rows.map(pair => <button key={pair.strike} type="button" aria-pressed={pair === active}
        tabIndex={pair === active ? 0 : -1}
        aria-description={t(field === "volume" ? "options.chain.volume" : "options.chain.openInterest")}
        aria-label={t("options.chain.strike") + " " + fmt(pair.strike) + " · " + t("options.chain.calls") + " " + fmt(pair.calls?.[field]) + " · " + t("options.chain.puts") + " " + fmt(pair.puts?.[field])}
        onClick={() => select(pair.strike)}
        className="grid w-full grid-cols-[1fr_5rem_1fr] items-center py-0.5 [@media(pointer:coarse)]:min-h-11 hover:bg-muted/50 focus-visible:outline-offset-[-2px] aria-pressed:bg-muted">
        {bar(pair.calls?.[field], true)}
        <span className="text-center font-semibold">{fmt(pair.strike)}</span>
        {bar(pair.puts?.[field], false)}
      </button>)}
    </div>
  </div>;
}
