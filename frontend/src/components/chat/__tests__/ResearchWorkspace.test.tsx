import { fireEvent, render, screen, within } from "@testing-library/react";
import { api, request } from "@/lib/api";
import { ResearchWorkspace } from "../ResearchWorkspace";
import { LiveObservations } from "../LiveObservations";

vi.mock("@/lib/api", () => ({ api: { getPortfolio: vi.fn() }, request: vi.fn() }));

const ask = vi.fn();
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const day = (ago: number) => new Date(Date.now() - ago * 86400000).toISOString().slice(0, 10);
const bars = [5, 3, 1].map(i => ({ trade_date: day(i), close: 100 + i }));
function page(session = "a") {
  return <ResearchWorkspace session={session} ask={ask}><div /></ResearchWorkspace>;
}
beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
});

it("loads the saved snapshot only on demand, routes only verified tickers and drafts the selected range", async () => {
  vi.mocked(api.getPortfolio).mockResolvedValue({ status: "ok", snapshot: {
    created_at: "2026-10-01", complete: false, includes_test_data: true, positions: [
      { symbol: "AAPL", listing_symbol: "AAPL.US", quantity: 2500, broker: "private" },
      { symbol: "UNKNOWN", listing_symbol: null },
    ],
  } } as Awaited<ReturnType<typeof api.getPortfolio>>);
  vi.mocked(request).mockResolvedValueOnce({ data: { "AAPL.US": bars, _provenance: { "AAPL.US": { source: "feed", quote_currency: "USD" } } } });
  const view = render(page());
  fireEvent.click(button("Research workspace"));
  expect(api.getPortfolio).not.toHaveBeenCalled();
  fireEvent.click(button("Holdings"));
  expect(await screen.findByText("Test data")).toBeVisible();
  expect(screen.getByText("Partially updated")).toBeVisible();
  expect(button(/UNKNOWN/)).toBeDisabled();
  expect(request).not.toHaveBeenCalled();
  fireEvent.click(button(/AAPL.US/));
  const slider = await screen.findByRole("slider", { name: "Closing prices" });
  expect(JSON.parse(String(vi.mocked(request).mock.calls[0][1]?.body)).codes).toEqual(["AAPL.US"]);
  fireEvent.click(button("Pin price"));
  fireEvent.change(slider, { target: { value: "0" } });
  expect(ask).not.toHaveBeenCalled();
  fireEvent.click(button(/Ask Agent/i));
  const prompt = ask.mock.calls[0][0];
  expect(prompt).toContain(day(5) + " · 105 → " + day(1) + " · 101");
  expect(prompt).toContain("feed · USD");
  expect(prompt).not.toMatch(/private|2500/);
  expect(localStorage.getItem("research-workspace-layout")).not.toMatch(/AAPL|private|2500/);
  view.rerender(page("b"));
  expect(screen.queryByRole("slider", { name: "Closing prices" })).toBeNull();
  view.rerender(page("a"));
  expect(screen.getByRole("slider", { name: "Closing prices" })).toHaveValue("0");
  fireEvent.click(button(/Ask Agent/i));
  expect(ask.mock.calls.at(-1)?.[0]).toEqual(prompt);
  expect(request).toHaveBeenCalledTimes(1);
});

it("restores order and width, ignores invalid storage and cancels an outgoing lookup", async () => {
  localStorage.setItem("research-workspace-layout", '{"order":["news","news","chart"]}');
  const first = render(page());
  fireEvent.click(button("Research workspace"));
  fireEvent.click(button("Holdings · Move up"));
  fireEvent.change(screen.getByRole("slider"), { target: { value: "54" } });
  first.unmount();
  render(page());
  fireEvent.click(button("Research workspace"));
  expect(screen.getByRole("slider")).toHaveValue("54");
  expect(button("Holdings · Move up")).toBeDisabled();
  vi.mocked(request).mockReturnValueOnce(new Promise(() => {}));
  fireEvent.change(screen.getByPlaceholderText("AAPL.US · 600519.SH"), { target: { value: "abc.us" } });
  fireEvent.click(button("Load"));
  const signal = vi.mocked(request).mock.calls[0][1]?.signal;
  fireEvent.keyDown(button("Load"), { key: "Escape" });
  expect(signal?.aborted).toBe(true);
  expect(button("Research workspace")).toHaveFocus();
});

