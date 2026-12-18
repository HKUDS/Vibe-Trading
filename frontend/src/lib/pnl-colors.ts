import { themeColor } from "./theme-color";

/**
 * P&L semantic colors for the Options Lab charts.
 *
 * getChartTheme().upColor/downColor are DIRECTION colors — they flip under the
 * Chinese red-up convention. P&L must read green=profit / red=loss in every
 * locale, so this helper reads the raw --success/--danger design tokens
 * instead (without the locale-dependent swap).
 */

export interface PnlColors {
  profit: string;
  loss: string;
  neutral: string;
}

export function getPnlColors(): PnlColors {
  const isDark = document.documentElement.classList.contains("dark");
  return {
    profit: themeColor("--success") || "#22c55e",
    loss: themeColor("--danger") || "#ef4444",
    neutral: isDark ? "#3a4252" : "#eef0f2",
  };
}
