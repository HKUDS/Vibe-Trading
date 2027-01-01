import { memo, useLayoutEffect, useRef } from "react";
import land from "./land.json";

// Natural Earth (public domain), world-atlas 2.0.2 land-110m, sampled every
// 1.6° with d3.geoContains. Rows store latitude, sample count and land runs.
const rad = Math.PI / 180;
const points = land.flatMap(([lat, count, ...runs]) => {
  const row = [];
  for (let i = 0; i < runs.length; i += 2) {
    for (let j = runs[i]; j < runs[i + 1]; j++) row.push(vector(j * 360 / count - 180, lat));
  }
  return row;
});
function vector(lon: number, lat: number) {
  const radius = Math.cos(lat * rad);
  return [radius * Math.sin(lon * rad), Math.sin(lat * rad), radius * Math.cos(lon * rad)];
}
const cities: Record<string, [number, number]> = {
  a_share: [121.47, 31.23],
  hk_equity: [114.17, 22.32],
  us_equity: [-74, 40.71],
  jp_equity: [139.69, 35.68],
  kr_equity: [126.98, 37.57],
  taiwan_equity: [121.56, 25.03],
  india_equity: [72.88, 19.08],
  uk_equity: [-.13, 51.51],
  europe_equity: [8.68, 50.11],
  ca_equity: [-79.38, 43.65],
};
const tilt = 24 * rad;
const pitch = Math.sin(tilt), level = Math.cos(tilt);

function paint(ctx: CanvasRenderingContext2D, longitude: number, active: string) {
  const sin = Math.sin(longitude * rad), cos = Math.cos(longitude * rad);
  const project = ([x, y, z]: number[]) => {
    const depth = z * cos + x * sin;
    return [120 + 116 * (x * cos - z * sin), 120 - 116 * (y * level - depth * pitch),
      y * pitch + depth * level];
  };
  ctx.clearRect(0, 0, 240, 240);
  const ocean = ctx.createRadialGradient(69, 46, 10, 116, 115, 124);
  ocean.addColorStop(0, "#47647b");
  ocean.addColorStop(.62, "#243e55");
  ocean.addColorStop(.95, "#102436");
  ocean.addColorStop(1, "#527789");
  ctx.fillStyle = ocean;
  ctx.beginPath();
  ctx.arc(120, 120, 116, 0, 2 * Math.PI);
  ctx.fill();
  ctx.strokeStyle = "rgba(211,232,255,.20)";
  ctx.lineWidth = .65;
  ctx.beginPath();
  for (let angle = -180; angle < 180; angle += 30) {
    for (const meridian of [true, false]) {
      if (!meridian && Math.abs(angle) >= 90) continue;
      let visible = false;
      for (let t = -180; t <= 180; t += 3) {
        if (meridian && Math.abs(t) > 90) continue;
        const [x, y, z] = project(meridian ? vector(angle, t) : vector(t, angle));
        if (z > 0) {
          if (visible) ctx.lineTo(x, y);
          else ctx.moveTo(x, y);
        }
        visible = z > 0;
      }
    }
  }
  ctx.stroke();
  ctx.beginPath();
  for (const point of points) {
    const z = point[2] * cos + point[0] * sin;
    const depth = point[1] * pitch + z * level;
    if (depth <= 0) continue;
    const x = 120 + 116 * (point[0] * cos - point[2] * sin);
    const y = 120 - 116 * (point[1] * level - z * pitch);
    const size = .44 + depth * .69;
    ctx.moveTo(x + size, y);
    ctx.arc(x, y, size, 0, 2 * Math.PI);
  }
  const light = ctx.createLinearGradient(90, 8, 155, 226);
  light.addColorStop(0, "#fff4d6");
  light.addColorStop(.55, "#a5c0c9");
  light.addColorStop(1, "#58758e");
  ctx.fillStyle = light;
  ctx.fill();
  for (const [market, [lon, lat]] of Object.entries(cities)) {
    const [x, y, depth] = project(vector(lon, lat));
    if (depth < .08) continue;
    for (const [size, color] of [[market === active ? 15 : 4, "#ff892766"], [market === active ? 7 : 3, "#fffaf0"], [market === active ? 5 : 2, "#f47712"]] as const) {
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(x, y, size, 0, 2 * Math.PI);
      ctx.fill();
    }
  }
}

// Reuse the unrotated 480px frame across Suspense, StrictMode and route remounts.
export const MarketGlobe = memo(function MarketGlobe({ market }: { market: string }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const longitude = useRef(98);
  const drag = useRef<number | null>(null);
  const animation = useRef(0);
  function turn(delta: number) {
    cancelAnimationFrame(animation.current);
    longitude.current = (longitude.current + delta) % 360;
    animation.current = requestAnimationFrame(() => {
      const ctx = canvas.current?.getContext("2d");
      if (ctx) paint(ctx, longitude.current, market);
    });
  }
  useLayoutEffect(() => () => cancelAnimationFrame(animation.current), []);
  useLayoutEffect(() => {
    if (!window.CanvasRenderingContext2D) return;
    const ctx = canvas.current?.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(2, 0, 0, 2, 0, 0);
    const target = cities[market]?.[0] ?? 98;
    const start = longitude.current;
    const distance = ((target - start) % 360 + 540) % 360 - 180;
    const time = performance.now();
    const duration = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : Math.min(700, Math.abs(distance) * 9);

    function draw(now: number) {
      const t = duration ? Math.min(1, (now - time) / duration) : 1;
      longitude.current = start + distance * (1 - (1 - t) ** 3);
      paint(ctx!, longitude.current, market);
      if (t < 1) animation.current = requestAnimationFrame(draw);
    }
    if (duration) animation.current = requestAnimationFrame(draw);
    else draw(time);
    return () => cancelAnimationFrame(animation.current);
  }, [market]);
  return <div className="pulse-globe" aria-hidden="true">
    <div className="relative aspect-square cursor-grab touch-pan-y select-none active:cursor-grabbing"
      onPointerDown={event => {
        if (!event.isPrimary || event.button !== 0) return;
        event.currentTarget.setPointerCapture(event.pointerId);
        drag.current = event.clientX;
      }}
      onPointerMove={event => {
        if (drag.current == null || !event.currentTarget.hasPointerCapture(event.pointerId)) return;
        turn((drag.current - event.clientX) * 150 / event.currentTarget.clientWidth);
        drag.current = event.clientX;
      }}
      onLostPointerCapture={() => { drag.current = null; }}>
      <canvas className="absolute inset-0 size-full" width="480" height="480" ref={canvas} />
    </div>
  </div>;
});
