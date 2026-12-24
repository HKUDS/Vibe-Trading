import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { request } from "@/lib/api";
import { Headlines, NewsPage } from "../Headlines";
import { MarketPulse } from "../MarketPulse";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));

const feed = (...names: string[]) => ({ articles: names.map(title => ({
  title, snippet: "Brief " + title, source: "Wire", url: "https://example.org/" + title, published: "2026-11-20T16:00:00Z",
})) });

it("shows three recent headlines, refreshes the list and retains a selected story", async () => {
  vi.useFakeTimers();
  try {
    const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    vi.mocked(request).mockResolvedValueOnce(feed("One", "Two", "Three", "Four"))
      .mockResolvedValueOnce(feed("New", "One", "Two")).mockResolvedValue(feed("Latest"));
    render(<MemoryRouter><Routes>
      <Route path="/" element={<Headlines hidden={false}/>}/>
      <Route path="/news" element={<NewsPage/>}/>
    </Routes></MemoryRouter>);
    await advance(0);
    expect(screen.queryByText("Four")).toBeNull();
    expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();
    await advance(60000);
    expect(screen.getByText("New")).toBeVisible();
    fireEvent.click(screen.getByText("Two"));
    await advance(0);
    expect(screen.getByText("Latest")).toBeVisible();
    expect(screen.getByText("Brief Two")).toBeVisible();
    expect(screen.getByRole("link", { name: "Read original" })).toHaveAttribute("href", "https://example.org/Two");
    fireEvent.click(screen.getByText("Latest"));
    await advance(60000);
    expect(screen.getByText("Brief Latest")).toBeVisible();
  } finally { vi.useRealTimers(); }
});

it("only loads indices when shown and leaves the automatic refresh switch in Settings", async () => {
  const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(360);
  try {
    vi.mocked(request).mockClear().mockResolvedValueOnce(feed("First", "Second")).mockResolvedValue({ data: {} });
    render(<MemoryRouter><MarketPulse overview/></MemoryRouter>);
    expect(await screen.findByText("First")).toBeVisible();
    expect(request).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Market pulse" }));
    expect(screen.queryByText("Second")).toBeNull();
    expect(await screen.findAllByText("No daily closes in this period")).toHaveLength(3);
    expect(screen.queryByRole("button", { name: /Auto/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Market news" }));
    expect(screen.getByText("Second")).toBeVisible();
    expect(request).toHaveBeenCalledTimes(2);
  } finally { width.mockRestore(); }
});
