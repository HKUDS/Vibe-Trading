import { render, screen, fireEvent } from "@testing-library/react";
import { AccountHistory } from "../AccountHistory";

const money = new Intl.NumberFormat("en", {style:"currency",currency:"USD"});
const points = [{at:"2026-01-01",nav:100}, {at:"2026-01-02",nav:110}, {at:"2026-01-03",nav:120}];

it("keeps the history inspector usable when a replacement series is shorter", () => {
  const {rerender} = render(<AccountHistory points={points} money={money} label="Sample" />);
  fireEvent.change(screen.getByRole("slider"), {target:{value:"2"}});
  rerender(<AccountHistory points={points.slice(0,1)} money={money} label="Sample" />);
  expect(screen.getByRole("slider")).toHaveValue("0");
  expect(screen.getByRole("slider")).toHaveAttribute("aria-valuetext", expect.stringContaining("2026-01-01"));
});

it("shows an empty state without rendering non-finite chart labels", () => {
  const {container,rerender} = render(<AccountHistory points={[]} money={money} label="Sample" />);
  expect(screen.queryByRole("slider")).toBeNull();
  rerender(<AccountHistory points={[{at:"2026-01-01",nav:null},{at:"2026-01-02",nav:null}]} money={money} label="Sample" />);
  expect(container.textContent).not.toMatch(/Infinity|NaN|∞/);
});
