import { afterEach, describe, expect, it, vi } from "vitest";

async function loadTransport(timeout: string | undefined) {
  vi.stubEnv("VITE_API_TIMEOUT_MS", timeout);
  vi.resetModules();
  return import("../apiTransport");
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("request timeout configuration", () => {
  it.each(["1000", "2147483647"])("accepts the supported delay %s", async (timeout) => {
    const { REQUEST_TIMEOUT_MS } = await loadTransport(timeout);
    expect(REQUEST_TIMEOUT_MS).toBe(Number(timeout));
  });

  it.each([undefined, "0", "-1", "invalid", "Infinity", "2147483648"])(
    "uses the default for an invalid delay %s",
    async (timeout) => {
      const { REQUEST_TIMEOUT_MS } = await loadTransport(timeout);
      expect(REQUEST_TIMEOUT_MS).toBe(120_000);
    },
  );

  it("lets a healthy request finish with an overflowing configuration", async () => {
    vi.useFakeTimers();
    const { fetchWithTimeout } = await loadTransport("2147483648");
    vi.stubGlobal("fetch", vi.fn((_path, options: RequestInit) => new Promise<Response>((resolve, reject) => {
      const timer = setTimeout(() => resolve(new Response("healthy")), 25);
      options.signal?.addEventListener("abort", () => {
        clearTimeout(timer);
        reject(new DOMException("Aborted", "AbortError"));
      }, { once: true });
    })));
    const result = expect(fetchWithTimeout("/healthy", {}, (response) => response.text()))
      .resolves.toBe("healthy");
    await vi.advanceTimersByTimeAsync(25);
    await result;
    expect(vi.getTimerCount()).toBe(0);
  });

  it("still aborts stalled requests at the default deadline after rejecting an overflowing configuration", async () => {
    vi.useFakeTimers();
    const { fetchWithTimeout, RequestTimeoutError } = await loadTransport("2147483648");
    let signal: AbortSignal | undefined;
    vi.stubGlobal("fetch", vi.fn((_path, options: RequestInit) => new Promise<Response>((_resolve, reject) => {
      signal = options.signal as AbortSignal;
      signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    })));
    const result = expect(fetchWithTimeout("/stalled", {}, (response) => response.text()))
      .rejects.toBeInstanceOf(RequestTimeoutError);
    await vi.advanceTimersByTimeAsync(119_999);
    expect(signal?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    await result;
    expect(signal?.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });
});
