import { IndexRefreshToggle } from "../../IndexRefreshToggle";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { request } from "@/lib/api";
import { MarketPulse } from "../MarketPulse";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));

it("loads on demand and keeps each index's own observed dates", async () => {
  const day = (offset: number) => new Date(Date.now() - offset * 86400000).toISOString().slice(0, 10);
  const bar = (offset: number, close: number) => ({ trade_date: day(offset) + "T00:00:00", close });
  vi.mocked(request).mockResolvedValueOnce({ data: {
    "000300.SH": [bar(2, 100), bar(1, 105)], "^HSI": [bar(4, 100), bar(3, 99)],
    "^GSPC": [bar(2, 100), bar(2, 110)],
  } }).mockRejectedValueOnce(new Error("provider details"));
  render(<MarketPulse />);
  expect(request).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Market pulse" }));
  expect(await screen.findByText("+5.00%")).toBeVisible();
  expect(screen.getByText(day(4) + " → " + day(3))).toBeVisible();
  expect(screen.getByText("No daily closes in this period")).toBeVisible();
  expect(request).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(await screen.findByText("Price source unavailable")).toBeVisible();
  expect(screen.queryByText("+5.00%")).toBeNull();
});

it("aborts the pending read on collapse and ignores a late response", async () => {
  vi.mocked(request).mockReturnValueOnce(new Promise(() => {}));
  render(<MarketPulse />);
  const button = screen.getByRole("button", { name: "Market pulse" });
  fireEvent.click(button);
  const signal = vi.mocked(request).mock.calls.at(-1)![1]!.signal;
  fireEvent.click(button);
  expect(signal?.aborted).toBe(true);
  expect(screen.queryByRole("status")).toBeNull();
});

it("fills a draft from the chosen index's actual observation window", async () => {
  const day = (offset: number) => new Date(Date.now() - offset * 86400000).toISOString().slice(0, 10);
  const onAsk = vi.fn();
  vi.mocked(request).mockResolvedValueOnce({ data: {
    "^HSI": [6, 4, 3].map(offset => ({ trade_date: day(offset), close: offset * 10 })),
  } });
  render(<MarketPulse onAsk={onAsk} />);
  fireEvent.click(screen.getByRole("button", { name: "Market pulse" }));
  fireEvent.click(await screen.findByRole("button", { name: /Ask Agent.*HSI/ }));
  expect(onAsk).toHaveBeenCalledWith(expect.stringContaining(day(6) + " · 60 → " + day(3) + " · 30"));
  expect(onAsk).toHaveBeenCalledWith(expect.stringContaining("^HSI"));
});

it("loads clocks and public sources on demand and clears articles on a symbol change", async () => {
  vi.mocked(request).mockClear()
    .mockResolvedValueOnce({ data: {} })
    .mockResolvedValueOnce({ sessions: [{ market: "hk_equity", state: "break", local_time: "12:30" }] })
    .mockResolvedValueOnce({ articles: [{ title: "Company news", url: "https://example.org/news", source: "Wire" }] })
    .mockResolvedValueOnce({ filings: [{ form: "8-K", date: "2026-10-30", url: "https://www.sec.gov/Archives/abc" }] });
  render(<MarketPulse />);
  fireEvent.click(screen.getByRole("button", { name: "Market pulse" }));
  expect(request).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Market details" }));
  const input = await screen.findByLabelText("Symbol");
  expect(await screen.findByText("12:30")).toBeVisible();
  fireEvent.change(input, { target: { value: "aapl" } });
  fireEvent.click(screen.getByText("Market news"));
  expect(await screen.findByText("Company news")).toBeVisible();
  fireEvent.change(input, { target: { value: "00700.HK" } });
  expect(screen.queryByText("Company news")).toBeNull();
  expect(screen.getByText("SEC filing dates")).toBeDisabled();
  fireEvent.change(input, { target: { value: "MSFT" } });
  fireEvent.click(screen.getByText("SEC filing dates"));
  expect(await screen.findByText("MSFT · 8-K")).toBeVisible();
  expect(request).toHaveBeenLastCalledWith("/api/market/filings?symbol=MSFT", expect.anything(), 30000);
});

it("renders real daily candles and falls back to closes for an inconsistent range", async () => {
  const days = [4, 3, 2].map(i => new Date(Date.now() - i * 86400000).toISOString().slice(0, 10));
  const rows = days.map((trade_date, i) => ({ trade_date, open: 10, high: 12, low: 8, close: 9 + i }));
  vi.mocked(request).mockResolvedValueOnce({ data: {
    "^HSI": rows, "^GSPC": [rows[0], { ...rows[1], low: 11 }, rows[2]],
  } });
  render(<MarketPulse onAsk={vi.fn()}/>);
  fireEvent.click(screen.getByRole("button", { name: "Market pulse" }));
  const valid = await screen.findByRole("button", { name: /Ask Agent.*HSI/ });
  expect(valid.querySelectorAll("rect")).toHaveLength(3);
  expect(valid.querySelector("title")).toHaveTextContent(days[0] + " · O 10 · H 12 · L 8 · C 9");
  expect(screen.getByRole("button", { name: /Ask Agent.*GSPC/ }).querySelector("polyline")).toBeTruthy();
});

it("refreshes by default and remembers when automatic index updates are disabled", async () => {
  vi.useFakeTimers();
  try {
    vi.mocked(request).mockClear().mockResolvedValue({ data: {} });
    const view = render(<><MarketPulse /><IndexRefreshToggle /></>);
    const open = () => fireEvent.click(screen.getByRole("button", { name: "Market pulse" }));
    const toggle = () => screen.getByRole("button", { name: /Auto/ });
    const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    open();
    await advance(0);
    expect(toggle()).toHaveAttribute("aria-pressed", "true");
    await advance(60000);
    expect(request).toHaveBeenCalledTimes(2);
    fireEvent.click(toggle());
    expect(localStorage.getItem("vibe-index-refresh")).toBe("off");
    view.unmount();
    render(<><MarketPulse /><IndexRefreshToggle /></>);
    open();
    await advance(0);
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    await advance(120000);
    expect(request).toHaveBeenCalledTimes(3);
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await advance(0);
    expect(request).toHaveBeenCalledTimes(4);
    fireEvent.click(toggle());
  } finally { vi.useRealTimers(); }
});
