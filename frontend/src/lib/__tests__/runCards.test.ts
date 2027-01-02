import { hasStoredMetrics, runCardFields } from "../runCards";

describe("runCardFields", () => {
  it("skips plain replies", () => {
    expect(runCardFields({ metrics: null, equity_curve: [], report_worthy: false })).toBeNull();
  });

  it("keeps a card without data when the preview failed", () => {
    expect(runCardFields(null)).toEqual({ metrics: undefined, equityCurve: undefined });
  });

  it("maps metrics and equity points for report runs", () => {
    const metrics = {
      final_value: 110, total_return: 0.1, annual_return: 0.05, max_drawdown: -0.02,
      sharpe: 1.1, win_rate: 0.5, trade_count: 3,
    };
    expect(runCardFields({
      metrics,
      equity_curve: [{ time: "2025-01-01", equity: "100", benchmark_equity: "99", drawdown: "0" }],
      report_worthy: true,
    })).toEqual({ metrics, equityCurve: [{ time: "2025-01-01", equity: 100, benchmark_equity: 99 }] });
  });
});

it("preserves zero and leaves gaps for missing or invalid equity", () => {
  const equity_curve = ["0", " ", "NaN", "Infinity"].map((equity, i) => ({
    time: String(i), equity, drawdown: "0",
  }));
  const card = runCardFields({ metrics: null, equity_curve, report_worthy: true });
  expect(card?.equityCurve?.map(row => row.equity)).toEqual([0, null, null, null]);
});

describe("hasStoredMetrics", () => {
  it("treats a missing or empty object as no metrics", () => {
    expect(hasStoredMetrics(undefined)).toBe(false);
    expect(hasStoredMetrics({})).toBe(false);
    expect(hasStoredMetrics({ sharpe: 1 })).toBe(true);
  });
});
