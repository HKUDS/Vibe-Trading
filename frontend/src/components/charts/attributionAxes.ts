import type { getChartTheme } from "@/lib/chart-theme";

export function attributionAxes(t: ReturnType<typeof getChartTheme>, dates: string[], labels: string[]) {
  return {
    legend: {
      data: labels,
      textStyle: { color: t.textColor, fontSize: 11 },
      right: 60,
      top: 4,
    },
    toolbox: {
      feature: {
        saveAsImage: { title: "Save" },
        restore: { title: "Reset" },
      },
      right: 8,
      top: 0,
      iconStyle: { borderColor: t.textColor },
    },
    grid: { left: 8, right: 8, top: 36, bottom: 8, containLabel: true },
    xAxis: {
      type: "category" as const,
      data: dates,
      axisLine: { lineStyle: { color: t.axisColor } },
      axisLabel: { color: t.textColor, fontSize: 10 },
    },
  };
}
