import { render } from "@testing-library/react";
import { MiniEquityChart } from "../MiniEquityChart";

const captured = vi.hoisted(() => vi.fn());
vi.mock("@/hooks/useChartLifecycle", () => ({
  useChartLifecycle: (_ref: unknown, build: () => unknown) => captured(build()),
}));

it("keeps benchmark observations on their original dates and removes an absent series", () => {
  const data = ["100", "", "0"].map((benchmark_equity, i) => ({ time: String(i), equity: 101, benchmark_equity }));
  const view = render(<MiniEquityChart data={data} />);
  expect(captured).toHaveBeenLastCalledWith(expect.objectContaining({
    series: [expect.anything(), expect.objectContaining({ data: [100, null, 0], connectNulls: false })],
  }));
  view.rerender(<MiniEquityChart data={data.map(row => ({ ...row, benchmark_equity: null }))} />);
  expect(captured).toHaveBeenLastCalledWith(expect.objectContaining({ series: [expect.anything()] }));
});
