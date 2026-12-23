import { ArrowLeftRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useState } from "react";
import type { CorrelationResponse } from "@/lib/api";

type AssetPair = [string, string];

function focusedPair({ labels, matrix }: CorrelationResponse, selected: AssetPair | null): AssetPair {
  if (selected && selected[0] !== selected[1] && selected.every(code => labels.includes(code))) return selected;
  let best = -1;
  let pair: AssetPair = [labels[0], labels[1]];
  for (let i = 0; i < labels.length; i++) {
    for (let j = i + 1; j < labels.length; j++) {
      const v = matrix[i]?.[j];
      if (v != null && Number.isFinite(v) && Math.abs(v) > best) {
        best = Math.abs(v);
        pair = [labels[i], labels[j]];
      }
    }
  }
  return pair;
}

export function CorrelationPeers({ result }: { result: CorrelationResponse }) {
  const [selected, choose] = useState<AssetPair | null>(null);
  const [a, b] = focusedPair(result, selected);
  const { t, i18n } = useTranslation();
  const { labels, matrix } = result;
  const row = matrix[labels.indexOf(a)] ?? [];
  const value = row[labels.indexOf(b)];
  const peers = labels.flatMap((label, index) => {
    const v = row[index];
    return label === a ? [] : [{ label, value: v != null && Number.isFinite(v) ? v : null }];
  }).sort((x, y) => (y.value == null ? -1 : Math.abs(y.value)) - (x.value == null ? -1 : Math.abs(x.value)));
  const number = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 4, maximumFractionDigits: 4 });
  const format = (v: number | null | undefined) => v != null && Number.isFinite(v) ? number.format(v) : "—";
  return <section className="min-w-0 rounded-lg border bg-card p-4">
    <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-semibold">
      <bdi className="break-all">{a}</bdi>
      <button type="button" aria-label={t("compare.swapRuns")} onClick={() => choose([b, a])}
        className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-md p-2 text-muted-foreground hover:bg-muted"><ArrowLeftRight className="size-4" /></button>
      <bdi className="break-all">{b}</bdi>
    </div>
    <div aria-live="polite" className="flex flex-wrap items-baseline gap-x-3 py-3">
      <strong className="text-[1.65rem] font-medium tracking-tight" dir="ltr">{format(value)}</strong>
      {value == null && <span className="text-xs text-muted-foreground">{t("charts.correlationUndefined")}</span>}
    </div>
    <div className="mb-4 flex gap-4 overflow-x-auto border-b [scrollbar-width:thin]" aria-label={t("correlation.assetCodes")} role="group">
      {labels.map(label => <button key={label} type="button" className="min-h-11 shrink-0 border-b-2 border-transparent py-2 text-[13px] text-muted-foreground hover:text-foreground aria-pressed:border-foreground aria-pressed:font-medium aria-pressed:text-foreground" aria-pressed={a === label}
        onClick={() => choose([label, label === b ? a : b])}><bdi>{label}</bdi></button>)}
    </div>
    <div dir="ltr" className="max-h-[23rem] overflow-y-auto p-1">
      <div className="grid grid-cols-[26%_minmax(0,1fr)_52%] items-center">
        <bdi className="relative z-10 break-all bg-background px-1 py-2 text-center text-[13px] font-medium">{a}</bdi>
        <svg className="w-full overflow-visible" style={{ height: peers.length * 44 }}
          viewBox={`0 0 100 ${peers.length * 44}`} preserveAspectRatio="none" aria-hidden>
          {peers.map(({ label, value: v }, i) => {
            if (v == null) return null;
            const y = i * 44 + 22;
            const mid = peers.length * 22;
            return <path key={label} d={`M0 ${mid} C45 ${mid} 55 ${y} 100 ${y}`}
              stroke={v < 0 ? "hsl(var(--primary))" : "currentColor"}
              opacity={label === b ? 1 : .8} strokeWidth={1 + 8 * Math.abs(v)}
              strokeDasharray={v < 0 ? "5 3" : undefined} vectorEffect="non-scaling-stroke" fill="none" />;
          })}
        </svg>
        <div>
          {peers.map(({ label, value: v }) => <button key={label} type="button" onClick={() => choose([a, label])}
            aria-pressed={b === label} aria-label={`${label} ${format(v)}`} title={label} className="flex h-11 w-full min-w-0 items-center justify-between gap-1 rounded-md px-2 text-[13px] hover:bg-muted aria-pressed:bg-muted aria-pressed:font-semibold">
            <bdi className="truncate">{label}</bdi>
            <bdi dir="ltr">{format(v)}</bdi>
          </button>)}
        </div>
      </div>
    </div>
    <p className="mt-3 text-xs leading-relaxed text-muted-foreground">{t("correlation.linkLegend")}</p>
  </section>;
}
