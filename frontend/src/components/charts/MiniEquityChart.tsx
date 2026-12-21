import { reportNumber } from "@/lib/tearsheet";
import { useRef } from "react";
import { useChartLifecycle } from "@/hooks/useChartLifecycle";
import { getChartTheme } from "@/lib/chart-theme";

interface Props {
  data: Array<{ time: string; equity: number | string | null }>;
  height?: number;
  currency?: string;
}

export function MiniEquityChart({ data, height = 80, currency }: Props) {
  const ref = useRef<HTMLDivElement>(null);

  useChartLifecycle(ref, () => {
    const t = getChartTheme();

    const values = data.map(d => reportNumber(d.equity));
    const gaps = values.includes(null);
    const color = gaps ? t.textColor : Number(values[values.length - 1]) >= Number(values[0]) ? t.upColor : t.downColor;

    return {
      backgroundColor: "transparent",
      grid: { left: 0, right: 0, top: gaps ? 5 : 0, bottom: gaps ? 5 : 0 },
      tooltip: currency ? {
        trigger: "axis", confine: true, renderMode: "richText",
        backgroundColor: t.tooltipBg, textStyle: { color: t.textColor },
        valueFormatter: (value: unknown) => value == null || value === "-"
          ? "—" : Number(value).toLocaleString(undefined, { maximumFractionDigits: 4 }) + " " + currency,
      } : undefined,
      xAxis: { type: "category", data: data.map(d => d.time), show: false },
      yAxis: { type: "value", show: false, scale: true },
      series: [{
        type: "line", data: values, connectNulls: false, smooth: false,
        symbol: gaps ? "circle" : "none", showAllSymbol: gaps, symbolSize: gaps ? 7 : 4, itemStyle: { color },
        lineStyle: { color, width: gaps ? 2 : 1.5 },
        areaStyle: {
          color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1,
            colorStops: [{ offset: 0, color: color + "30" }, { offset: 1, color: color + "05" }],
          },
        },
      }],
    };
  }, [data, currency], false);

  if (data.length < 2) return null;
  return <div ref={ref} style={{ height }} className="rounded-lg overflow-hidden" />;
}
