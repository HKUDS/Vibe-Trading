import { act, render, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { Agent } from "../Agent";
import { useAgentStore } from "@/stores/agent";
import { useSessionsStore } from "@/stores/sessions";

// Regression test for: the "Working · 51s · 12 steps" elapsed clock restarting
// at 0s when the user navigates to another tab (Runtime, Scheduled, …) and
// back while an attempt is still running. The same-session re-hydrate path
// (#229) resets the live activity so SSE replay can rebuild its steps, but the
// attempt's start time is not recoverable from replay once the active stream has
// rotated past `run.started`, so it must survive the reset. Independently,
// a replayed `run.started` now carries the backend's wall-clock start so a
// fresh client resumes the clock from the real start rather than from now.

const apiMock = vi.hoisted(() => ({
  getGoal: vi.fn(),
  getLLMSettings: vi.fn(),
  getRunPreview: vi.fn(),
  getSessionThread: vi.fn(),
  autoTitleSession: vi.fn(),
  sseUrl: vi.fn((sid: string) => `/sessions/${sid}/events`),
}));

const sseMock = vi.hoisted(() => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  onStatusChange: vi.fn(),
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  const { threadFixture } = await import("./threadFixture");
  return { ...actual, api: { ...apiMock,
    getSessionThread: async (sid: string) => threadFixture(await apiMock.getSessionThread(sid)),
    listPendingInputs: async () => ({ items: [] }),
  } };
});

vi.mock("@/hooks/useSSE", () => ({
  useSSE: () => sseMock,
}));

type Handlers = Record<string, (data: Record<string, unknown>) => void>;

function latestHandlers(): Handlers {
  const call = sseMock.connect.mock.calls.at(-1);
  if (!call) throw new Error("useSSE.connect was never called");
  return call[1] as Handlers;
}

