import { reportNumber } from "@/lib/tearsheet";
import type { EquitySample } from "@/lib/api";
import i18n from "@/i18n";
import { useRef } from "react";
import { useChartLifecycle } from "@/hooks/useChartLifecycle";
import { getChartTheme } from "@/lib/chart-theme";

interface Props {
  data: EquitySample[];
  height?: number;
  currency?: string;
}

export function MiniEquityChart({ data, height = 80, currency }: Props) {
  const ref = useRef<HTMLDivElement>(null);

  useChartLifecycle(ref, () => {
    const t = getChartTheme();

    const values = data.map(d => reportNumber(d.equity));
    const benchmark = data.map(d => reportNumber(d.benchmark_equity));
    const showBenchmark = benchmark.some(value => value !== null);
    const gaps = values.includes(null);
    const color = gaps ? t.textColor : Number(values[values.length - 1]) >= Number(values[0]) ? t.upColor : t.downColor;

    return {
      backgroundColor: "transparent",
      legend: showBenchmark ? { top: 0, padding: 0, textStyle: { color: t.textColor }, selectedMode: false } : undefined,
      grid: { left: 0, right: 0, top: showBenchmark ? 23 : gaps ? 5 : 0, bottom: gaps || showBenchmark ? 5 : 0 },
      tooltip: currency ? {
        trigger: "axis", confine: true, renderMode: "richText",
        backgroundColor: t.tooltipBg, textStyle: { color: t.textColor },
        valueFormatter: (value: unknown) => value == null || value === "-"
          ? "—" : Number(value).toLocaleString(undefined, { maximumFractionDigits: 4 }) + " " + currency,
      } : undefined,
      xAxis: { type: "category", data: data.map(d => d.time), show: false },
      yAxis: { type: "value", show: false, scale: true },
      series: [{
        name: i18n.t("reports.equity"), type: "line", data: values, connectNulls: false, smooth: false,
        symbol: gaps ? "circle" : "none", showAllSymbol: gaps, symbolSize: gaps ? 7 : 4, itemStyle: { color },
        lineStyle: { color, width: gaps ? 2 : 1.5 },
        areaStyle: {
          color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1,
            colorStops: [{ offset: 0, color: color + "30" }, { offset: 1, color: color + "05" }],
          },
        },
      }, ...(showBenchmark ? [{
        name: i18n.t("runDetail.attrBenchmark"), type: "line" as const, data: benchmark, connectNulls: false,
        showSymbol: benchmark.includes(null), showAllSymbol: true, symbolSize: 5,
        itemStyle: { color: t.textColor }, lineStyle: { type: "dashed" as const, width: 1.5 },
      }] : [])],
    };
  }, [data, currency], false);

  if (data.length < 2) return null;
  return <div ref={ref} style={{ height }} className="rounded-lg overflow-hidden" />;
}
