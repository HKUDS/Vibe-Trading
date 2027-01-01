import { render } from "@testing-library/react";
import { CorrelationMatrix } from "../CorrelationMatrix";

const captured = vi.hoisted(() => ({ option: null as any }));
vi.mock("@/hooks/useChartLifecycle", () => ({
  useChartLifecycle: (_ref: unknown, build: () => unknown) => { captured.option = build(); },
}));

it("keeps unknown cells distinct from measured zero in labels and escaped tooltips", () => {
  render(<CorrelationMatrix labels={["<A>", "B", "C"]} matrix={[
    [1, null, 0], [null, 1, 0.5], [0, 0.5, 1],
  ]} />);
  const option = captured.option;
  const series = option.series[0];
  const unknown = series.data.find((d: any) => d.value[0] === 1 && d.value[1] === 0);
  const zero = series.data.find((d: any) => d.value[0] === 2 && d.value[1] === 0);
  expect(series.label.formatter(unknown)).toBe("—");
  expect(series.label.formatter(zero)).toBe("0.00");
  expect(unknown.itemStyle.opacity).toBeLessThan(1);
  expect(option.tooltip.formatter({ data: unknown })).toContain("undefined");
  expect(option.tooltip.formatter({ data: unknown })).toContain("&lt;A&gt;");
  expect(option.tooltip.formatter({ data: zero })).toContain("0.0000");
});

it("does not round near-perfect or weak measured pairs to a boundary", () => {
  render(<CorrelationMatrix labels={["A", "B", "C"]} matrix={[
    [1, -0.9994, 0.003], [-0.9994, 1, 0.9951], [0.003, 0.9951, 1],
  ]} />);
  const { data, label } = captured.option.series[0];
  expect(data.slice(0, 3).map(label.formatter)).toEqual(["1.00", "-0.9994", "0.0030"]);
  expect(label.formatter(data[5])).toBe("0.9951");
});

it("preserves values that still round to the boundary at four decimals", () => {
  render(<CorrelationMatrix labels={["A", "B"]} matrix={[[1, 0.00001], [0.00001, 1]]} />);
  const { series, tooltip } = captured.option;
  const cell = series[0].data[1];
  expect(series[0].label.formatter(cell)).toBe("0.00001");
  expect(tooltip.formatter({ data: cell })).toContain("0.00001");
});
