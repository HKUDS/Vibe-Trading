import { render, screen } from "@testing-library/react";
import type { RunData } from "@/lib/api";
import { StrategyResearchDashboard } from "../StrategyResearchDashboard";
import { echarts } from "@/lib/echarts";

// Regression test for: a portfolio-construction / risk-snapshot run (only
// risk_xray / rebalance_notes, no equity curve or trades) rendered the full
// backtest dashboard shell with every KPI and chart silently blank/dashed --
// indistinguishable from a broken page. It should instead point to the
// Studio tab, which is where that run's actual numbers render.

vi.mock("@/lib/echarts", () => ({
  echarts: { init: vi.fn() },
}));

function makeRun(overrides: Partial<RunData> = {}): RunData {
  return {
    status: "success",
    run_id: "run-riskxray",
    ...overrides,
  };
}

function renderSeries(run: RunData) {
  const setOption = vi.fn();
  vi.mocked(echarts.init).mockImplementation((() => ({
    setOption, resize: vi.fn(), dispose: vi.fn(),
  })) as unknown as typeof echarts.init);
  render(<StrategyResearchDashboard run={run} />);
  return setOption.mock.calls.map(([config]) => config.series);
}

it("uses one cash baseline for both curves and preserves missing, zero and monthly observations", () => {
  const rows = Array.from({length: 41}, (_, i) => ({
    timestamp: new Date(Date.UTC(2021, i, 1)).toISOString(),
    equity: i === 1 ? "" : "101",
    benchmark_equity: i === 1 ? " " : "92",
    drawdown: i === 1 ? "" : "0",
    ret: i === 20 ? " " : i > 20 ? "0" : i % 2 ? "-0.005" : "0.01",
  }));
  const [nav, risk, pnl] = renderSeries(makeRun({
    run_card: {annualisation: {bars_per_year: 12}, backtest: {initial_cash: 100}},
    artifacts_equity_csv: rows,
    artifacts_trades_csv: [{event: "entry", pnl: "0"}, {event: "exit", pnl: "0"}, {event: "exit", pnl: ""}],
  }));
  expect(nav[0].data.slice(0, 2)).toEqual([1.01, null]);
  expect(nav[1].data.slice(0, 2)).toEqual([0.92, null]);
  expect(risk[0].data.slice(0, 2)).toEqual([0, null]);
  expect(risk[1].data[19]).toBeCloseTo(1.1254628677422553, 10);
  expect(risk[1].data.slice(20, 40)).toEqual(Array(20).fill(null));
  expect(risk[1].data[40]).toBe(0);
  expect(pnl[0].data.map((item: {value: number}) => item.value)).toEqual([0]);
});

it("shows legacy CSV metrics in both the dashboard and the metric table", () => {
  renderSeries(makeRun({
    artifacts_metrics_csv: [{
      total_return: "0.125", sharpe: "1.25", trade_count: "0",
      win_rate: " ", max_drawdown: "NaN", annual_return: "Infinity",
    }],
  }));
  expect(screen.getByText("12.5%")).toBeVisible();
  expect(screen.getByText("Sharpe").nextElementSibling).toHaveTextContent("1.25");
  expect(screen.getByText("total_return").nextElementSibling).toHaveTextContent("0.1250");
  expect(screen.getByText("trade_count").nextElementSibling).toHaveTextContent("0.0000");
  for (const key of ["win_rate", "max_drawdown", "annual_return"]) {
    expect(screen.queryByText(key)).toBeNull();
  }
});

it("does not invent an annualisation basis or substitute zero for missing metrics", () => {
  const [nav, risk] = renderSeries(makeRun({
    artifacts_equity_csv: Array.from({length: 20}, () => ({equity: "90", ret: "-0.1", benchmark_equity: ""})),
    metrics: {sharpe: null, total_return: 0} as unknown as RunData["metrics"],
  }));
  expect(nav).toHaveLength(1);
  expect(nav[0].data[0]).toBeCloseTo(0.9);
  expect(risk).toHaveLength(1);
  expect(screen.getByText("Sharpe").nextElementSibling).toHaveTextContent("—");
  expect(screen.getByText("0.0%")).toBeInTheDocument();
});

