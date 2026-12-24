import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { Agent } from "../Agent";
import { useAgentStore } from "@/stores/agent";

// Regression test for: a session's sidebar "thinking" spinner (driven by
// streamingSessionId) never clears once you navigate away from it mid-turn,
// even long after that turn actually finishes. The SSE stream for a
// backgrounded session is torn down the moment you switch away
// (doDisconnect() in the session-switch effect), so the session_completed
// event that would normally clear streamingSessionId never arrives. Reopening
// that session must reconcile the marker against its now-committed history
// instead of leaving it stuck for the rest of the tab's life.

const apiMock = vi.hoisted(() => ({
  getGoal: vi.fn(),
  getLLMSettings: vi.fn(),
  getRunPreview: vi.fn(),
  getSessionThread: vi.fn(),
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
    getSessionProject: async () => ({ project: null }),
    getSessionThread: async (sid: string) => threadFixture(await apiMock.getSessionThread(sid)),
    listPendingInputs: async () => ({ items: [] }),
  } };
});

vi.mock("@/hooks/useSSE", () => ({
  useSSE: () => sseMock,
}));

function storedReply(sessionId: string) {
  return {
    message_id: `${sessionId}-reply`,
    session_id: sessionId,
    role: "assistant" as const,
    content: "done",
    created_at: "2026-08-01T00:00:00Z",
    linked_attempt_id: `${sessionId}-attempt`,
    tool_trail: [],
    metadata: {},
  };
}

function storedPrompt(sessionId: string) {
  return {
    message_id: `${sessionId}-prompt`,
    session_id: sessionId,
    role: "user" as const,
    content: "still working on it",
    created_at: "2026-08-01T00:00:00Z",
    linked_attempt_id: null,
    tool_trail: [],
    metadata: null,
  };
}

describe("Agent background stream completion reconciliation", () => {
  beforeEach(() => {
    useAgentStore.getState().reset();
    apiMock.getGoal.mockResolvedValue(null);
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

  it("clears a background session's stale streamingSessionId once its reply is committed", async () => {
    apiMock.getSessionThread.mockImplementation((sid: string) => (
      sid === "session-bg" ? Promise.resolve([storedReply(sid)]) : Promise.resolve([])
    ));

    const router = createMemoryRouter(
      [{ path: "/", element: <Agent /> }],
      { initialEntries: ["/?session=session-one"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(apiMock.getSessionThread).toHaveBeenCalledWith("session-one"));

    // Simulate: session-bg was mid-turn when the user navigated away from it earlier.
    act(() => {
      useAgentStore.setState({ streamingSessionId: "session-bg" });
    });

    await act(async () => {
      await router.navigate("/?session=session-bg");
    });

    await waitFor(() => {
      expect(useAgentStore.getState().streamingSessionId).toBeNull();
    });
  });

  it("leaves streamingSessionId alone when the background session genuinely has no reply yet", async () => {
    apiMock.getSessionThread.mockImplementation((sid: string) => (
      sid === "session-bg" ? Promise.resolve([storedPrompt(sid)]) : Promise.resolve([])
    ));

    const router = createMemoryRouter(
      [{ path: "/", element: <Agent /> }],
      { initialEntries: ["/?session=session-one"] },
    );
    render(<RouterProvider router={router} />);
    await waitFor(() => expect(apiMock.getSessionThread).toHaveBeenCalledWith("session-one"));

    act(() => {
      useAgentStore.setState({ streamingSessionId: "session-bg" });
    });

    await act(async () => {
      await router.navigate("/?session=session-bg");
    });

    await waitFor(() => {
      expect(apiMock.getSessionThread).toHaveBeenCalledWith("session-bg");
    });
    expect(useAgentStore.getState().streamingSessionId).toBe("session-bg");
  });

  it("recovers an unavailable conversation without discarding the composer draft", async () => {
    apiMock.getSessionThread.mockReset()
      .mockRejectedValueOnce(new Error("History unavailable"))
      .mockResolvedValueOnce([storedReply("session-one")]);
    const router = createMemoryRouter(
      [{ path: "/", element: <Agent /> }],
      { initialEntries: ["/?session=session-one"] },
    );
    render(<RouterProvider router={router} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("History unavailable");
    const composer = screen.getByRole("textbox");
    fireEvent.change(composer, { target: { value: "Keep my draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Retry connection" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    await waitFor(() => expect(useAgentStore.getState().messages.some((message) => message.content === "done")).toBe(true));
    expect(composer).toHaveValue("Keep my draft");
    expect(apiMock.getSessionThread).toHaveBeenCalledTimes(2);
  });
});
