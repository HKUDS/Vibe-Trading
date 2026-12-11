import { useRef } from "react";
import i18n from "@/i18n";
import type { EquityPoint } from "@/lib/api";
import { getChartTheme } from "@/lib/chart-theme";
import { abbreviateNum } from "@/lib/formatters";
import { escapeHtml } from "@/lib/escapeHtml";
import { useChartLifecycle } from "@/hooks/useChartLifecycle";
import type { DrawdownZone } from "@/lib/tearsheet";
import { formatBarTime, useBarTimeMode } from "@/lib/barTime";

interface Props {
  data: EquityPoint[];
  height?: number;
  drawdownZones?: DrawdownZone[];
}

export function EquityChart({ data, height = 300, drawdownZones }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const timeMode = useBarTimeMode();

  useChartLifecycle(ref, () => {
    const t = getChartTheme();
    const barLabel = (value: string) => formatBarTime(String(value), timeMode);
    const zones = drawdownZones ?? [];

    const dates = data.map((d) => d.time);
    const equity = data.map((d) => Number(d.equity));
    const drawdown = data.map((d) => (Number(d.drawdown) * 100).toFixed(2));
    const minDD = Math.min(...drawdown.map(Number));

    return {
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross" },
        backgroundColor: t.tooltipBg,
        borderColor: t.tooltipBorder,
        textStyle: { color: t.tooltipText, fontSize: 11 },
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        formatter: (params: any) => {
          if (!Array.isArray(params) || !params.length) return "";
          let html = `<b>${escapeHtml(barLabel(params[0].axisValue))}</b>`;
          for (const p of params) {
            const val = p.seriesName === "Drawdown%"
              ? `${p.value}%`
              : Number(p.value).toLocaleString();
            html += `<br/>${p.marker} ${p.seriesName}: <b>${val}</b>`;
          }
          return html;
        },
      },
      toolbox: {
        feature: {
          saveAsImage: { title: "Save" },
          restore: { title: "Reset" },
        },
        right: 8, top: 0,
        iconStyle: { borderColor: t.textColor },
      },
      legend: { data: ["Equity", "Drawdown%"], textStyle: { color: t.textColor, fontSize: 11 }, right: 60, top: 4 },
      grid: [
        { left: 8, right: 8, top: 36, height: "56%", containLabel: true },
        { left: 8, right: 8, top: "68%", height: "20%", containLabel: true },
      ],
      xAxis: [
        { type: "category", data: dates, gridIndex: 0, axisLine: { lineStyle: { color: t.axisColor } }, axisLabel: { color: t.textColor, fontSize: 10, formatter: barLabel }, axisPointer: { label: { formatter: (p: { value: string }) => barLabel(p.value) } } },
        { type: "category", data: dates, gridIndex: 1, axisLine: { lineStyle: { color: t.axisColor } }, axisLabel: { show: false }, axisPointer: { label: { formatter: (p: { value: string }) => barLabel(p.value) } } },
      ],
      yAxis: [
        {
          type: "value", gridIndex: 0,
          splitLine: { lineStyle: { color: t.gridColor } },
          axisLabel: { color: t.textColor, fontSize: 10, formatter: (v: number) => abbreviateNum(v) },
        },
        {
          type: "value", gridIndex: 1,
          splitLine: { lineStyle: { color: t.gridColor } },
          axisLabel: { color: t.textColor, fontSize: 10, formatter: "{value}%" },
        },
      ],
      dataZoom: [{ type: "inside", xAxisIndex: [0, 1] }],
      series: [
        {
          name: "Equity", type: "line", xAxisIndex: 0, yAxisIndex: 0,
          data: equity, smooth: false, symbol: "none",
          lineStyle: { color: t.infoColor, width: 2 },
          areaStyle: {
            color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: t.infoColor + "40" }, { offset: 1, color: t.infoColor + "00" }] },
          },
          ...(zones.length > 0 ? {
            markArea: {
              silent: true,
              data: zones.map((zone) => [
                {
                  xAxis: zone.startTime,
                  itemStyle: { color: t.downColor + "14" },
                  label: { show: true, position: "insideTopLeft", formatter: `#${zone.rank}`, fontSize: 9, color: t.downColor },
                },
                { xAxis: zone.endTime },
              ]),
            },
          } : {}),
        },
        {
          name: "Drawdown%", type: "line", xAxisIndex: 1, yAxisIndex: 1,
          data: drawdown, smooth: false, symbol: "none",
          lineStyle: { color: t.downColor, width: 1 },
          areaStyle: { color: t.downColor + "25" },
          markLine: {
            silent: true, symbol: "none",
            data: [{ yAxis: minDD, label: { formatter: `Max DD: ${minDD}%`, position: "insideEndTop", fontSize: 10, color: t.downColor } }],
            lineStyle: { color: t.downColor, type: "dashed", width: 1 },
          },
        },
      ],
    };
  }, [data, drawdownZones, timeMode]);

  if (data.length === 0) {
    return <div className="text-muted-foreground text-sm p-4">{i18n.t("charts.noEquityData")}</div>;
  }
  return <div ref={ref} style={{ height }} />;
}
