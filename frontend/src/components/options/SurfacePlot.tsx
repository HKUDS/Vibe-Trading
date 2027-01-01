import { useSurfaceDrag, viewAngle } from "./useSurfaceDrag";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { VolatilitySurfacePoint, VolatilitySurfaceResponse } from "@/lib/options";

type Props = {
  result: VolatilitySurfaceResponse;
  active: VolatilitySurfacePoint;
  range: [number, number];
  select: (point: VolatilitySurfacePoint) => void;
};

export function unit(value: number, min: number, max: number) {
  return max === min ? 0.5 : (value - min) / (max - min);
}

/** Orthographic projection of the returned grid. Never bridge a missing vertex. */
export function SurfacePlot({ result, active, select, range: [min, max] }: Props) {
  const { t, i18n } = useTranslation();
  const [angle, rotate] = useState(32);
  const radians = angle * Math.PI / 180;
  const cos = Math.cos(radians), sin = Math.sin(radians);
  const strikes = [...result.strikes].sort((a, b) => a - b);
  const times = [...result.expiries].sort((a, b) => a - b);
  const project = (strike: number, time: number, height: number) => {
    const x = (unit(strike, strikes[0], strikes[strikes.length - 1]) - .5) * 326;
    const y = (unit(time, times[0], times[times.length - 1]) - .5) * 214;
    const depth = y * cos - x * sin;
    return { x: 270 + x * cos + y * sin, y: 198 - depth * .36 - height * 102, depth };
  };
  const nodes = result.points.map(point => {
    const height = unit(point.implied_volatility, min, max);
    const floor = project(point.strike, point.time_to_expiry, 0);
    return { point, height, floor, ...project(point.strike, point.time_to_expiry, height) };
  }).sort((a, b) => b.depth - a.depth);
  const lookup = new Map(nodes.map(n => [[n.point.strike, n.point.time_to_expiry].join(), n]));
  const mesh = times.map(time => strikes.map(strike => lookup.get([strike, time].join())));
  const faces = mesh.flatMap((row, y) => row.flatMap((a, x) => {
    const b = row[x + 1], c = mesh[y + 1]?.[x + 1], d = mesh[y + 1]?.[x];
    if (!a || !b || !c || !d) return [];
    const vertices = [a, b, c, d];
    return [{
      id: x + "-" + y,
      depth: (a.depth + c.depth) / 2,
      height: vertices.reduce((sum, node) => sum + node.height, 0) / 4,
      points: vertices.map(node => [node.x, node.y].join()).join(" "),
    }];
  })).sort((a, b) => b.depth - a.depth);
  const format = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 4 });
  const days = (years: number) => format.format(years * 365);
  const vol = (v: number) => format.format(v * 100) + "%";
  const current = nodes.find(n => n.point === active);
  const drag = useSurfaceDrag(angle, rotate, nodes, node => select(node.point));
  return <figure className="my-4 rounded-xl border bg-muted/20 p-3 tabular-nums">
    <figcaption className="flex flex-wrap justify-between gap-2 text-xs">
      <span>{t("options.surface.strike")} · <bdi>{format.format(active.strike)}</bdi></span>
      <span>{t("options.surface.expiryDays")} · <bdi>{days(active.time_to_expiry)}</bdi></span>
      <strong>{t(`options.surface.${active.source}`)} · <bdi>{vol(active.implied_volatility)}</bdi></strong>
    </figcaption>
    <svg className="mx-auto block w-full max-w-[44rem] cursor-grab touch-pan-y select-none active:cursor-grabbing"
      viewBox="46 8 448 280" role="img" aria-label={t("options.surface.title")}
      {...drag}>
      <g stroke="currentColor" strokeOpacity=".18" fill="none">
        {strikes.map(s => <line key={"s" + s} x1={project(s,times[0],0).x} y1={project(s,times[0],0).y}
          x2={project(s,times[times.length - 1],0).x} y2={project(s,times[times.length - 1],0).y} />)}
        {times.map(v => <line key={"t" + v} x1={project(strikes[0],v,0).x} y1={project(strikes[0],v,0).y}
          x2={project(strikes[strikes.length - 1],v,0).x} y2={project(strikes[strikes.length - 1],v,0).y} />)}
      </g>
      {nodes.map(({ x, y, floor, point }, i) => point.source === "observed" &&
        <line key={i} x1={x} y1={y} x2={floor.x} y2={floor.y} stroke="currentColor" strokeDasharray="3 4" opacity=".28" />)}
      {faces.map(face => <polygon key={face.id} points={face.points} stroke="hsl(var(--foreground) / .5)"
        fill={`color-mix(in srgb, var(--chart-compare-a) ${20 + face.height * 80}%, hsl(var(--card)))`} fillOpacity=".9" />)}
      {nodes.map(({ x, y, point }, i) => <circle key={i} cx={x} cy={y} r={point.source === "observed" ? 5 : 3.5}
        fill={point.source === "observed" ? "currentColor" : "hsl(var(--card))"} stroke="currentColor" strokeWidth="1.5"
        onPointerEnter={e => { if (!e.buttons && e.pointerType === "mouse") select(point); }} />)}
      {current && <g pointerEvents="none">
        <line x1={current.x} y1={current.y} x2={current.floor.x} y2={current.floor.y} stroke="currentColor" />
        <circle cx={current.x} cy={current.y} r="9" stroke="currentColor" strokeWidth="2" fill="none" />
      </g>}
    </svg>
    <div className="flex flex-wrap justify-between gap-2 text-xs text-muted-foreground">
      <span>{t("options.surface.expiryDays")} <bdi dir="ltr">{days(times[0])} ↗ {days(times[times.length - 1])}</bdi></span>
      <span>{t("options.surface.strike")} <bdi dir="ltr">{format.format(strikes[0])} ↘ {format.format(strikes[strikes.length - 1])}</bdi></span>
      <span>↑ {t("options.surface.ivPct")} <bdi>{vol(min)} – {vol(max)}</bdi></span>
    </div>
    <div className="mt-2 flex flex-wrap gap-4 text-xs text-muted-foreground">
      <span>● {t("options.surface.observed")}</span>
      <span>○ {t("options.surface.interpolated")}</span>
    </div>
    <label className="mt-3 flex items-center gap-3 text-xs">
      {t("options.viewAngle")}
      <input type="range" dir="ltr" {...viewAngle} value={angle} aria-valuetext={angle + "°"}
        onChange={e => rotate(e.target.valueAsNumber)} className="min-w-0 flex-1 accent-foreground" />
      <bdi>{angle}°</bdi>
    </label>
  </figure>;
}
