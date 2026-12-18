import { themeColor } from "./theme-color";

function isChinese(): boolean {
  return (document.documentElement.lang || navigator.language || "").startsWith("zh");
}

let _cache: ReturnType<typeof buildTheme> | null = null;
let _cacheKey = "";

function buildTheme() {
  const cn = isChinese();
  const isDark = document.documentElement.classList.contains("dark");

  const successHex = themeColor("--success") || "#22c55e";
  const dangerHex = themeColor("--danger") || "#ef4444";
  const infoHex = themeColor("--info") || "#3b82f6";
  const warningHex = themeColor("--warning") || "#f59e0b";
  const gridHex = themeColor("--chart-grid") || (isDark ? "#1e2433" : "#e5e7eb");
  const textHex = themeColor("--chart-text") || "#6b7280";
  const axisHex = themeColor("--chart-axis") || "#374151";

  // Locale-aware candlestick colors: China = red up / green down
  const upHex = cn ? dangerHex : successHex;
  const downHex = cn ? successHex : dangerHex;

  return {
    gridColor: gridHex,
    textColor: textHex,
    axisColor: axisHex,
    upColor: upHex,
    downColor: downHex,
    maColors: [warningHex, "#8b5cf6", infoHex],
    bollColor: "rgba(99,102,241,0.5)",
    volumeUp: upHex + "66",
    volumeDown: downHex + "66",
    infoColor: infoHex,
    warningColor: warningHex,
    tooltipBg: isDark ? "rgba(10,14,22,0.92)" : "rgba(255,255,255,0.96)",
    tooltipBorder: isDark ? "#1e2433" : "#e5e7eb",
    tooltipText: isDark ? "#d1d5db" : "#374151",
  };
}

export function getChartTheme() {
  const key = `${document.documentElement.className}|${document.documentElement.lang || navigator.language}`;
  if (_cache && _cacheKey === key) return _cache;
  _cache = buildTheme();
  _cacheKey = key;
  return _cache;
}

export function crosshairTooltip(t: ReturnType<typeof getChartTheme>) {
  return {
    trigger: "axis" as const,
    axisPointer: { type: "cross" as const },
    backgroundColor: t.tooltipBg,
    borderColor: t.tooltipBorder,
    textStyle: { color: t.tooltipText, fontSize: 11 },
  };
}

export function chartLegendAndToolbox(t: ReturnType<typeof getChartTheme>, labels: string[]) {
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
  };
}
