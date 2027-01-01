import { act, renderHook } from "@testing-library/react";
import { marketRead, useMarketRefresh } from "../marketReads";

it("shares requests until the last reader cancels and permits immediate retry", async () => {
  const a = new AbortController(), b = new AbortController();
  const fetcher = vi.fn((signal: AbortSignal) => new Promise((_, reject) =>
    signal.addEventListener("abort", () => reject(signal.reason))));
  const first = marketRead("x", a.signal, fetcher);
  const second = marketRead("x", b.signal, fetcher);
  expect(fetcher).toHaveBeenCalledTimes(1);
  a.abort();
  expect(fetcher.mock.calls[0][0].aborted).toBe(false);
  b.abort();
  const retry = marketRead("x", new AbortController().signal, async () => 3);
  expect((await Promise.allSettled([first, second])).every(r => r.status === "rejected")).toBe(true);
  expect(await retry).toBe(3);
});

it("reuses only complete public snapshots for 30 seconds and bypasses on manual refresh", async () => {
  vi.useFakeTimers();
  try {
    const get = vi.fn(async () => 1).mockResolvedValueOnce(0);
    const load = (mode: "overview" | "refresh" = "overview") =>
      marketRead("public", new AbortController().signal, get, mode, Boolean);
    expect(await load()).toBe(0);
    expect(await load()).toBe(1);
    await load();
    expect(get).toHaveBeenCalledTimes(2);
    await load("refresh");
    vi.advanceTimersByTime(30001);
    await load();
    expect(get).toHaveBeenCalledTimes(4);
  } finally { vi.useRealTimers(); }
});

it("suspends hidden polling and catches up once on return", () => {
  vi.useFakeTimers();
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  try {
    const update = vi.fn();
    const before = vi.getTimerCount();
    const { unmount } = renderHook(() => useMarketRefresh(true, update));
    expect(vi.getTimerCount()).toBe(before);
    act(() => vi.advanceTimersByTime(120000));
    expect(update).not.toHaveBeenCalled();
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event("visibilitychange"));
    window.dispatchEvent(new Event("online"));
    expect(update).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(before + 1);
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    expect(vi.getTimerCount()).toBe(before);
    unmount();
    vi.advanceTimersByTime(60000);
    expect(update).toHaveBeenCalledTimes(1);
  } finally { hidden.mockRestore(); vi.useRealTimers(); }
});
