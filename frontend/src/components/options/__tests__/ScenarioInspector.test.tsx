import { fireEvent, render, screen } from "@testing-library/react";
import { ScenarioInspector } from "../ScenarioInspector";

it("reads a full-resolution mark and delta at the same scenario without interpolating a missing value", () => {
  const spot = Array.from({ length: 201 }, (_, i) => i);
  const grid = { spot, iv_values: [0.1, 0.3], pnl: [spot, []], delta_to_baseline: [spot.map(x => x - 1), []] };
  const view = render(<ScenarioInspector grid={grid} />);
  expect(screen.getByRole("status")).toHaveTextContent("P&L · —");
  const [price, vol] = screen.getAllByRole("slider");
  fireEvent.change(price, { target: { value: "1" } });
  fireEvent.change(vol, { target: { value: "0" } });
  expect(vol).toHaveAttribute("aria-valuetext", "10%");
  expect(screen.getByRole("status")).toHaveTextContent("P&L · 1P&L delta · 0");
  view.rerender(<ScenarioInspector grid={{ spot: [55], iv_values: [0.2], pnl: [[-3]] }} />);
  expect(price).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("P&L · -3");
});
