import { fireEvent, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import { CandlestickChart } from "../CandlestickChart";

const chart = vi.hoisted(() => ({ setOption: vi.fn(), getOption: vi.fn() }));
vi.mock("@/lib/chart-lifecycle", () => ({ mountChart: () => ({ chart, dispose: vi.fn() }) }));

it("initializes a fresh zoom on remount before ECharts has an option", () => {
  chart.getOption.mockReturnValue(undefined);
  const data = [{ time: "2026-01-01", open: 1, high: 2, low: 1, close: 2, volume: 1 }];
  render(<StrictMode><CandlestickChart data={data} /></StrictMode>);
  fireEvent.click(screen.getByRole("button", { name: /macd/i }));
  expect(chart.setOption.mock.calls.at(-1)![0].dataZoom[0]).toMatchObject({ start: 0, end: 100 });
});

it("preserves zoom, MACD warmup gaps and the original OHLC values", () => {
  const data = Array.from({ length: 40 }, (_, i) => ({
    time: String(i), open: 10, close: 12, low: 9, high: 13, volume: 2,
  }));
  render(<CandlestickChart data={data} />);
  chart.getOption.mockReturnValue({ dataZoom: [{ start: 20, end: 80 }] });
  fireEvent.click(screen.getByRole("button", { name: /macd/i }));
  const option = chart.setOption.mock.calls.at(-1)![0];
  expect(option.dataZoom[0]).toMatchObject({ start: 20, end: 80 });
  expect(option.series.find((s: {name: string}) => s.name === "MACD").data[0].value).toBeNull();
  const tooltip = option.tooltip.formatter([
    { axisValue: "1", dataIndex: 1, seriesName: "K", value: [1, 10, 12, 9, 13] },
    { seriesName: "<custom>", value: "-" },
  ]);
  expect(tooltip).toContain("O: 10.00");
  expect(tooltip).not.toMatch(/NaN|<custom>/);
  fireEvent.click(screen.getByRole("button", { name: "1M" }));
  expect(chart.setOption.mock.calls.at(-1)![0].dataZoom[0].end).toBe(100);
});

it("distinguishes absent volume from zero and retains small quotes", () => {
  render(<CandlestickChart data={[{ time: "2026-01-01", open: 0.0003, close: 0.0004, low: 0.0002, high: 0.0005, volume: null }]} />);
  const format = chart.setOption.mock.calls.at(-1)![0].tooltip.formatter;
  expect(format([{ seriesName: "Vol", value: null }])).toContain("Vol: —");
  expect(format([{ seriesName: "Vol", value: 0 }])).toContain("Vol: 0");
  expect(format([{ seriesName: "K", value: [], dataIndex: 0 }])).toContain("O: 0.0003");
});
