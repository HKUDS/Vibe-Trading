import i18n from '@/i18n';

const METRIC_LABELS_EN: Record<string, string> = {
  total_return: "Total Return",
  annual_return: "Annual",
  sharpe: "Sharpe",
  max_drawdown: "Max DD",
  win_rate: "Win Rate",
  trade_count: "Trades",
  final_value: "Final Value",
  calmar: "Calmar",
  sortino: "Sortino",
  profit_loss_ratio: "P/L Ratio",
  max_consecutive_loss: "Max Consec. Loss",
  avg_holding_days: "Avg Hold Days",
  benchmark_return: "Benchmark",
  excess_return: "Excess Return",
  information_ratio: "IR",
};

const METRIC_LABELS_ZH: Record<string, string> = {
  total_return: "总收益率",
  annual_return: "年化",
  sharpe: "夏普比率",
  max_drawdown: "最大回撤",
  win_rate: "胜率",
  trade_count: "交易次数",
  final_value: "最终净值",
  calmar: "卡尔马",
  sortino: "索提诺",
  profit_loss_ratio: "盈亏比",
  max_consecutive_loss: "最大连续亏损",
  avg_holding_days: "平均持仓天数",
  benchmark_return: "基准收益",
  excess_return: "超额收益",
  information_ratio: "IR",
};

export function getMetricLabel(k: string): string {
  const lang = i18n.language;
  if (lang.startsWith('zh') && Object.prototype.hasOwnProperty.call(METRIC_LABELS_ZH, k)) {
    return METRIC_LABELS_ZH[k];
  }
  return Object.prototype.hasOwnProperty.call(METRIC_LABELS_EN, k) ? METRIC_LABELS_EN[k] : k;
}

const PCT_KEYS = ["total_return", "annual_return", "win_rate", "max_drawdown", "benchmark_return", "excess_return"];
const RATIO_KEYS = ["sharpe", "calmar", "sortino", "profit_loss_ratio", "information_ratio"];
const INT_KEYS = ["trade_count", "max_consecutive_loss"];
const NEUTRAL_KEYS = new Set(["trade_count", "avg_holding_days", "final_value"]);

export function formatMetricVal(k: string, v: number): string {
  if (PCT_KEYS.includes(k)) {
    const sign = v > 0 ? "+" : "";
    return `${sign}${(v * 100).toFixed(2)}%`;
  }
  if (RATIO_KEYS.includes(k)) {
    const sign = v > 0 ? "+" : "";
    return `${sign}${v.toFixed(2)}`;
  }
  if (INT_KEYS.includes(k)) return String(Math.round(v));
  if (k === "final_value") return v.toLocaleString(undefined, { maximumFractionDigits: 0 });
  if (k === "avg_holding_days") return v.toFixed(1);
  return v.toFixed(4);
}

export function metricSentiment(k: string, v: number): "positive" | "neutral" | "negative" {
  if (NEUTRAL_KEYS.has(k)) return "neutral";
  if (k === "max_drawdown") return v > -0.05 ? "positive" : v > -0.2 ? "neutral" : "negative";
  if (k === "max_consecutive_loss") return v <= 3 ? "positive" : v <= 6 ? "neutral" : "negative";
  if (k === "win_rate") return v >= 0.5 ? "positive" : v >= 0.35 ? "neutral" : "negative";
  if (k === "sharpe" || k === "calmar" || k === "sortino") return v >= 1.0 ? "positive" : v >= 0.3 ? "neutral" : "negative";
  if (k === "information_ratio") return v >= 0.5 ? "positive" : v >= 0 ? "neutral" : "negative";
  return v > 0 ? "positive" : v === 0 ? "neutral" : "negative";
}

export const DISPLAY_ORDER = [
  "total_return", "annual_return", "sharpe", "max_drawdown", "win_rate", "trade_count",
  "calmar", "sortino", "profit_loss_ratio", "max_consecutive_loss",
  "benchmark_return", "excess_return", "information_ratio", "final_value", "avg_holding_days",
];

export function abbreviateNum(v: number): string {
  const abs = Math.abs(v);
  if (abs < 1e4 || Number.isNaN(abs)) return v.toLocaleString();
  // Choose the unit after rounding. Otherwise 999,999 prints as "1000K" and
  // 999,999,999 as "1000.0M" instead of moving up to "1.0M" and "1.0B".
  const thousands = (v / 1e3).toFixed(0);
  if (Math.abs(Number(thousands)) < 1000) return thousands + "K";
  const millions = (v / 1e6).toFixed(1);
  if (Math.abs(Number(millions)) < 1000) return millions + "M";
  return (v / 1e9).toFixed(1) + "B";
}

/** Mandate amounts must keep fractional limits on every surface. */
export function formatUsd(value?: number): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return `$${value.toLocaleString("en-US", { maximumSignificantDigits: 17 })}`;
}
