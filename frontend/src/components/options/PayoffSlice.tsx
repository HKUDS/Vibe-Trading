import { useId } from "react";
import { useTranslation } from "react-i18next";

/** Exact samples from a row or column of the surface. No new valuation. */
export function PayoffSlice({ axis, values, selected, label, choose }: {
  axis: number[]; values: number[]; selected: number; label: string; choose: (i: number) => void;
}) {
  const { i18n } = useTranslation();
  const id = useId();
  const low = Math.min(0, ...values), high = Math.max(0, ...values);
  const x = (i: number) => 4 + 292 * (axis[i]-axis[0]) / (axis[axis.length-1]-axis[0]);
  const y = (n: number) => high === low ? 38 : 68 - 60 * (n-low)/(high-low);
  const zero = y(0);
  const points = values.map((v,i) => [x(i), y(v)].join()).join(" ");
  const format = (v: number) => v.toLocaleString(i18n.language, {maximumSignificantDigits:6});
  return <figure className="min-w-0 text-xs">
    <figcaption className="flex flex-wrap items-center justify-between gap-x-2">
      <span>{label}</span><bdi className="font-medium">{format(axis[selected])}</bdi>
    </figcaption>
    <svg className="mt-1 h-20 w-full cursor-crosshair touch-pan-y" viewBox="0 0 300 76" preserveAspectRatio="none"
      role="img" aria-label={label} onPointerDown={event => {
        const box = event.currentTarget.getBoundingClientRect();
        if (!box.width) return;
        const target = (event.clientX-box.left)*300/box.width;
        choose(axis.reduce((best, _, i) => Math.abs(x(i)-target) < Math.abs(x(best)-target) ? i : best, 0));
      }}>
      <defs><linearGradient id={id} gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="0" y2="76">
        <stop offset={zero/76} stopColor="hsl(var(--success))"/><stop offset={zero/76} stopColor="hsl(var(--danger))"/>
      </linearGradient></defs>
      <line x2="300" y1={zero} y2={zero} stroke="currentColor" opacity=".45" strokeDasharray="3 3"/>
      <polygon points={`4,${zero} ${points} 296,${zero}`} fill={`url(#${id})`} opacity=".12"/>
      <polyline points={points} stroke={high===low ? "currentColor" : `url(#${id})`} fill="none" strokeWidth="1.8" strokeLinejoin="round" vectorEffect="non-scaling-stroke"/>
      <line x1={x(selected)} x2={x(selected)} y2="76" stroke="currentColor" opacity=".4"/>
      <circle cx={x(selected)} cy={y(values[selected])} r="3.5" stroke="hsl(var(--card))" strokeWidth="1.5"
        fill="currentColor" className={values[selected] > 0 ? "text-success" : values[selected] < 0 ? "text-danger" : ""}/>
    </svg>
    <div dir="ltr" className="flex justify-between text-muted-foreground"><span>{format(axis[0])}</span><span>{format(axis[axis.length-1])}</span></div>
  </figure>;
}
