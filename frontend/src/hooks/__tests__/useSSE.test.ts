import { renderHook, act } from "@testing-library/react";
import { useSSE } from "../useSSE";

// ── Mock EventSource ──────────────────────────────────────

type ESHandler = (e: MessageEvent) => void;

class MockEventSource {
  url: string;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private listeners = new Map<string, ESHandler[]>();

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  addEventListener(type: string, handler: ESHandler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type)!.push(handler);
  }

  /** Test helper: simulate an event from the server */
  emit(type: string, data: unknown, lastEventId?: string) {
    const event = new MessageEvent(type, { data: JSON.stringify(data) });
    Object.defineProperty(event, "lastEventId", { value: lastEventId || "" });
    const handlers = this.listeners.get(type) || [];
    handlers.forEach((h) => h(event));
  }

  close() {
    this.listeners.clear();
  }

  // ── Static helpers ──
  static instances: MockEventSource[] = [];

  static reset() {
    this.instances = [];
  }

  static get latest(): MockEventSource {
    return this.instances[this.instances.length - 1];
  }
}

beforeEach(() => {
  MockEventSource.reset();
  vi.stubGlobal("EventSource", MockEventSource);
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

// ── Tests ─────────────────────────────────────────────────

describe("useSSE — connect/disconnect", () => {
  it("passes transport IDs for usage deltas and subscribes to waiting_user", () => {
    const { result } = renderHook(() => useSSE());
    const usage = vi.fn(), waiting = vi.fn();
    act(() => result.current.connect("http://test/events", { "item.delta": usage, "run.waiting_user": waiting }));
    act(() => {
      MockEventSource.latest.emit("item.delta", { kind: "run.usage" }, "evt-1");
      MockEventSource.latest.emit("run.waiting_user", { turn_id: "t" }, "evt-2");
    });
    expect(usage).toHaveBeenCalledWith({ kind: "run.usage", _sseEventId: "evt-1" });
    expect(waiting).toHaveBeenCalledWith({ turn_id: "t" });
  });

  it("creates an EventSource on connect", () => {
    const { result } = renderHook(() => useSSE());
    act(() => result.current.connect("http://test/events", {}));
    expect(MockEventSource.instances).toHaveLength(1);
    expect(MockEventSource.latest.url).toBe("http://test/events");
  });

  it("closes previous EventSource on reconnect", () => {
    const { result } = renderHook(() => useSSE());
    const closeSpy = vi.fn();

    act(() => result.current.connect("http://test/events", {}));
    MockEventSource.latest.close = closeSpy;

    act(() => result.current.connect("http://test/events2", {}));
    expect(closeSpy).toHaveBeenCalled();
  });

  it("sets status to connected on open", () => {
    const statuses: string[] = [];
    const { result } = renderHook(() => useSSE());

    act(() => {
      result.current.onStatusChange((s) => statuses.push(s));
      result.current.connect("http://test/events", {});
    });

    act(() => MockEventSource.latest.onopen?.());
    expect(statuses).toContain("connected");
    expect(result.current.getStatus()).toBe("connected");
  });

  it("disconnect closes source and sets disconnected status", () => {
    const statuses: string[] = [];
    const { result } = renderHook(() => useSSE());

    act(() => {
      result.current.onStatusChange((s) => statuses.push(s));
      result.current.connect("http://test/events", {});
    });

    act(() => result.current.disconnect());
    expect(statuses).toContain("disconnected");
    expect(result.current.getStatus()).toBe("disconnected");
  });
});

describe("useSSE — event handling", () => {
  it("dispatches typed events to handlers", () => {
    const textDeltas: unknown[] = [];
    const { result } = renderHook(() => useSSE());

    act(() =>
      result.current.connect("http://test/events", {
        "item.delta": (data) => textDeltas.push(data),
      }),
    );

    act(() => MockEventSource.latest.emit("item.delta", { content: "hello" }));
    expect(textDeltas).toHaveLength(1);
    expect(textDeltas[0]).toEqual({ content: "hello" });
  });

  it("dispatches waiting_user run events", () => {
    const waitingUser = vi.fn();
    const { result } = renderHook(() => useSSE());

    act(() =>
      result.current.connect("http://test/events", {
        "run.waiting_user": waitingUser,
      }),
    );

    const payload = { turn_id: "turn-ask", status: "waiting_user" };
    act(() => MockEventSource.latest.emit("run.waiting_user", payload, "evt-waiting-user"));
    expect(waitingUser).toHaveBeenCalledExactlyOnceWith(payload);
  });

  it("dispatches reasoning progress events", () => {
    const reasoningEvents: unknown[] = [];
    const { result } = renderHook(() => useSSE());

    act(() =>
      result.current.connect("http://test/events", {
        "item.delta": (data) => reasoningEvents.push(data),
      }),
    );

    act(() => MockEventSource.latest.emit("item.delta", { chars: 8 }, "evt-reasoning"));
    expect(reasoningEvents).toEqual([{ chars: 8 }]);
  });

  it("dispatches provider waits separately from transport heartbeats", () => {
    const waiting = vi.fn();
    const heartbeat = vi.fn();
    const { result } = renderHook(() => useSSE());
    act(() => result.current.connect("http://test/events", { "item.delta": waiting, heartbeat }));
    const payload = { attempt_id: "attempt-wait", iter: 1 };
    act(() => {
      MockEventSource.latest.emit("heartbeat", {}, "evt-heartbeat");
      MockEventSource.latest.emit("item.delta", payload, "evt-wait");
      MockEventSource.latest.emit("item.delta", payload, "evt-wait");
    });
    expect(waiting).toHaveBeenCalledExactlyOnceWith(payload);
    expect(heartbeat).toHaveBeenCalledExactlyOnceWith({});
  });

  it("dispatches stream reset events", () => {
    const resetEvents: unknown[] = [];
    const { result } = renderHook(() => useSSE());

    act(() =>
      result.current.connect("http://test/events", {
        "item.delta": (data) => resetEvents.push(data),
      }),
    );

    act(() =>
      MockEventSource.latest.emit(
        "item.delta",
        { reason: "provider_stream_retry" },
        "evt-reset",
      ),
    );
    expect(resetEvents).toEqual([{ reason: "provider_stream_retry" }]);
  });

  it("falls back to message handler for known event types without specific handler", () => {
    const messages: unknown[] = [];
    const { result } = renderHook(() => useSSE());

    act(() =>
      result.current.connect("http://test/events", {
        message: (data) => messages.push(data),
      }),
    );

    // "item.delta" is a known type the hook subscribes to,
    // but no specific handler → falls back to "message"
    act(() => MockEventSource.latest.emit("item.delta", { foo: "bar" }, "evt-1"));
    expect(messages).toHaveLength(1);
  });

  it("handles malformed JSON gracefully", () => {
    const messages: unknown[] = [];
    const { result } = renderHook(() => useSSE());

    act(() =>
      result.current.connect("http://test/events", {
        "item.delta": (data) => messages.push(data),
      }),
    );

    // Emit with raw non-JSON data
    const event = new MessageEvent("item.delta", { data: "not json" });
    Object.defineProperty(event, "lastEventId", { value: "evt-x" });
    const handlers = (MockEventSource.latest as any).listeners.get("item.delta");
    act(() => handlers?.forEach((h: ESHandler) => h(event)));

    expect(messages).toHaveLength(1);
    expect(messages[0]).toEqual({ raw: "not json" });
  });
});

describe("useSSE — deduplication", () => {
  it("deduplicates events by lastEventId", () => {
    const messages: unknown[] = [];
    const { result } = renderHook(() => useSSE({ dedupeCapacity: 10 }));

    act(() =>
      result.current.connect("http://test/events", {
        "item.delta": (data) => messages.push(data),
      }),
    );

    act(() => MockEventSource.latest.emit("item.delta", { n: 1 }, "dup-1"));
    act(() => MockEventSource.latest.emit("item.delta", { n: 2 }, "dup-1")); // duplicate
    act(() => MockEventSource.latest.emit("item.delta", { n: 3 }, "dup-2"));

    expect(messages).toHaveLength(2);
    expect(messages[0]).toEqual({ n: 1 });
    expect(messages[1]).toEqual({ n: 3 });
  });

  it("evicts oldest events when dedup capacity exceeded", () => {
    const messages: unknown[] = [];
    const { result } = renderHook(() => useSSE({ dedupeCapacity: 3 }));

    act(() =>
      result.current.connect("http://test/events", {
        "item.delta": (data) => messages.push(data),
      }),
    );

    // Fill dedup set to capacity (3)
    act(() => MockEventSource.latest.emit("item.delta", { n: 1 }, "a"));
    act(() => MockEventSource.latest.emit("item.delta", { n: 2 }, "b"));
    act(() => MockEventSource.latest.emit("item.delta", { n: 3 }, "c"));

    // Duplicate: should be suppressed
    act(() => MockEventSource.latest.emit("item.delta", { n: 10 }, "a"));
    expect(messages).toHaveLength(3);

    // Adding 4th event → "a" gets evicted → re-emit "a" should pass through
    act(() => MockEventSource.latest.emit("item.delta", { n: 4 }, "d"));
    expect(messages).toHaveLength(4);
    act(() => MockEventSource.latest.emit("item.delta", { n: 5 }, "a"));
    expect(messages).toHaveLength(5);
  });
});

describe("useSSE — exponential backoff", () => {
  it("schedules reconnect with exponential delay on error", () => {
    const reconnects: unknown[] = [];
    const { result } = renderHook(() =>
      useSSE({ initialRetryMs: 100, maxRetryMs: 5000, backoffFactor: 2 }),
    );

    act(() =>
      result.current.connect("http://test/events", {
        reconnect: (data) => reconnects.push(data),
      }),
    );

    // Trigger error → should schedule reconnect
    act(() => MockEventSource.latest.onerror?.());

    expect(reconnects).toHaveLength(1);
    expect(reconnects[0]).toEqual({ attempt: 1, delayMs: 100 });
    expect(result.current.getStatus()).toBe("reconnecting");

    // Advance timer past the delay → should create a new EventSource
    act(() => vi.advanceTimersByTime(150));
    expect(MockEventSource.instances.length).toBeGreaterThan(1);
  });

  it("caps retry delay at maxRetryMs", () => {
    const reconnects: unknown[] = [];
    const { result } = renderHook(() =>
      useSSE({ initialRetryMs: 100, maxRetryMs: 200, backoffFactor: 10 }),
    );

    act(() =>
      result.current.connect("http://test/events", {
        reconnect: (data) => reconnects.push(data),
      }),
    );

    act(() => MockEventSource.latest.onerror?.());
    expect((reconnects[0] as any).delayMs).toBe(100);

    // Trigger another error on the new source
    act(() => vi.advanceTimersByTime(200));
    act(() => MockEventSource.latest.onerror?.());
    // backoff: 100 * 10^1 = 1000, but capped at 200
    expect((reconnects[1] as any).delayMs).toBe(200);
  });
});

describe("useSSE — Last-Event-ID resume", () => {
  it("appends Last-Event-ID to reconnect URL", () => {
    const { result } = renderHook(() => useSSE());

    act(() =>
      result.current.connect("http://test/events", {
        "item.delta": () => {},
      }),
    );

    // Emit an event with lastEventId
    act(() => MockEventSource.latest.emit("item.delta", { n: 1 }, "resume-42"));

    // Trigger reconnect
    act(() => MockEventSource.latest.onerror?.());
    act(() => vi.advanceTimersByTime(2000));

    // The new EventSource should have Last-Event-ID in the URL
    const newUrl = MockEventSource.latest.url;
    expect(newUrl).toContain("Last-Event-ID=resume-42");
  });
});

describe("useSSE — SSE ticket auth (VT-003)", () => {
  afterEach(() => {
    localStorage.clear();
  });

  it("stays synchronous and mints no ticket in dev mode (no stored key)", () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);

    const { result } = renderHook(() => useSSE());
    act(() => result.current.connect("http://test/events", {}));

    expect(fetchSpy).not.toHaveBeenCalled();
    expect(MockEventSource.instances).toHaveLength(1);
    expect(MockEventSource.latest.url).toBe("http://test/events");
  });

  it("mints a single-use ticket and opens the stream with ?ticket= when a key is stored", async () => {
    localStorage.setItem("vibe_trading_api_auth_key", "remote-key");
    const fetchSpy = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ ticket: "SSE-TICKET" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchSpy);

    const { result } = renderHook(() => useSSE());
    await act(async () => {
      result.current.connect("http://test/events", {});
      // Flush the ticket-fetch promise chain before the EventSource is opened.
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      "/auth/sse-ticket",
      expect.objectContaining({ method: "POST" }),
    );
    expect(MockEventSource.instances).toHaveLength(1);
    expect(MockEventSource.latest.url).toContain("ticket=SSE-TICKET");
    // The long-lived key must never appear in the stream URL.
    expect(MockEventSource.latest.url).not.toContain("remote-key");
  });

  it("ignores a ticket that resolves after a newer connection", async () => {
    localStorage.setItem("vibe_trading_api_auth_key", "remote-key");
    const ticketResolvers: Array<(response: Response) => void> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            ticketResolvers.push(resolve);
          }),
      ),
    );

    const { result } = renderHook(() => useSSE());
    act(() => {
      result.current.connect("http://test/session-a/events", {});
      result.current.connect("http://test/session-b/events", {});
    });

    await act(async () => {
      ticketResolvers[1](
        new Response(JSON.stringify({ ticket: "TICKET-B" }), { status: 200 }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });
    await act(async () => {
      ticketResolvers[0](
        new Response(JSON.stringify({ ticket: "TICKET-A" }), { status: 200 }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(MockEventSource.instances).toHaveLength(1);
    expect(MockEventSource.latest.url).toContain("session-b/events");
    expect(MockEventSource.latest.url).toContain("ticket=TICKET-B");
  });
});

describe("useSSE — mobile resume", () => {
  it("resumes a suspended stream once from the current thread cursor, keeping deduplication", () => {
    const received = vi.fn();
    let cursor = 3;
    const { result } = renderHook(() => useSSE());
    act(() => {
      result.current.connect(() => "/events?cursor=" + cursor, { "item.completed": received });
      MockEventSource.latest.onopen?.();
      MockEventSource.latest.emit("item.completed", {}, "item-4");
    });
    cursor = 4;
    const old = MockEventSource.latest;
    const close = vi.spyOn(old, "close");
    act(() => {
      vi.advanceTimersByTime(61_000);
      document.dispatchEvent(new Event("visibilitychange"));
      window.dispatchEvent(new Event("pageshow"));
      old.onerror?.();
      MockEventSource.latest.emit("item.completed", {}, "item-4");
      MockEventSource.latest.emit("item.completed", {}, "item-5");
    });
    expect(close).toHaveBeenCalledTimes(1);
    expect(MockEventSource.instances).toHaveLength(2);
    expect(MockEventSource.latest.url).toBe("/events?cursor=4&Last-Event-ID=item-4");
    expect(received).toHaveBeenCalledTimes(2);
  });

  it("retains a healthy stream and leaves an intentionally closed session alone", () => {
    const { result } = renderHook(() => useSSE());
    act(() => {
      result.current.connect("/events", {});
      vi.advanceTimersByTime(55_000);
      MockEventSource.latest.emit("heartbeat", {});
      vi.advanceTimersByTime(20_000);
      document.dispatchEvent(new Event("visibilitychange"));
      result.current.disconnect();
      vi.advanceTimersByTime(90_000);
      window.dispatchEvent(new Event("online"));
    });
    expect(MockEventSource.instances).toHaveLength(1);
  });

  it("expedites pending backoff on network recovery, minting only one new ticket", async () => {
    localStorage.setItem("vibe_trading_api_auth_key", "test");
    const mint = vi.fn().mockResolvedValueOnce(Response.json({ ticket: "first" }))
      .mockResolvedValueOnce(Response.json({ ticket: "second" }));
    vi.stubGlobal("fetch", mint);
    try {
      const { result } = renderHook(() => useSSE());
      await act(async () => result.current.connect("/events", {}));
      await act(async () => {
        MockEventSource.latest.onerror?.();
        window.dispatchEvent(new Event("online"));
        vi.advanceTimersByTime(5_000);
      });
      expect(mint).toHaveBeenCalledTimes(2);
      expect(MockEventSource.latest.url).toBe("/events?ticket=second");
    } finally {
      localStorage.removeItem("vibe_trading_api_auth_key");
    }
  });
});

describe("useSSE — transport lifecycle", () => {
  it("recovers a silent foreground stream without focus and honors a late heartbeat", () => {
    const { result, unmount } = renderHook(() => useSSE());
    act(() => {
      result.current.connect("/events", {});
      vi.advanceTimersByTime(45_000);
      MockEventSource.latest.emit("heartbeat", {});
      vi.advanceTimersByTime(59_999);
    });
    expect(MockEventSource.instances).toHaveLength(1);
    act(() => vi.advanceTimersByTime(1));
    expect(MockEventSource.instances).toHaveLength(2);
    const close = vi.spyOn(MockEventSource.latest, "close");
    unmount();
    expect(close).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("parks offline with no retries and resumes once even after a short outage", () => {
    vi.stubGlobal("location", new URL("https://remote.example"));
    const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    try {
      const { result } = renderHook(() => useSSE());
      act(() => {
        result.current.connect("/events", {});
        MockEventSource.latest.emit("message.received", {}, "42");
        online.mockReturnValue(false);
        window.dispatchEvent(new Event("offline"));
        vi.advanceTimersByTime(4000);
      });
      expect(vi.getTimerCount()).toBe(0);
      act(() => {
        online.mockReturnValue(true);
        window.dispatchEvent(new Event("online"));
        window.dispatchEvent(new Event("pageshow"));
      });
      expect(MockEventSource.instances).toHaveLength(2);
      expect(MockEventSource.latest.url).toBe("/events?Last-Event-ID=42");
    } finally { online.mockRestore(); }
  });

  it("prevents background retry loops and reconnects on visibility", () => {
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    try {
      const { result } = renderHook(() => useSSE());
      act(() => {
        result.current.connect("/events", {});
        MockEventSource.latest.onerror?.();
        hidden.mockReturnValue(true);
        document.dispatchEvent(new Event("visibilitychange"));
        vi.advanceTimersByTime(120_000);
      });
      expect(MockEventSource.instances).toHaveLength(1);
      expect(vi.getTimerCount()).toBe(0);
      hidden.mockReturnValue(false);
      act(() => { document.dispatchEvent(new Event("visibilitychange")); });
      expect(MockEventSource.instances).toHaveLength(2);
    } finally { hidden.mockRestore(); }
  });
});

it.each(["http://127.0.0.1:8899", "vibe-app://app"])("keeps %s available offline", url => {
  vi.stubGlobal("location", new URL(url));
  if (url.startsWith("vibe-app:")) vi.stubGlobal("vibeDesktop", { isDesktop: true });
  const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  try {
    const { result } = renderHook(() => useSSE());
    act(() => {
      result.current.connect("/events", {});
      MockEventSource.latest.onopen?.();
      window.dispatchEvent(new Event("offline"));
    });
    expect(result.current.getStatus()).toBe("connected");
    expect(MockEventSource.instances).toHaveLength(1);
  } finally { online.mockRestore(); }
});
