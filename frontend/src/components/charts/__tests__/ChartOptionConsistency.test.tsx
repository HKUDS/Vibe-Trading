import { formatBarTime, getBarTimeMode } from "@/lib/barTime";
import { OptionsScenarioMatrix } from "../OptionsScenarioMatrix";
import { WalkForwardChart } from "../WalkForwardChart";
import { EquityChart } from "../EquityChart";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";
import type { Mock } from "vitest";
import { AttributionCumulativeChart } from "../AttributionCumulativeChart";
import { RollingBetaAlphaChart } from "../RollingBetaAlphaChart";
import { OptionsPayoffChart } from "../OptionsPayoffChart";

vi.mock("@/lib/echarts", () => ({
  echarts: { init: vi.fn() },
  CHART_GROUP: "quant-charts",
  connectCharts: vi.fn(),
}));

import { echarts } from "@/lib/echarts";

interface FakeChart {
  setOption: Mock;
  resize: Mock;
  dispose: Mock;
  group: string;
}

interface SeriesSlice {
  name?: string;
  itemStyle?: { color?: string };
  lineStyle?: { color?: string };
}

const charts: FakeChart[] = [];

function lastOption(): Record<string, unknown> {
  const chart = charts[charts.length - 1];
  const call = chart.setOption.mock.calls[chart.setOption.mock.calls.length - 1];
  return call[0] as Record<string, unknown>;
}

beforeEach(() => {
  charts.length = 0;
  vi.mocked(echarts.init).mockImplementation((() => {
    const chart: FakeChart = { setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn(), group: "" };
    charts.push(chart);
    return chart;
  }) as unknown as typeof echarts.init);
});

describe("legend swatch colors stay in sync with line colors", () => {
  it("AttributionCumulativeChart sets itemStyle color equal to lineStyle color on every series", () => {
    render(
      <AttributionCumulativeChart
        data={[
          { date: "2024-01-01", portfolio: 0.01, benchmark: 0.008, active: 0.002 },
          { date: "2024-01-02", portfolio: 0.02, benchmark: 0.015, active: 0.005 },
        ]}
      />,
    );

    const series = lastOption().series as SeriesSlice[];
    expect(series).toHaveLength(3);
    for (const entry of series) {
      expect(entry.itemStyle?.color).toBeDefined();
      expect(entry.itemStyle?.color).toBe(entry.lineStyle?.color);
    }
  });

  it("RollingBetaAlphaChart sets itemStyle color equal to lineStyle color on every series", () => {
    render(
      <RollingBetaAlphaChart
        data={[
          { date: "2024-01-01", beta: 0.2, alpha_annualized: -0.04 },
          { date: "2024-01-02", beta: 0.3, alpha_annualized: -0.05 },
        ]}
      />,
    );

    const series = lastOption().series as SeriesSlice[];
    expect(series).toHaveLength(2);
    for (const entry of series) {
      expect(entry.itemStyle?.color).toBeDefined();
      expect(entry.itemStyle?.color).toBe(entry.lineStyle?.color);
    }
  });

  it("OptionsPayoffChart pins the spot axis to the data extents and syncs the legend color", () => {
    render(
      <OptionsPayoffChart
        curve={{ spot: [80, 90, 100, 110, 120], pnl: [-120, -60, 40, 140, 240] }}
        entrySpot={100}
        breakevens={[96]}
      />,
    );

    const option = lastOption();
    const xAxis = option.xAxis as { min?: unknown; max?: unknown };
    expect(xAxis.min).toBe("dataMin");
    expect(xAxis.max).toBe("dataMax");

    const pnlSeries = (option.series as SeriesSlice[])[0];
    expect(pnlSeries.itemStyle?.color).toBeDefined();
    expect(pnlSeries.itemStyle?.color).toBe(pnlSeries.lineStyle?.color);
  });

  it("OptionsPayoffChart overlays backend alternative curves on the shared spot grid", () => {
    const comparisonCurves = [
      { label: "Strategy B", curve: { spot: [80, 100, 120], pnl: [-20, 10, 30] } },
    ];
    render(
      <OptionsPayoffChart
        curve={{ spot: [80, 100, 120], pnl: [-10, 20, 40] }}
        entrySpot={100}
        breakevens={[96]}
        comparisonCurves={comparisonCurves}
      />,
    );

    const option = lastOption();
    const series = option.series as Array<{ name?: string; data?: [number, number][]; lineStyle?: { color?: string } }>;
    expect(series.find((entry) => entry.name === "Strategy B")?.data).toEqual([
      [80, -20],
      [100, 10],
      [120, 30],
    ]);
    const baseColor = series[0].lineStyle?.color;
    const comparisonColor = series.find((entry) => entry.name === "Strategy B")?.lineStyle?.color;
    expect(comparisonColor).toBeDefined();
    expect(comparisonColor).not.toBe(baseColor);
    expect((option.legend as { data: string[] }).data).toContain("Strategy B");
  });
});

it("leaves empty equity and drawdown cells as gaps and omits unavailable minima", () => {
  const blank = { time: "2026-01-01", equity: " ", drawdown: "" };
  const { rerender } = render(<EquityChart data={[blank, { ...blank, time: "2026-01-02", equity: "0", drawdown: "-0.125" }]} />);
  expect(lastOption().series).toMatchObject([
    { data: [null, 0] },
    { data: [null, -12.5], markLine: { data: [{ yAxis: -12.5 }] } },
  ]);
  rerender(<EquityChart data={[blank, { ...blank, time: "2026-01-02", drawdown: "NaN" }]} />);
  expect(lastOption().series).toMatchObject([{ data: [null, null] }, { markLine: undefined }]);
});

it("distinguishes a missing payoff from break-even", () => {
  render(<OptionsPayoffChart curve={{ spot: [80, 90, 100], pnl: [-1, 0] }} entrySpot={90} breakevens={[90]} />);
  expect((lastOption().series as SeriesSlice[])[0]).toMatchObject({ data: [[80, -1], [90, 0], [100, null]] });
});

it("keeps sub-cent scenario losses in the heatmap", () => {
  render(<OptionsScenarioMatrix grid={{ spot: [90], iv_values: [0.2], pnl: [[-0.001]] }} />);
  expect(lastOption().series).toMatchObject([{ data: [[0, 0, -0.001]] }]);
});

it("leaves unreported walk-forward statistics blank", () => {
  const row = { window: 1, start: "2026-01-01", end: "2026-01-02", return: NaN, sharpe: NaN, max_dd: 0, win_rate: 0, trades: 0 };
  render(<WalkForwardChart windows={[row]} />);
  expect(lastOption().series).toMatchObject([{ data: [null] }, { data: [null] }]);
});

it("uses the selected clock for attribution tooltips without moving the source dates", () => {
  const date = "2026-01-05T09:30:00-05:00";
  render(<AttributionCumulativeChart data={[{ date, portfolio: 0, benchmark: 0, active: 0 }]} />);
  const option = lastOption();
  expect(option.xAxis).toMatchObject({ data: [date] });
  const tooltip = option.tooltip as { formatter: (items: unknown[]) => string };
  expect(tooltip.formatter([{ dataIndex: 0 }])).toContain(formatBarTime(date, getBarTimeMode()));
});
