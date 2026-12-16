import type { Comparison } from "./api";

/** Preserve small differences without turning a nonzero return into −0%. */
export function shadowFigure(value: number | null, unit: "return" | "pp", locale: string) {
  if (value == null || !Number.isFinite(value)) return "—";
  const magnitude = Math.abs(value) * (unit === "return" ? 100 : 1);
  return (value || 0).toLocaleString(locale, {
    style: unit === "return" ? "percent" : "decimal",
    ...(magnitude > 0 && magnitude < 0.01
      ? { maximumSignificantDigits: 3 }
      : { maximumFractionDigits: 4 }),
  });
}

export function shadowWarning(reason: string, issue?: Comparison["evidence_break"]) {
  if (reason === "ledger_evidence_break" && issue?.date) {
    switch (issue.check) {
      case "transfer": return "portfolio.comparison.transferCheck";
      case "decision": return "portfolio.comparison.decisionCheck";
      case "execution": return "portfolio.comparison.executionCheck";
      case "close": return "portfolio.comparison.closeCheck";
    }
  }
  switch (reason) {
    case "ledger_evidence_break": return "portfolio.comparison.ledgerBreak";
    case "cashflow_break": return "portfolio.comparison.flowBreak";
    case "nonpositive_base": return "paper.nonpositiveBase";
    default: return "paper.waiting";
  }
}
