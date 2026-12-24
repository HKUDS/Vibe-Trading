import { fireEvent, render, screen } from "@testing-library/react";
import { LiveObservations } from "../LiveObservations";

const a = { symbol: "A", source: "local", currency: "USD", start: "2026-01-05", end: "2026-01-08",
  dates: ["2026-01-05", "2026-01-06", "2026-01-08"], closes: [10, 20, 22] };

it("uses only shared trading dates and keeps local quote currencies", async () => {
  const b = { ...a, symbol: "B", currency: "HKD", start: "2026-01-06",
    dates: ["2026-01-06", "2026-01-07", "2026-01-08"], closes: [40, 38, 32] };
  render(<LiveObservations series={[a, b]} />);
  fireEvent.click(screen.getByText(/Closing prices · Period change/));
  const slider = await screen.findByRole("slider");
  expect(slider).toHaveAttribute("max", "1");
  expect(screen.getByText("20 → 22 USD")).toBeVisible();
  expect(screen.getByText("+10%")).toBeVisible();
  expect(screen.getByText("-20%")).toBeVisible();
  fireEvent.change(slider, { target: { value: "0" } });
  expect(screen.getByText("40 → 40 HKD")).toBeVisible();
});

it("does not invent dates for old receipts or accept a malformed date axis", () => {
  const view = render(<LiveObservations series={[{ ...a, dates: undefined }]} />);
  expect(screen.queryByText(/Period change/)).toBeNull();
  view.rerender(<LiveObservations series={[{ ...a, dates: [a.start, a.start, a.end] }]} />);
  expect(screen.queryByText(/Period change/)).toBeNull();
});

vi.mock("../../charts/CandlestickChart", () => ({
  CandlestickChart: ({ data }: { data: unknown[] }) => <output>{JSON.stringify(data)}</output>,
}));

it("opens only matching recorded candles on demand, even without a shared interval", async () => {
  const bars = a.dates.map((time, i) => ({ time, open: 10, low: 9, high: 23, close: a.closes[i], volume: null }));
  render(<LiveObservations series={[{ ...a, bars }, { ...a, symbol: "B", bars, start: "2026-01-07", dates: ["2026-01-07", a.end], closes: [10, 22] }]} />);
  fireEvent.click(screen.getByText(/Closing prices · Period change/));
  const button = await screen.findByRole("button", { name: /Candlesticks/ });
  expect(screen.queryByRole("status")).toBeNull();
  fireEvent.click(button);
  expect(await screen.findByRole("status")).toHaveTextContent(JSON.stringify(bars));
  fireEvent.click(button);
  expect(screen.queryByRole("status")).toBeNull();
});
