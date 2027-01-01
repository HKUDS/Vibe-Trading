import { formatBarTime, useBarTimeMode } from "@/lib/barTime";
import { escapeHtml } from "@/lib/escapeHtml";
import { useRef } from "react";
import i18n from "@/i18n";
import type { CorrelationRegimeResponse } from "@/lib/api";
import { getChartTheme } from "@/lib/chart-theme";
import { useChartLifecycle } from "@/hooks/useChartLifecycle";

interface Props {
  data: CorrelationRegimeResponse;
  height?: number;
}

export function RegimeTimeline({ data, height = 260 }: Props) {
  const ref = useRef<HTMLDivElement>(null);

  const timeMode = useBarTimeMode();
  useChartLifecycle(ref, () => {
    const t = getChartTheme();

    const { dates, density, smoothed, episodes, params } = data;
    const densityName = i18n.t("correlation.regimeDensity");
    const smoothedName = i18n.t("correlation.regimeSmoothed");
    const fusedLabel = i18n.t("correlation.regimeFused");
    const lastDate = dates[dates.length - 1];
    const markAreas = episodes.map((e) => [
      {
        name: fusedLabel,
        xAxis: e.start,
        label: { color: t.downColor, fontSize: 10, position: "insideTop" },
      },
      { xAxis: e.end ?? lastDate },
    ]);

    return {
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        backgroundColor: t.tooltipBg,
        borderColor: t.tooltipBorder,
        textStyle: { color: t.tooltipText, fontSize: 11 },
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        formatter: (params_: any) => {
          if (!Array.isArray(params_) || !params_.length) return "";
          let html = `<b>${escapeHtml(formatBarTime(String(params_[0].axisValue), timeMode))}</b>`;
          for (const p of params_) {
            const val = !Number.isFinite(p.value) ? "—" : Number(p.value).toFixed(4);
            html += `<br/>${p.marker} ${escapeHtml(String(p.seriesName))}: <b>${val}</b>`;
          }
          return html;
        },
      },
      legend: {
        data: [densityName, smoothedName],
        textStyle: { color: t.textColor, fontSize: 11 },
        right: 8,
        top: 4,
      },
      grid: { left: 8, right: 8, top: 32, bottom: 8, containLabel: true },
      xAxis: {
        type: "category",
        data: dates,
        axisLine: { lineStyle: { color: t.axisColor } },
        axisLabel: { color: t.textColor, fontSize: 10, formatter: (date: string) => formatBarTime(date, timeMode) },
      },
      yAxis: {
        type: "value",
        min: 0,
        max: 1,
        splitLine: { lineStyle: { color: t.gridColor } },
        axisLabel: { color: t.textColor, fontSize: 10 },
      },
      series: [
        {
          name: densityName,
          type: "line",
          data: density,
          color: t.axisColor,
          smooth: false,
          symbol: "none",
          lineStyle: { color: t.axisColor, width: 1, opacity: 0.7 },
        },
        {
          name: smoothedName,
          type: "line",
          data: smoothed,
          color: t.infoColor,
          smooth: false,
          symbol: "none",
          lineStyle: { color: t.infoColor, width: 2 },
          markArea: {
            silent: true,
            itemStyle: { color: t.downColor + "22" },
            data: markAreas,
          },
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { color: t.textColor, type: "dashed", width: 1 },
            data: [
              {
                yAxis: params.enter_threshold,
                label: {
                  formatter: `${i18n.t("correlation.regimeEnterThreshold")}: ${params.enter_threshold}`,
                  position: "insideEndTop",
                  fontSize: 10,
                  color: t.textColor,
                },
              },
              {
                yAxis: params.exit_threshold,
                label: {
                  formatter: `${i18n.t("correlation.regimeExitThreshold")}: ${params.exit_threshold}`,
                  position: "insideEndBottom",
                  fontSize: 10,
                  color: t.textColor,
                },
              },
            ],
          },
        },
      ],
    };
  }, [data, timeMode], false);

  if (data.dates.length === 0) return null;
  return <div ref={ref} style={{ height }} />;
}
