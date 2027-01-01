import { useSurfaceDrag, viewAngle } from "./useSurfaceDrag";
import { PayoffSlice } from "./PayoffSlice";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { RotateCcw } from "lucide-react";
import { api } from "@/lib/api";
import type { OptionsPayoffRequest, TimeSurface } from "@/lib/options";

export function TimePayoff({ request }: { request: OptionsPayoffRequest }) {
  const { t } = useTranslation();
  const [result, show] = useState<TimeSurface>();
  const [failed, fail] = useState(false);
  const [retry, attempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    fail(false);
    // Skip effects cleaned up in the same commit before dispatching a calculation.
    Promise.resolve().then(() => controller.signal.aborted
      ? undefined
      : api.optionsTimeSurface(request, controller.signal)
    ).then(data => {
      if (controller.signal.aborted || !data) return;
      if (!data.days.length || data.spots.length < 2 || !data.strategies.length ||
        data.days.some((day, i) => !Number.isFinite(day) || day < 0 || (i > 0 && day >= data.days[i-1])) ||
        data.spots.some((spot, i) => !Number.isFinite(spot) || (i > 0 && spot <= data.spots[i-1])) ||
        data.strategies.some(s => s.pnl.length !== data.days.length || s.pnl.some(r => r.length !== data.spots.length)) ||
        data.strategies.some(s => data.days.some((_, y) => data.spots.some((_, x) =>
          !Number.isFinite(s.pnl[y]?.[x]) || !s.greeks[y]?.[x] ||
          !(["delta","gamma","theta","vega","rho"] as const).every(k => Number.isFinite(s.greeks[y][x][k])))))) throw Error();
      show(data);
    }).catch(() => { if (!controller.signal.aborted) fail(true); });
    return () => controller.abort();
  }, [request, retry]);
  return <section>
    <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{t("options.timeBasis")}</p>
    {failed ? <div role="alert" className="mt-4 text-sm">{t("options.errorGeneric")}
      <button className="ms-3 min-h-11 rounded-lg border px-3 py-2" onClick={() => attempt(n => n + 1)}>{t("runtime.retry")}</button></div>
      : result ? <Lattice data={result} entry={request.entry_spot}/>
        : <div role="status" className="mt-3 grid h-60 place-items-center rounded-xl bg-muted/40 text-sm motion-safe:animate-pulse">{t("options.builder.analyzing")}</div>}
  </section>;
}

