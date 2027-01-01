import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { Agent } from "../Agent";
import { useAgentStore } from "@/stores/agent";

const apiMock = vi.hoisted(() => ({
  cancelSession: vi.fn(),
  getGoal: vi.fn(),
  getLLMSettings: vi.fn(),
  getRunPreview: vi.fn(),
  getDeskRun: vi.fn(),
  getSessionThread: vi.fn(),
  desk: { definition: vi.fn() },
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

const STATUS_TEXT = /Checking the figures in this answer/;

async function renderStreamingAttempt(attemptId: string): Promise<void> {
  const router = createMemoryRouter(
    [{ path: "/", element: <Agent /> }],
    { initialEntries: ["/?session=session-one"] },
  );
  render(<RouterProvider router={router} />);
  await waitFor(() => expect(sseMock.connect).toHaveBeenCalled());
  act(() => {
    latestHandlers()["run.started"]({ turn_id: attemptId });
  });
  expect(useAgentStore.getState().status).toBe("streaming");
}

describe("Agent live stream", () => {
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

  it("shows numbers and dates immediately without a checking gate", async () => {
    await renderStreamingAttempt("attempt-1");
    expect(latestHandlers().grounding_status).toBeUndefined();
    act(() => {
      latestHandlers()["item.delta"]({ turn_id: "attempt-1", kind: "text.delta", delta: "On Oct 13, revenue was USD 96.22B; growth 13%." });
    });
    await waitFor(() => expect(screen.getByText(/On Oct 13, revenue was USD 96.22B; growth 13%/)).toBeInTheDocument());
    expect(screen.queryByText(STATUS_TEXT)).not.toBeInTheDocument();
  });

  it("batches reasoning tails without losing text, cursor or the last tail", async () => {
    await renderStreamingAttempt("attempt-1");
    const changes: string[] = [];
    const unsubscribe = useAgentStore.subscribe((state, prev) => {
      if (state.reasoningTail !== prev.reasoningTail) changes.push(state.reasoningTail);
    });
    try {
      const delta = latestHandlers()["item.delta"];
      act(() => {
        for (let i = 0; i < 100; i++) {
          delta({ turn_id: "attempt-1", kind: "reasoning.delta", tail: String(i) });
        }
        delta({ turn_id: "attempt-1", kind: "text.delta", delta: "Ready", cursor: 101 });
      });
      expect(await screen.findByText("Ready")).toBeVisible();
      expect(changes).toEqual(["99"]);
      expect(useAgentStore.getState().thread.cursor).toBe(101);
    } finally {
      unsubscribe();
    }
  });

  it("hydrates the Desk chat card with the run's frozen name after swarm.started", async () => {
    const definitionId = "user/local";
    const detail = Promise.withResolvers<Record<string, unknown>>();
    apiMock.desk.definition.mockRejectedValue(new Error("Definition deleted"));
    apiMock.getDeskRun.mockReturnValue(detail.promise);
    await renderStreamingAttempt("attempt-1");
    act(() => {
      latestHandlers()["swarm.started"]({ run_id: "desk-run", preset: definitionId, kind: "desk", status: "pending" });
    });
    expect(apiMock.desk.definition).not.toHaveBeenCalled();
    await act(async () => detail.resolve({
      id: "desk-run", preset_name: definitionId, kind: "desk",
      definition_id: definitionId, revision: 2, display_name: "Launch name",
    }));

    expect(await screen.findByText("Launch name")).toBeVisible();
    expect(apiMock.getDeskRun).toHaveBeenCalledExactlyOnceWith("desk-run");
    expect(apiMock.desk.definition).not.toHaveBeenCalled();
    expect(useAgentStore.getState().deskRuns["desk-run"]).toMatchObject({
      definition_id: definitionId, revision: 2, display_name: "Launch name", status: "pending",
    });
  });

  it("falls back to the current definition after the Desk snapshot lookup fails", async () => {
    const definitionId = "user/local";
    apiMock.getDeskRun.mockRejectedValue(new Error("Run detail unavailable"));
    apiMock.desk.definition.mockResolvedValue({ definition_id: definitionId, display_name: "Current name" });
    await renderStreamingAttempt("attempt-1");
    act(() => {
      latestHandlers()["swarm.started"]({ run_id: "desk-run", preset: definitionId, kind: "desk", status: "pending" });
    });

    expect(await screen.findByText("Current name")).toBeVisible();
    expect(apiMock.getDeskRun).toHaveBeenCalledExactlyOnceWith("desk-run");
  });
  it("respects IME and consumed Escape before stopping a turn", async () => {
    apiMock.cancelSession.mockClear();
    await renderStreamingAttempt("keyboard");
    fireEvent.keyDown(document, {key: "Escape", isComposing: true});
    fireEvent.keyDown(document, {key: "Escape", keyCode: 229});
    document.addEventListener("keydown", event => event.preventDefault(), { once: true });
    fireEvent.keyDown(document, {key: "Escape"});
    expect(apiMock.cancelSession).not.toHaveBeenCalled();
    await act(async () => { fireEvent.keyDown(document, {key: "Escape"}); });
    expect(apiMock.cancelSession).toHaveBeenCalledTimes(1);
  });

  it("does not stop a new turn when an old cancellation completes", async () => {
    let finish!: () => void;
    apiMock.cancelSession.mockReturnValueOnce(new Promise<void>(resolve => { finish = resolve; }));
    await renderStreamingAttempt("earlier");
    fireEvent.keyDown(document, { key: "Escape" });
    act(() => { useAgentStore.getState().startActivity("later", Date.now()); });
    await act(async () => finish());
    expect(useAgentStore.getState().activity?.attemptId).toBe("later");
    expect(useAgentStore.getState().status).toBe("streaming");
  });
});
