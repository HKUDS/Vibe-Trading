import { formatBarTime, type BarTimeMode } from "@/lib/barTime";
import { chartLegendAndToolbox, type getChartTheme } from "@/lib/chart-theme";

export function attributionAxes(t: ReturnType<typeof getChartTheme>, dates: string[], mode: BarTimeMode, labels: string[]) {
  return {
    ...chartLegendAndToolbox(t, labels),
    grid: { left: 8, right: 8, top: 36, bottom: 8, containLabel: true },
    xAxis: {
      type: "category" as const,
      data: dates,
      axisLine: { lineStyle: { color: t.axisColor } },
      axisLabel: { color: t.textColor, fontSize: 10, formatter: (date: string) => formatBarTime(date, mode) },
    },
  };
}
