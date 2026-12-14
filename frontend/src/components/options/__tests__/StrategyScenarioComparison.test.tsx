import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { OptionsPayoffRequest, OptionsPayoffResponse } from "@/lib/options";
import { StrategyScenarioComparison } from "../StrategyScenarioComparison";


vi.mock("@/components/charts/OptionsScenarioMatrix", () => ({
  OptionsScenarioMatrix: ({ grid }: { grid: unknown }) => <pre>{JSON.stringify(grid)}</pre>,
}));

const legs = [{ option_type: "call" as const, strike: 100, qty: 1, premium: 5 }];
const request: OptionsPayoffRequest = {
  label: "Current strategy",
  legs,
  alternatives: [
    { label: "Strategy 1", legs: [{ ...legs[0], strike: 105 }] },
    { label: "Strategy 2", legs: [{ ...legs[0], strike: 110 }] },
  ],
  entry_spot: 100,
  expiry_days: 30,
  volatility: 0.3,
  spot_min: 80,
  spot_max: 120,
  spot_points: 21,
};

function output(body = request): OptionsPayoffResponse {
  const row = (value: number) => ({
    status: "ok" as const, inputs: {}, summary: { entry_cost: value }, greeks: {}, limitations: [],
    expiry_curve: { spot: [100, 110], pnl: [value, value + 1] },
    scenario_grid: { spot: [100, 110], iv_values: [0.3], pnl: [[value, value + 1]] },
  });
  return { ...row(0), alternatives: body.alternatives?.map(({ label }, i) => ({
    ...row(10 * (i + 1)), label,
  })) } as OptionsPayoffResponse;
}

function openComparison() {
  fireEvent.click(screen.getByRole("button", { name: /spot/i }));
}

it("switches among six strategies on the completed grid without another request", () => {
  const many = { ...request, alternatives: Array.from({ length: 5 }, (_, i) => ({ label: "Strategy " + i, legs })) };
  const fetch = vi.spyOn(globalThis, "fetch");
  render(<StrategyScenarioComparison request={many} payoff={output(many)} />);
  openComparison();
  const base = screen.getByLabelText("Base");
  expect(within(base).getAllByRole("option")).toHaveLength(6);
  fireEvent.change(base, { target: { value: "5" } });
  expect(screen.getByTestId("scenario-delta")).toHaveTextContent("-40,-40");
  expect(screen.getByTestId("scenario-raw")).toHaveTextContent("10,11");
  expect(fetch).not.toHaveBeenCalled();
  fetch.mockRestore();
});

it("hides stale comparisons for failed or unaligned saved results", () => {
  const view = render(<StrategyScenarioComparison request={request} payoff={output()} />);
  openComparison();
  expect(screen.getByTestId("comparison-export")).toBeInTheDocument();
  const old = output();
  old.alternatives![0].scenario_grid!.spot = [99, 110];
  view.rerender(<StrategyScenarioComparison request={request} payoff={old} />);
  expect(screen.getByRole("alert")).toBeInTheDocument();
  expect(screen.queryByTestId("comparison-export")).toBeNull();
  const failed = output();
  failed.alternatives![0].status = "error";
  view.rerender(<StrategyScenarioComparison request={request} payoff={failed} />);
  expect(screen.queryByTestId("scenario-delta")).toBeNull();
});

it("keeps older grids without deltas usable but refuses a partial stored delta", () => {
  const saved = output();
  const view = render(<StrategyScenarioComparison request={request} payoff={saved} />);
  openComparison();
  expect(screen.getByTestId("scenario-delta")).toHaveTextContent("10,10");
  const partial = output();
  partial.comparison = { baseline_index: 0, baseline_name: "Current strategy" };
  partial.alternatives![0].scenario_grid!.delta_to_baseline = [[10]];
  view.rerender(<StrategyScenarioComparison request={request} payoff={partial} />);
  expect(screen.getByRole("alert")).toBeInTheDocument();
  expect(screen.queryByTestId("comparison-export")).toBeNull();
  expect(screen.queryByTestId("scenario-delta")).toBeNull();
});

it("exports a reversed pair with the shared stock and unchanged source request", async () => {
  const blobs: Blob[] = [];
  Object.defineProperty(URL, "createObjectURL", {
    configurable: true,
    value: vi.fn((blob: Blob) => { blobs.push(blob); return "blob:comparison"; }),
  });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  const covered = { ...request, underlying_qty: 1 };

  render(<StrategyScenarioComparison request={covered} payoff={output()} />);
  openComparison();
  await screen.findByTestId("comparison-export");
  fireEvent.change(screen.getByLabelText("Base"), { target: { value: "2" } });
  const exportArea = await screen.findByTestId("comparison-export");
  fireEvent.click(within(exportArea).getByRole("button", { name: /export json/i }));

  await waitFor(() => expect(blobs).toHaveLength(1));
  const document = JSON.parse(await blobs[0].text());
  expect(document.format).toBe("vibe-options-strategy-comparison-v1");
  expect(document.request.baseline_index).toBe(1);
  expect(document.request.underlying_qty).toBe(1);
  expect(document.result.scenario_grid.delta_to_baseline["strategy-1"]).toEqual([[-10, -10]]);
  expect(document.source_request).toEqual(covered);
  expect(document.pair).toEqual({
    baseline_label: "Strategy 2",
    target_label: "Strategy 1",
    target_key: "strategy-1",
  });
  expect(click).toHaveBeenCalledTimes(1);
  click.mockRestore();
});
