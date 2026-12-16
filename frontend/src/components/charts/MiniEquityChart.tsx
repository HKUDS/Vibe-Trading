import { useRef } from "react";
import { useChartLifecycle } from "@/hooks/useChartLifecycle";
import { getChartTheme } from "@/lib/chart-theme";

interface Props {
  data: Array<{ time: string; equity: number | string }>;
  height?: number;
}

export function MiniEquityChart({ data, height = 80 }: Props) {
  const ref = useRef<HTMLDivElement>(null);

  useChartLifecycle(ref, () => {
    const t = getChartTheme();

    const values = data.map(d => Number(d.equity));
    const positive = values[values.length - 1] >= values[0];
    const color = positive ? t.upColor : t.downColor;

    return {
      backgroundColor: "transparent",
      grid: { left: 0, right: 0, top: 0, bottom: 0 },
      xAxis: { type: "category", data: data.map(d => d.time), show: false },
      yAxis: { type: "value", show: false, scale: true },
      series: [{
        type: "line", data: values, symbol: "none", smooth: true,
        lineStyle: { color, width: 1.5 },
        areaStyle: {
          color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1,
            colorStops: [{ offset: 0, color: color + "30" }, { offset: 1, color: color + "05" }],
          },
        },
      }],
    };
  }, [data], false);

  if (data.length < 2) return null;
  return <div ref={ref} style={{ height }} className="rounded-lg overflow-hidden" />;
}