describe("StrategyResearchDashboard empty state", () => {
  beforeEach(() => {
    vi.mocked(echarts.init).mockImplementation((() => ({
      setOption: vi.fn(),
      resize: vi.fn(),
      dispose: vi.fn(),
      group: "",
    })) as unknown as typeof echarts.init);
  });

  it("points to Studio instead of a blank KPI shell for a risk_xray-only run", () => {
    render(<StrategyResearchDashboard run={makeRun({ risk_xray: { concentration: { hhi: 0.018 } } })} />);

    expect(screen.getByText("This run has no backtest data to chart")).toBeInTheDocument();
    expect(screen.getByText(/Studio tab/)).toBeInTheDocument();
    expect(screen.queryByText("Sharpe")).not.toBeInTheDocument();
  });

  it("also applies for a rebalance_notes-only run", () => {
    render(<StrategyResearchDashboard run={makeRun({
      rebalance_notes: { summary: { target_change_count: 3, turnover_total: 0.3, turnover_mean: 0.1, turnover_max: 0.15 } },
    })} />);

    expect(screen.getByText("This run has no backtest data to chart")).toBeInTheDocument();
  });

  it("renders the normal dashboard when equity/trade data is present, even alongside risk_xray", () => {
    render(<StrategyResearchDashboard run={makeRun({
      risk_xray: { concentration: { hhi: 0.018 } },
      equity_curve: [
        { time: "2026-01-01", equity: 100, drawdown: 0 },
        { time: "2026-01-02", equity: 101, drawdown: 0 },
      ],
      metrics: {
        final_value: 1_010_000,
        total_return: 0.01,
        annual_return: 0.01,
        max_drawdown: -0.01,
        sharpe: 1.2,
        win_rate: 0.5,
        trade_count: 2,
      },
    })} />);

    expect(screen.queryByText("This run has no backtest data to chart")).not.toBeInTheDocument();
    expect(screen.getByText("Sharpe")).toBeInTheDocument();
  });

  it("falls back to trade_log when the artifact trade array is empty", () => {
    render(<StrategyResearchDashboard run={makeRun({
      risk_xray: { concentration: { hhi: 0.018 } },
      artifacts_trades_csv: [],
      trade_log: [{
        timestamp: "2026-01-02",
        code: "AAPL",
        side: "sell",
        price: "101",
        qty: "1",
        pnl: "1",
        reason: "exit signal",
      }],
    })} />);

    expect(screen.queryByText("This run has no backtest data to chart")).not.toBeInTheDocument();
    expect(screen.getByText("exit signal")).toBeInTheDocument();
  });
});

it("uses the personal report and simulated fees when no per-fill P&L exists", () => {
  const setOption = vi.fn();
  vi.mocked(echarts.init).mockImplementation((() => ({
    setOption, resize: vi.fn(), dispose: vi.fn(),
  })) as unknown as typeof echarts.init);
  render(<StrategyResearchDashboard run={makeRun({
    run_card: {
      schema_version: "personal-v1",
      metrics: { total_return: 0.045, max_drawdown: -0.01, total_trades: 603, fees: 29899.33 },
      backtest: { market: "hk", start: "2024-02-02", end: "2024-02-05", execution: "native_ledger" },
    },
    artifacts_equity_csv: [
      { timestamp: "2024-02-02", equity: "990", drawdown: "-0.01" },
      { timestamp: "2024-02-05", equity: "1045", drawdown: "0" },
    ],
    artifacts_trades_csv: Array.from({ length: 603 }, (_, i) => ({
      timestamp: "2024-02-02", code: "00700.HK", price: "20", qty: "10",
      side: i % 2 ? "BUY" : "SELL", fee: i === 602 ? "51.44" : "2.00",
    })),
  })} />);
  expect(screen.getByRole("heading", { name: /Personal strategies.*HKD/ })).toBeInTheDocument();
  expect(screen.getByText("4.50%")).toBeInTheDocument();
  expect(screen.getByText("603")).toBeInTheDocument();
  expect(screen.getByText("29,899.33")).toBeInTheDocument();
  expect(screen.getByText("51.44")).toBeInTheDocument();
  expect(screen.queryByText("Realized trade P&L")).toBeNull();
  expect(screen.queryByText("Sharpe")).toBeNull();
  const [nav, risk, fees] = setOption.mock.calls.map(([config]) => config.series);
  expect(setOption.mock.calls[0][0].yAxis.scale).toBe(true);
  expect(nav[0].data).toEqual([990, 1045]);
  expect(risk).toHaveLength(1);
  expect(fees[0].data).toHaveLength(60);
  expect(fees[0].data[59].value).toBe(51.44);
});

it("plots drawdown for option reports with equity and no drawdown column", () => {
  const [, risk] = renderSeries(makeRun({
    run_card: { backtest: { initial_cash: 100 } },
    artifacts_equity_csv: [
      { timestamp: "2025-01-02", equity: "90" },
      { timestamp: "2025-01-03", equity: "95" },
      { timestamp: "2025-01-06", equity: "" },
      { timestamp: "2025-01-07", equity: "110" },
    ],
  }));
  expect(risk[0].data).toEqual([expect.closeTo(-0.1), expect.closeTo(-0.05), null, 0]);
  expect(risk).toHaveLength(1);
});
