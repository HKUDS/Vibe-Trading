import { useTranslation } from "react-i18next";
import i18n from "@/i18n";
import type { RunData } from "@/lib/api";

const statusLabels = {
  success: "notices.completed", complete: "notices.completed", completed: "notices.completed",
  done: "notices.completed", partial: "notices.partial", failed: "notices.failed",
  interrupted: "notices.interrupted", unknown: "reports.unknown", running: "deskRun.status.running",
  cancelled: "deskRun.status.cancelled", pending: "deskRun.status.pending", blocked: "deskRun.status.blocked",
} as const;

export function useReportStatus() {
  const { t } = useTranslation();
  return (status: string) => Object.prototype.hasOwnProperty.call(statusLabels, status)
    ? t(statusLabels[status as keyof typeof statusLabels]) : status;
}

// trade_log is capped at the first 500 rows server-side, which drops the most
// recent trades of a long run; the full trades.csv rows come alongside it.
export function runTrades(
  run: Pick<RunData, "artifacts_trades_csv" | "trade_log">,
): Array<Record<string, string>> {
  return run.artifacts_trades_csv?.length ? run.artifacts_trades_csv : run.trade_log || [];
}


export function personalMarketLabel(run: RunData): string {
  const market = run.run_card?.backtest?.market;
  return market === "hk" || market === "us" || market === "cn_a" ? i18n.t(`paper.${market}`) : "";
}
