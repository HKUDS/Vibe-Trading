import { act, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { Agent } from "@/pages/Agent";
import { useAgentStore } from "@/stores/agent";

const apiMock = vi.hoisted(() => ({
  getGoal: vi.fn(),
  getLLMSettings: vi.fn(),
  getRunPreview: vi.fn(),
  getDeskRun: vi.fn(),
  getSessionThread: vi.fn(),
  getSessionProject: vi.fn(),
  listPendingInputs: vi.fn(),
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
  return {
    ...actual,
    api: {
      ...apiMock,
      getSessionThread: async () => ({ items: [], cursor: 0, has_more: false }),
      getSessionProject: async () => ({ project: null }),
      listPendingInputs: async () => ({ items: [] }),
    },
  };
});

vi.mock("@/hooks/useSSE", () => ({ useSSE: () => sseMock }));

type Handlers = Record<string, (data: Record<string, unknown>) => void>;
function latestHandlers(): Handlers {
  const call = sseMock.connect.mock.calls.at(-1);
  if (!call) throw new Error("useSSE.connect was never called");
  return call[1] as Handlers;
}

async function startStreamingAttempt(attemptId: string): Promise<void> {
  const router = createMemoryRouter(
    [{ path: "/", element: <Agent /> }],
    { initialEntries: ["/?session=session-usage"] },
  );
  render(<RouterProvider router={router} />);
  await waitFor(() => expect(sseMock.connect).toHaveBeenCalled());
  act(() => {
    latestHandlers()["run.started"]({ turn_id: attemptId, started_at: 1 });
  });
  expect(useAgentStore.getState().status).toBe("streaming");
}

describe("Agent live usage counter", () => {
  beforeEach(() => {
    useAgentStore.getState().reset();
    sseMock.connect.mockClear();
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

  it("shows totals from the backend's item.delta run.usage frame", async () => {
    await startStreamingAttempt("attempt-usage");

    act(() => {
      latestHandlers()["item.delta"]({
        turn_id: "attempt-usage",
        attempt_id: "attempt-usage",
        kind: "run.usage",
        iter: 1,
        input_tokens: 1200,
        output_tokens: 345,
        total_tokens: 1545,
        call_index: 1,
        cursor: 0,
      });
    });

    expect(await screen.findByText(/↑1,200 ↓345/)).toBeInTheDocument();
  });

  it("counts distinct call_index records sharing an iteration and ignores replays", async () => {
    await startStreamingAttempt("attempt-compact");

    act(() => {
      latestHandlers()["item.delta"]({
        turn_id: "attempt-compact", attempt_id: "attempt-compact",
        kind: "run.usage", iter: 7, input_tokens: 1100, output_tokens: 100, call_index: 1,
      });
      latestHandlers()["item.delta"]({
        turn_id: "attempt-compact", attempt_id: "attempt-compact",
        kind: "run.usage", iter: 7, input_tokens: 400, output_tokens: 50, call_index: 2,
      });
      latestHandlers()["item.delta"]({
        turn_id: "attempt-compact", attempt_id: "attempt-compact",
        kind: "run.usage", iter: 7, input_tokens: 1100, output_tokens: 100, call_index: 1,
      });
    });

    expect(await screen.findByText(/↑1,500 ↓150/)).toBeInTheDocument();
  });

  it("counts distinct subagent usage_seq records sharing an iteration and ignores replays", async () => {
    await startStreamingAttempt("attempt-subagent");

    act(() => {
      latestHandlers()["item.delta"]({
        turn_id: "attempt-subagent", attempt_id: "attempt-subagent",
        kind: "run.usage", iter: 2, purpose: "subagent", usage_seq: 2,
        input_tokens: 800, output_tokens: 80, total_tokens: 880,
      });
      latestHandlers()["item.delta"]({
        turn_id: "attempt-subagent", attempt_id: "attempt-subagent",
        kind: "run.usage", iter: 2, purpose: "subagent", usage_seq: 3,
        input_tokens: 300, output_tokens: 20, total_tokens: 320,
      });
      latestHandlers()["item.delta"]({
        turn_id: "attempt-subagent", attempt_id: "attempt-subagent",
        kind: "run.usage", iter: 2, purpose: "subagent", usage_seq: 2,
        input_tokens: 800, output_tokens: 80, total_tokens: 880,
      });
    });

    expect(await screen.findByText(/↑1,100 ↓100/)).toBeInTheDocument();
  });
});