describe("Agent activity elapsed clock survives navigation", () => {
  beforeEach(() => {
    useAgentStore.getState().reset();
    sseMock.connect.mockClear();
    apiMock.autoTitleSession.mockReset().mockResolvedValue({ status: "updated" });
    apiMock.getGoal.mockResolvedValue(null);
    apiMock.getSessionThread.mockResolvedValue([]);
    apiMock.getLLMSettings.mockResolvedValue({
      provider: "deepseek",
      model_name: "deepseek-v4-pro",
      base_url: "https://api.deepseek.com/v1",
      api_key_configured: true,
      api_key_required: true,
      temperature: 0,
      timeout_seconds: 120,
      max_retries: 2,
      reasoning_effort: "low",
      sse_timeout_seconds: 90,
      env_path: "agent/.env",
      providers: [],
    });
    Object.defineProperty(HTMLElement.prototype, "scrollTo", {
      configurable: true,
      value: vi.fn(),
    });
  });

  it("counts distinct usage events for the same iteration and stops on a question", async () => {
    const router = createMemoryRouter([{ path: "/", element: <Agent /> }], {
      initialEntries: ["/?session=session-one"],
    });
    const { container } = render(<RouterProvider router={router} />);
    await waitFor(() => expect(sseMock.connect).toHaveBeenCalled());
    const turn_id = "usage-turn";
    const usage = { turn_id, kind: "run.usage", iter: 1, input_tokens: 12, output_tokens: 8 };
    act(() => {
      latestHandlers()["run.started"]({ turn_id });
      for (const id of ["evt1", "evt2", "evt1"]) {
        latestHandlers()["item.delta"]({ ...usage, _sseEventId: id });
      }
    });
    expect(container.textContent).toContain("↑24 ↓16");
    act(() => latestHandlers()["run.waiting_user"]({ turn_id, status: "waiting_user" }));
    expect(useAgentStore.getState().status).not.toBe("streaming");
  });

  it("generates a summary title after the first answer and refreshes the sidebar", async () => {
    const router = createMemoryRouter(
      [{ path: "/", element: <Agent /> }],
      { initialEntries: ["/?session=session-one"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(sseMock.connect).toHaveBeenCalled());
    act(() => {
      useAgentStore.getState().addMessage({
        id: "first-question", type: "user", content: "Hello", timestamp: Date.now(),
      });
    });
    const refresh = vi.fn().mockResolvedValue(undefined);
    const originalRefresh = useSessionsStore.getState().refresh;
    useSessionsStore.setState({ refresh });
    try {
      act(() => {
        latestHandlers()["item.completed"]({
          turn_id: "first-attempt", kind: "item.completed", seq: 1,
          item: { seq: 1, ts: 1_000, turn_id: "first-attempt", type: "assistant", phase: "final", content: "Hello back" },
        });
        latestHandlers()["item.completed"]({
          turn_id: "first-attempt", kind: "item.completed", seq: 2,
          item: { seq: 2, ts: 1_100, turn_id: "first-attempt", type: "turn_end", status: "completed", elapsed_ms: 100 },
        });
      });
      act(() => {
        latestHandlers()["run.completed"]({
          turn_id: "first-attempt", summary: "Hello back", elapsed_ms: 100,
        });
      });
      expect(useAgentStore.getState().messages.some((message) => message.content === "Hello back")).toBe(true);
      expect(apiMock.autoTitleSession).toHaveBeenCalledWith("session-one");
      await waitFor(() => expect(refresh).toHaveBeenCalled());
    } finally {
      useSessionsStore.setState({ refresh: originalRefresh });
    }
  });

  it("keeps the running attempt's startedAt when leaving the page and coming back", async () => {
    const router = createMemoryRouter(
      [
        { path: "/", element: <Agent /> },
        { path: "/runtime", element: <div>runtime</div> },
      ],
      { initialEntries: ["/?session=session-one"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(apiMock.getSessionThread).toHaveBeenCalledWith("session-one"));

    // An attempt has been running for a while on this session.
    const originalStart = Date.now() - 51_000;
    act(() => {
      const store = useAgentStore.getState();
      store.startActivity("attempt-1", originalStart);
      store.setActivityState("working");
      store.setStatus("streaming");
    });

    // Navigate to another tab (unmounts Agent, tears down SSE) and back.
    await act(async () => {
      await router.navigate("/runtime");
    });
    await act(async () => {
      await router.navigate("/?session=session-one");
    });

    await waitFor(() => {
      expect(sseMock.connect.mock.calls.length).toBeGreaterThanOrEqual(2);
    });
    const activity = useAgentStore.getState().activity;
    expect(activity).not.toBeNull();
    expect(activity?.attemptId).toBe("attempt-1");
    expect(activity?.startedAt).toBe(originalStart);
    expect(activity?.endedAt).toBeUndefined();

    // The replayed run.started for the same turn must not restart the clock.
    act(() => {
      latestHandlers()["run.started"]({ turn_id: "attempt-1" });
    });
    expect(useAgentStore.getState().activity?.startedAt).toBe(originalStart);
  });

  it("does not resurrect an activity that had already finished", async () => {
    const router = createMemoryRouter(
      [
        { path: "/", element: <Agent /> },
        { path: "/runtime", element: <div>runtime</div> },
      ],
      { initialEntries: ["/?session=session-one"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(apiMock.getSessionThread).toHaveBeenCalledWith("session-one"));

    act(() => {
      const store = useAgentStore.getState();
      store.startActivity("attempt-done", Date.now() - 5_000);
      store.setActivityState("done", Date.now() - 1_000);
    });

    await act(async () => {
      await router.navigate("/runtime");
    });
    await act(async () => {
      await router.navigate("/?session=session-one");
    });

    await waitFor(() => {
      expect(sseMock.connect.mock.calls.length).toBeGreaterThanOrEqual(2);
    });
    expect(useAgentStore.getState().activity).toBeNull();
  });

  it("starts the clock from the backend's started_at on a fresh run.started", async () => {
    const router = createMemoryRouter(
      [{ path: "/", element: <Agent /> }],
      { initialEntries: ["/?session=session-one"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(sseMock.connect).toHaveBeenCalled());

    const startedAtSec = Math.floor(Date.now() / 1000) - 51;
    act(() => {
      latestHandlers()["run.started"]({ turn_id: "attempt-2", started_at: startedAtSec });
    });

    const activity = useAgentStore.getState().activity;
    expect(activity?.attemptId).toBe("attempt-2");
    expect(activity?.startedAt).toBe(startedAtSec * 1000);
  });

  it("falls back to now when run.started carries no started_at", async () => {
    const router = createMemoryRouter(
      [{ path: "/", element: <Agent /> }],
      { initialEntries: ["/?session=session-one"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(sseMock.connect).toHaveBeenCalled());

    const before = Date.now();
    act(() => {
      latestHandlers()["run.started"]({ turn_id: "attempt-3" });
    });
    const startedAt = useAgentStore.getState().activity?.startedAt ?? 0;
    expect(startedAt).toBeGreaterThanOrEqual(before);
    expect(startedAt).toBeLessThanOrEqual(Date.now());
  });
});

describe("Agent activity finished while the page was away", () => {
  beforeEach(() => {
    useAgentStore.getState().reset();
    sseMock.connect.mockClear();
    apiMock.getGoal.mockResolvedValue(null);
    apiMock.getRunPreview.mockResolvedValue({ metrics: null, equity_curve: [], report_worthy: false });
    apiMock.getLLMSettings.mockResolvedValue({
      provider: "deepseek",
      model_name: "deepseek-v4-pro",
      base_url: "https://api.deepseek.com/v1",
      api_key_configured: true,
      api_key_required: true,
      temperature: 0,
      timeout_seconds: 120,
      max_retries: 2,
      reasoning_effort: "low",
      sse_timeout_seconds: 90,
      env_path: "agent/.env",
      providers: [],
    });
    Object.defineProperty(HTMLElement.prototype, "scrollTo", {
      configurable: true,
      value: vi.fn(),
    });
  });

  it("replaces the carried live activity with the committed row and keeps the real duration", async () => {
    const startedAtMs = Date.UTC(2026, 7, 1, 0, 0, 0);
    const endedAtMs = startedAtMs + 8_000;
    let committed = false;
    apiMock.getSessionThread.mockImplementation(() => Promise.resolve(
      committed
        ? [
          {
            message_id: "m-prompt",
            session_id: "session-one",
            role: "user" as const,
            content: "read the snapshot",
            created_at: new Date(startedAtMs - 1_000).toISOString(),
            linked_attempt_id: null,
            tool_trail: [],
            metadata: null,
          },
          {
            message_id: "m-reply",
            session_id: "session-one",
            role: "assistant" as const,
            content: "done",
            created_at: new Date(endedAtMs).toISOString(),
            linked_attempt_id: "attempt-1",
            // The only tool ran 5s in, for 80ms: without the attempt start the
            // row would read 80ms instead of 8s.
            tool_trail: [
              { tool: "read_document", status: "ok" as const, elapsed_ms: 80, timestamp: startedAtMs + 5_000 },
            ],
            metadata: { status: "completed", elapsed_ms: 8_000, started_at: startedAtMs / 1000 },
          },
        ]
        : [],
    ));

    const router = createMemoryRouter(
      [
        { path: "/", element: <Agent /> },
        { path: "/runtime", element: <div>runtime</div> },
      ],
      { initialEntries: ["/?session=session-one"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(apiMock.getSessionThread).toHaveBeenCalledWith("session-one"));

    act(() => {
      const store = useAgentStore.getState();
      store.startActivity("attempt-1", startedAtMs);
      store.setActivityState("working");
      store.setStatus("streaming");
    });

    await act(async () => {
      await router.navigate("/runtime");
    });
    committed = true; // the attempt completed while we were on another tab
    await act(async () => {
      await router.navigate("/?session=session-one");
    });

    await waitFor(() => {
      expect(useAgentStore.getState().activity).toBeNull();
    });
    const state = useAgentStore.getState();
    expect(state.status).toBe("idle");
    const rows = state.messages.filter((m) => m.meta?.activity?.attemptId === "attempt-1");
    expect(rows).toHaveLength(1);
    expect(rows[0].meta?.activity).toMatchObject({
      state: "done",
      startedAt: startedAtMs,
      endedAt: endedAtMs,
    });
  });
});

describe("Agent completion trusts the backend's attempt start", () => {
  beforeEach(() => {
    useAgentStore.getState().reset();
    sseMock.connect.mockClear();
    apiMock.getGoal.mockResolvedValue(null);
    apiMock.getRunPreview.mockResolvedValue({ metrics: null, equity_curve: [], report_worthy: false });
    apiMock.getSessionThread.mockResolvedValue([]);
    apiMock.getLLMSettings.mockResolvedValue({
      provider: "deepseek",
      model_name: "deepseek-v4-pro",
      base_url: "https://api.deepseek.com/v1",
      api_key_configured: true,
      api_key_required: true,
      temperature: 0,
      timeout_seconds: 120,
      max_retries: 2,
      reasoning_effort: "low",
      sse_timeout_seconds: 90,
      env_path: "agent/.env",
      providers: [],
    });
    Object.defineProperty(HTMLElement.prototype, "scrollTo", {
      configurable: true,
      value: vi.fn(),
    });
  });

  it("backdates a late-joined live activity to the backend start when the attempt completes", async () => {
    const router = createMemoryRouter(
      [{ path: "/", element: <Agent /> }],
      { initialEntries: ["/?session=session-late"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(sseMock.connect).toHaveBeenCalled());

    // We joined 47s into a run whose run.started had already rotated out
    // of the ring buffer: the first replayed event was a tool call, so the
    // live clock started late.
    const backendStartSec = Math.floor(Date.now() / 1000) - 165;
    const lateJoinMs = (backendStartSec + 47) * 1000;
    act(() => {
      const store = useAgentStore.getState();
      store.startActivity("attempt-late", lateJoinMs);
      store.setActivityState("working");
      store.setStatus("streaming");
    });

    const endedSec = backendStartSec + 165;
    await act(async () => {
      latestHandlers()["item.completed"]({
        turn_id: "attempt-late", kind: "item.completed", seq: 1,
        item: { seq: 1, ts: backendStartSec, turn_id: "attempt-late", type: "assistant", phase: "final", content: "done" },
      });
      latestHandlers()["item.completed"]({
        turn_id: "attempt-late", kind: "item.completed", seq: 2,
        item: { seq: 2, ts: endedSec, turn_id: "attempt-late", type: "turn_end", status: "completed", elapsed_ms: 165_000 },
      });
      latestHandlers()["run.completed"]({
        turn_id: "attempt-late",
        status: "completed",
        summary: "done",
        started_at: backendStartSec,
        ended_at: endedSec,
        elapsed_ms: 165_000,
      });
    });

    await waitFor(() => {
      expect(useAgentStore.getState().activity).toBeNull();
    });
    const row = useAgentStore.getState().messages.find(
      (m) => m.meta?.activity?.attemptId === "attempt-late",
    );
    expect(row?.meta?.activity).toMatchObject({
      state: "done",
      startedAt: backendStartSec * 1000,
      endedAt: endedSec * 1000,
    });
  });
  it("keeps explicit provider waiting active but still times out on transport keepalives alone", async () => {
    const router = createMemoryRouter([{ path: "/", element: <Agent /> }], { initialEntries: ["/?session=session-one"] });
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(sseMock.connect).toHaveBeenCalled());
    await waitFor(() => expect(apiMock.getLLMSettings).toHaveBeenCalled());
    vi.useFakeTimers();
    try {
      act(() => {
        const store = useAgentStore.getState();
        store.startActivity("attempt-wait");
        store.setStatus("streaming");
      });
      for (let i = 0; i < 4; i++) {
        act(() => { vi.advanceTimersByTime(40_000); });
        act(() => { latestHandlers()["item.delta"]({ turn_id: "attempt-wait", kind: "run.waiting", iter: 1 }); });
      }
      expect(useAgentStore.getState().status).toBe("streaming");
      expect(useAgentStore.getState().streamingText).toBe("");
      for (let i = 0; i < 3; i++) {
        act(() => { vi.advanceTimersByTime(40_000); });
        act(() => { latestHandlers().heartbeat({}); });
      }
      expect(useAgentStore.getState().status).toBe("idle");
    } finally { vi.useRealTimers(); }
  });

  it("ends a live turn when the backend pauses to ask the user", async () => {
    const router = createMemoryRouter(
      [{ path: "/", element: <Agent /> }],
      { initialEntries: ["/?session=session-ask"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(sseMock.connect).toHaveBeenCalled());

    act(() => {
      latestHandlers()["run.started"]({ turn_id: "attempt-ask", started_at: Math.floor(Date.now() / 1000) });
    });
    expect(useAgentStore.getState().status).toBe("streaming");

    const waitingUser = latestHandlers()["run.waiting_user"];
    expect(waitingUser).toBeTypeOf("function");

    await act(async () => {
      latestHandlers()["item.completed"]({
        turn_id: "attempt-ask", kind: "item.completed", seq: 1,
        item: { seq: 1, ts: 1_000, turn_id: "attempt-ask", type: "question", question_id: "q1", prompt: "Overwrite report.md?", options: ["Yes", "No"], allow_free_text: false },
      });
      latestHandlers()["item.completed"]({
        turn_id: "attempt-ask", kind: "item.completed", seq: 2,
        item: { seq: 2, ts: 1_100, turn_id: "attempt-ask", type: "turn_end", status: "waiting_user", summary: "Overwrite report.md?", elapsed_ms: 100 },
      });
      waitingUser({ turn_id: "attempt-ask", status: "waiting_user", summary: "Overwrite report.md?", started_at: 1, ended_at: 1.1 });
    });

    expect(useAgentStore.getState().status).toBe("idle");
    expect(useAgentStore.getState().activity).toBeNull();
    expect(useAgentStore.getState().turnMeta["attempt-ask"]?.error).toBeUndefined();
    expect(useAgentStore.getState().turnMeta["attempt-ask"]?.timedOut).toBeUndefined();
    const question = useAgentStore.getState().messages.find((message) => message.type === "question");
    expect(question?.question?.prompt).toBe("Overwrite report.md?");
  });

});