function Lattice({ data, entry }: { data: TimeSurface; entry: number }) {
  const { t, i18n } = useTranslation();
  const { days, spots, strategies } = data;
  const [saved, save] = useState({ spot: entry, days: days[0], strategy: "", angle: 29 });
  const nearest = (values: number[], target: number) => values.reduce((best, v, i) =>
    Math.abs(v-target) < Math.abs(values[best]-target) ? i : best, 0);
  const row = nearest(days, saved.days);
  const col = nearest(spots, saved.spot);
  const index = Math.max(0, strategies.findIndex(s => s.label === saved.strategy));
  const angle = saved.angle;
  const setRow = (i: number) => save(prev => ({ ...prev, days: days[i] }));
  const setCol = (i: number) => save(prev => ({ ...prev, spot: spots[i] }));
  const choose = (i: number) => save(prev => ({ ...prev, strategy: strategies[i].label }));
  const rotate = (angle: number) => save(prev => ({ ...prev, angle }));
  const { pnl, greeks } = strategies[index];
  const number = new Intl.NumberFormat(i18n.language, { maximumSignificantDigits: 6 });
  const amount = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 2, signDisplay: "exceptZero" });
  const { grid, faces, zero } = useMemo(() => {
    const min = Math.min(0, ...pnl.flat()), max = Math.max(0, ...pnl.flat());
    const height = (value: number) => (value - min) / (max - min || 1) * 148;
    const cos = Math.cos(angle * Math.PI / 180), sin = Math.sin(angle * Math.PI / 180);
    const grid = days.map((d, j) => spots.map((s, i) => {
      const x = ((s - spots[0]) / (spots[spots.length - 1] - spots[0]) - .5) * 410;
      const y = days[0] ? (d / days[0] - .5) * 230 : 0;
      const depth = y * cos - x * sin;
      const baseline = 245 - depth * .36 - height(0);
      return { i, j, depth, x: 270 + x * cos + y * sin, y: baseline + height(0) - height(pnl[j][i]), baseline };
    }));
    const zero = [grid[0][0], grid[0][spots.length-1], grid[days.length-1][spots.length-1], grid[days.length-1][0]]
      .map(p => [p.x, p.baseline].join()).join(" ");
    const faces = grid.slice(1).flatMap((line,j) => line.slice(1).map((p,i) => {
      const corners = [grid[j][i],grid[j][i+1],p,line[i]];
      const avg = corners.reduce((sum, v) => sum + pnl[v.j][v.i], 0) / 4;
      return { key: i + "-" + j, depth: p.depth, points: corners.map(v => [v.x, v.y].join()).join(" "),
        hue: avg > 0 ? "text-success" : avg < 0 ? "text-danger" : "text-muted-foreground",
        intensity: 24 + 70 * Math.abs(avg) / (Math.max(max,-min) || 1) };
    })).sort((a,b) => b.depth - a.depth);
    return { grid, faces, zero };
  }, [angle, days, pnl, spots]);
  const drag = useSurfaceDrag(angle, rotate, grid.flat(), p =>
    save(prev => ({ ...prev, days: days[p.j], spot: spots[p.i] })));
  const point = grid[row][col];
  const column = grid.map(line => [line[col].x, line[col].y].join()).join(" ");
  const slice = grid[row].map(p => [p.x,p.y].join()).join(" ");
  const surfaceFaces = useMemo(() => faces.map(f => <polygon key={f.key} points={f.points} className={f.hue}
    fill={`color-mix(in srgb, currentColor ${f.intensity}%, hsl(var(--card)))`}
    stroke="currentColor" strokeWidth=".7" strokeOpacity=".55"/>), [faces]);
  return <div className="mt-3 grid min-w-0 items-center gap-4 tabular-nums lg:grid-cols-[minmax(0,1.45fr)_minmax(17rem,1fr)]">
    <div className="min-w-0 rounded-xl border bg-muted/20 p-3">
      <div className="flex flex-wrap justify-between gap-2 text-xs">
        <bdi>{t("options.scenario.spotAxis")} · {number.format(spots[col])}</bdi>
        <bdi>{t("options.builder.expiryDays")} · {number.format(days[row])}</bdi>
        <strong className={pnl[row][col] > 0 ? "text-success" : pnl[row][col] < 0 ? "text-danger" : ""}>{t("options.payoff.pnl")} {amount.format(pnl[row][col])}</strong>
      </div>
      <svg viewBox="0 0 540 344" role="img" aria-label={t("options.timePayoff")}
        className="mx-auto w-full max-w-[42rem] cursor-grab touch-pan-y select-none active:cursor-grabbing"
        {...drag}>
        <polygon points={zero} stroke="currentColor" strokeDasharray="4 4" fill="currentColor" fillOpacity=".04" strokeOpacity=".4"/>
        {surfaceFaces}
        <polyline points={column} fill="none" stroke="currentColor" strokeDasharray="4 4" strokeWidth="1.8"/>
        <polyline points={slice} fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinejoin="round"/>
        <line x1={point.x} y1={point.y} x2={point.x} y2={point.baseline} stroke="currentColor" strokeDasharray="3 2"/>
        <circle cx={point.x} cy={point.y} r={6} fill="hsl(var(--card))" stroke="currentColor" strokeWidth="3"/>
      </svg>
      <div className="flex flex-wrap justify-between gap-2 text-xs text-muted-foreground">
        <span>{t("options.builder.expiryDays")} <bdi dir="ltr">0 ↗ {number.format(days[0])}</bdi></span>
        <span>{t("options.scenario.spotAxis")} <bdi dir="ltr">{number.format(spots[0])} ↘ {number.format(spots[spots.length-1])}</bdi></span>
      </div>
    </div>
    <div className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center gap-1.5 text-xs">
        <button type="button" className="inline-flex items-center gap-1.5 rounded-lg border px-2 py-2 hover:bg-muted [@media(pointer:coarse)]:min-h-11"
          onClick={() => save(prev => ({ ...prev, spot: entry, days: days[0], angle: 29 }))}>
          <RotateCcw size={14} aria-hidden/>{t("options.reset")}
        </button>
        {days.length > 1 && <button type="button" className="rounded-lg border px-2 py-2 hover:bg-muted aria-pressed:bg-muted [@media(pointer:coarse)]:min-h-11"
          aria-pressed={row === days.length-1} onClick={() => setRow(days.length-1)}>
          {t("options.builder.expiryDays")} · {days[days.length-1]}
        </button>}
      </div>
      <div className="flex flex-wrap gap-1">
        {strategies.map((s,i) => <button key={s.label} type="button" aria-pressed={index === i} onClick={() => choose(i)}
          className="flex min-w-0 flex-wrap items-center gap-2 [@media(pointer:coarse)]:min-h-11 rounded-lg border px-3 py-2 text-xs aria-pressed:border-foreground aria-pressed:bg-muted">
          <bdi className="truncate">{s.label}</bdi><strong className={s.pnl[row][col] > 0 ? "text-success" : s.pnl[row][col] < 0 ? "text-danger" : ""}>{amount.format(s.pnl[row][col])}</strong>
        </button>)}
      </div>
      {[
        { label: t("options.builder.expiryDays"), min: 0, max: days.length - 1, value: row, text: number.format(days[row]), set: setRow },
        { label: t("options.scenario.spotAxis"), min: 0, max: spots.length - 1, value: col, text: number.format(spots[col]), set: setCol },
        { label: t("options.viewAngle"), ...viewAngle, value: angle, text: angle + "°", set: rotate },
      ].map(control => <label key={control.label} className="block text-xs">
        <span className="flex justify-between gap-2">{control.label}<bdi>{control.text}</bdi></span>
        <input type="range" dir="ltr" min={control.min} max={control.max} value={control.value} disabled={!control.max}
          aria-label={control.label} aria-valuetext={control.text} onChange={e => control.set(e.target.valueAsNumber)}
          className="mt-1 h-5 w-full accent-foreground"/>
      </label>)}
      <dl className="grid grid-cols-3 gap-3 border-t pt-3 text-xs">
        {(["delta","gamma","theta","vega","rho"] as const).map(key =>
          <div key={key}><dt className="text-muted-foreground" title={t(`options.greeks.${key}Desc`)}>{t(`options.greeks.${key}`)}</dt>
            <dd className="mt-1 break-all font-medium">{number.format(greeks[row][col][key] || 0)}</dd></div>)}
      </dl>
    </div>
    <div className="col-span-full grid min-w-0 gap-5 border-t pt-3 sm:grid-cols-2">
      <PayoffSlice axis={spots} values={pnl[row]} label={t("options.spotSlice")} selected={col} choose={setCol}/>
      {days.length > 1 && <PayoffSlice axis={days} values={pnl.map(line => line[col])}
        label={t("options.daySlice")} selected={row} choose={setRow}/>}
    </div>
  </div>;
}
