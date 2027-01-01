import i18n from "@/i18n";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { Agent } from "../Agent";
import { useAgentStore } from "@/stores/agent";

// Every assistant turn owns a run directory, so history loading asks the
// preview endpoint which of them deserve a run card.

const apiMock = vi.hoisted(() => ({
  getGoal: vi.fn(),
  getLLMSettings: vi.fn(),
  getRunPreview: vi.fn(),
  getRunSummaries: vi.fn(),
  getRunPine: vi.fn().mockResolvedValue({}),
  getSessionThread: vi.fn(),
  sseUrl: vi.fn((sid: string) => `/sessions/${sid}/events`),
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  const { threadFixture } = await import("./threadFixture");
  return { ...actual, api: { ...apiMock,
    getSessionThread: async (sid: string) => threadFixture(await apiMock.getSessionThread(sid)),
    listPendingInputs: async () => ({ items: [] }),
  } };
});

const sseMock = vi.hoisted(() => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  onStatusChange: vi.fn(),
}));

vi.mock("@/hooks/useSSE", () => ({
  useSSE: () => sseMock,
}));

function assistant(id: string, runId: string, minute: number) {
  return {
    message_id: id,
    role: "assistant",
    content: `reply ${id}`,
    created_at: `2025-01-01T00:${String(minute).padStart(2, "0")}:00Z`,
    metadata: { run_id: runId, status: "completed" },
  };
}

function runCards() {
  return useAgentStore.getState().messages.filter((m) => m.type === "run_complete");
}

// Each case uses its own session: the agent store keeps a module-level cache
// of past sessions that reset() does not clear.
function renderAgentAt(sessionId: string) {
  const router = createMemoryRouter(
    [{ path: "/", element: <Agent /> }],
    { initialEntries: [`/?session=${sessionId}`] },
  );
  render(<RouterProvider router={router} />);
}

describe("Agent history run previews", () => {
  beforeEach(() => {
    useAgentStore.getState().reset();
    apiMock.getGoal.mockResolvedValue(null);
    apiMock.getLLMSettings.mockResolvedValue({ sse_timeout_seconds: 90, providers: [] });
    apiMock.getRunPreview.mockReset();
    apiMock.getRunSummaries.mockReset();
    Object.defineProperty(HTMLElement.prototype, "scrollTo", { configurable: true, value: vi.fn() });
  });

  it("reveals a question outside the visible history window", async () => {
    const rows = Array.from({ length: 82 }, (_, i) => {
      const created_at = new Date(1700000000000 + i * 60000).toISOString();
      return [
        { message_id: "q" + i, role: "user", content: "Question " + i, created_at },
        { message_id: "a" + i, role: "assistant", content: "Answer " + i, created_at },
      ];
    }).flat();
    apiMock.getSessionThread.mockResolvedValue(rows);
    const scroll = vi.fn();
    const prior = HTMLElement.prototype.scrollIntoView;
    HTMLElement.prototype.scrollIntoView = scroll;
    try {
      renderAgentAt("jump-history");
      const jump = await screen.findByRole("button", { name: i18n.t("turn.jumpToPrompt") });
      expect(screen.queryByText("Question 0")).toBeNull();
      fireEvent.click(jump);
      fireEvent.click(screen.getByRole("button", { name: "1 Question 0" }));
      expect(screen.getByText("Question 0").closest("[data-msg-idx]")).toHaveFocus();
      expect(scroll).toHaveBeenCalled();
    } finally {
      HTMLElement.prototype.scrollIntoView = prior;
    }
  });

  it("opens twenty reports without preloading Pine scripts", async () => {
    apiMock.getSessionThread.mockResolvedValue(Array.from({ length: 20 }, (_, i) =>
      assistant("m" + i, "run-" + i, i)));
    apiMock.getRunPreview.mockResolvedValue({ metrics: null, equity_curve: [], report_worthy: true });
    apiMock.getRunSummaries.mockImplementation(async (ids: string[]) => Object.fromEntries(ids.map(id =>
      [id, { metrics: null, report_worthy: true, equity_curve: [], pine_exists: true }])));
    apiMock.getRunPine.mockClear();
    renderAgentAt("session-twenty");
    await waitFor(() => expect(runCards()).toHaveLength(20));
    expect(apiMock.getRunSummaries).toHaveBeenCalledTimes(1);
    expect(apiMock.getRunPreview).not.toHaveBeenCalled();
    expect(apiMock.getRunPine).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByText("Pine Script")[0]);
    expect(apiMock.getRunPine).toHaveBeenCalledExactlyOnceWith("run-0");
  });

  it("pages 33 unique runs and retains the last report when the first page is plain chat", async () => {
    const ids = Array.from({ length: 33 }, (_, i) => "run-" + i);
    apiMock.getSessionThread.mockResolvedValue(ids.map((id, i) => assistant("m" + i, id, i)));
    apiMock.getRunSummaries.mockImplementation(async (page: string[]) => Object.fromEntries(
      page.map(id => [id, { metrics: null, report_worthy: id === "run-32", equity_curve: [] }]),
    ));
    renderAgentAt("session-paged");
    await waitFor(() => expect(runCards().map(m => m.runId)).toEqual(["run-32"]));
    expect(apiMock.getRunSummaries.mock.calls).toEqual([[ids.slice(0, 32)], [ids.slice(32)]]);
    expect(apiMock.getRunPreview).not.toHaveBeenCalled();
  });

  it("cards only report-worthy or unknown runs and asks once per run", async () => {
    apiMock.getSessionThread.mockResolvedValue([
      assistant("m1", "run-chat", 1),
      assistant("m2", "run-backtest", 2),
      assistant("m3", "run-backtest", 3),
      assistant("m4", "run-broken", 4),
    ]);
    apiMock.getRunPreview.mockImplementation(async (runId: string) => {
      if (runId === "run-chat") return { metrics: null, equity_curve: [], report_worthy: false };
      if (runId === "run-backtest") {
        return {
          metrics: { final_value: 110 },
          equity_curve: [{ time: "2025-01-01", equity: "100", drawdown: "0" }],
          report_worthy: true,
        };
      }
      throw new Error("network");
    });

    renderAgentAt("session-one");

    await waitFor(() => expect(runCards()).toHaveLength(3));
    expect(runCards().map((m) => m.runId)).toEqual(["run-backtest", "run-backtest", "run-broken"]);
    expect(runCards()[0].equityCurve).toEqual([{ time: "2025-01-01", equity: 100 }]);
    expect(runCards()[2].metrics).toBeUndefined();
    expect(apiMock.getRunPreview.mock.calls.map(([id]) => id).sort()).toEqual(
      ["run-backtest", "run-broken", "run-chat"],
    );
  });

  it("requests every preview before any of them answers", async () => {
    apiMock.getSessionThread.mockResolvedValue([
      assistant("m1", "run-a", 1),
      assistant("m2", "run-b", 2),
      assistant("m3", "run-c", 3),
    ]);
    apiMock.getRunPreview.mockImplementation(() => new Promise(() => {}));

    renderAgentAt("session-two");

    await waitFor(() => expect(apiMock.getRunPreview).toHaveBeenCalledTimes(3));
  });
});