it("reuses observed session data and a single selected close without refetching", () => {
  render(<ResearchWorkspace session="x" ask={ask}>
    <LiveObservations series={[{ symbol: "ABC.US", closes: [10, 15], dates: [day(3), day(1)], start: day(3), end: day(1), currency: "USD", source: "observed" }]}/>
  </ResearchWorkspace>);
  fireEvent.click(screen.getByRole("figure").querySelector("button")!);
  const panel = within(screen.getByRole("complementary"));
  expect(panel.queryByRole("checkbox", { name: /Auto/ })).toBeNull();
  fireEvent.change(panel.getByRole("slider", { name: "Closing prices" }), { target: { value: "0" } });
  fireEvent.click(panel.getByRole("button", { name: /Ask Agent/i }));
  expect(ask.mock.calls[0][0]).toContain(day(3) + " · 10");
  expect(ask.mock.calls[0][0]).not.toContain(day(1));
  expect(request).not.toHaveBeenCalled();
});

it("docks beside another panel and keeps the split after reopening", () => {
  const view = render(page());
  fireEvent.click(button("Research workspace"));
  const grip = view.container.querySelector<HTMLElement>('[data-panel="news"] span[title]')!;
  const target = view.container.querySelector<HTMLElement>('[data-panel="holdings"]')!;
  const grid = target.parentElement!;
  grid.style.gridTemplateColumns = "250px 250px";
  const old = document.elementFromPoint;
  try {
    document.elementFromPoint = () => target;
    target.getBoundingClientRect = () => new DOMRect(0, 0, 500, 200);
    grip.hasPointerCapture = () => true;
    fireEvent.pointerMove(grip, { clientX: 10, clientY: 100 });
    fireEvent.pointerUp(grip);
    expect(JSON.parse(localStorage.getItem("research-workspace-layout")!)).toMatchObject({
      order: ["chart", "news", "holdings"], pair: 1,
    });
    view.unmount();
    render(page());
    fireEvent.click(button("Research workspace"));
    expect(button("Cycle panel layout")).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(button("Reset view"));
    expect(button("Cycle panel layout")).toHaveAttribute("aria-pressed", "false");
  } finally {
    document.elementFromPoint = old;
  }
});

it("releases a late microphone grant after the workspace is closed", async () => {
  let grant!: (value: MediaStream) => void;
  const stop = vi.fn();
  const audio = new Promise<MediaStream>(resolve => { grant = resolve; });
  const original = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: () => audio } });
  try {
    render(page());
    fireEvent.click(button("Research workspace"));
    fireEvent.click(button("Voice chart"));
    fireEvent.click(button("Research workspace"));
    grant({ getTracks: () => [{ stop }] } as unknown as MediaStream);
    await audio;
    expect(stop).toHaveBeenCalledOnce();
    expect(request).not.toHaveBeenCalled();
  } finally {
    if (original) Object.defineProperty(navigator, "mediaDevices", original);
    else Reflect.deleteProperty(navigator, "mediaDevices");
  }
});

it("keeps the composer mounted while opening the deferred research book", async () => {
  render(<ResearchWorkspace session="draft" ask={ask}>
    <textarea aria-label="Draft" defaultValue="keep this draft" />
  </ResearchWorkspace>);
  const draft = screen.getByLabelText("Draft");
  expect(screen.queryByText("Thesis & valuation")).toBeNull();
  fireEvent.click(button("Research workspace"));
  expect(await screen.findByText("Thesis & valuation")).toBeVisible();
  expect(screen.getByLabelText("Draft")).toBe(draft);
  expect(draft).toHaveValue("keep this draft");
});
