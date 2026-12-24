import { useState } from "react";
import { fireEvent, render, screen, act } from "@testing-library/react";
import { request } from "@/lib/api";
import { aligned, Sectors, volatility } from "../Sectors";
import { Assign, Evidence, type Entry } from "../Evidence";
import { Scenarios } from "../Scenarios";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));

const bars = Array.from({ length: 21 }, (_, i) => ({ trade_date: "2026-11-" + String(i + 1).padStart(2, "0"), close: 100 }));
it("counts distinct ETFs sharing both dates, keeps flat prices and rejects disordered or short windows", () => {
  const row = { symbol: "XLK.US", bars };
  const group = aligned([row, row, { symbol: "XLF.US", bars },
    { symbol: "XLE.US", bars: [bars[0], bars[20]] }, { symbol: "XLB.US", bars: [bars[19], bars[19]] }]);
  expect([...group.keys()]).toEqual(["XLK.US", "XLF.US"]);
  expect(volatility(row)).toBe(0);
  expect(volatility({ ...row, bars: bars.slice(1) })).toBeUndefined();
  expect(volatility({ ...row, bars: [...bars].reverse() })).toBeUndefined();
});

it("only polls on request and stops polling when the panel closes", async () => {
  vi.useFakeTimers();
  vi.mocked(request).mockResolvedValue({ data: {} });
  try {
    const view = render(<Sectors/>);
    await act(() => vi.advanceTimersByTimeAsync(60000));
    expect(request).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole("checkbox"));
    await act(() => vi.advanceTimersByTimeAsync(60000));
    expect(request).toHaveBeenCalledTimes(4);
    view.unmount();
    await vi.advanceTimersByTimeAsync(60000);
    expect(request).toHaveBeenCalledTimes(4);
  } finally { vi.useRealTimers(); }
});

it("requires explicit assumptions and applies the selected EPS and multiple to the same close", () => {
  const ask = vi.fn();
  render(<Scenarios symbol="AAPL.US" date="2026-11-21" currency="USD" close={100} ask={ask}/>);
  fireEvent.click(screen.getByText("Hypothetical valuation"));
  const [eps, pe] = screen.getAllByRole("spinbutton");
  fireEvent.change(eps, { target: { value: "-4" } });
  fireEvent.change(pe, { target: { value: "20" } });
  expect(screen.queryByRole("table")).toBeNull();
  fireEvent.change(eps, { target: { value: "5" } });
  fireEvent.click(screen.getByRole("button", { name: /EPS 6 × P\/E 24 / }));
  expect(screen.getByRole("status")).toHaveTextContent("144 USD (+44%)");
  expect(ask).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Ask Agent" }));
  expect(ask.mock.calls[0][0]).toContain("2026-11-21");
});

it("moves a saved item between sides and quotes its source only in an explicit draft", () => {
  const ask = vi.fn();
  function Board() {
    const [entries, change] = useState<Entry[]>([]);
    return <Evidence entries={entries} change={change} ask={ask}>
      <Assign fact={{ symbol: "ABC.US", text: "Source headline", url: "https://example.org/story" }}/>
    </Evidence>;
  }
  const page = render(<Board/>);
  for (const name of ["Bull case", "Bear case"]) fireEvent.click(screen.getByRole("button", { name }));
  fireEvent.click(page.container.querySelector("summary")!);
  expect(screen.getAllByRole("link")).toHaveLength(1);
  expect(ask).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Ask Agent" }));
  expect(ask.mock.calls[0][0]).toContain('Bear case · ABC.US · "Source headline" · https://example.org/story');
  fireEvent.click(screen.getByRole("button", { name: "Remove · ABC.US" }));
  expect(screen.queryByRole("link")).toBeNull();
});
