import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import i18n from "@/i18n";
import { Agent } from "../Agent";
import { useAgentStore } from "@/stores/agent";

const apiMock = vi.hoisted(() => ({
  createSession: vi.fn(),
  setSessionProject: vi.fn(),
  sendMessage: vi.fn(),
  getGoal: vi.fn(),
  getLLMSettings: vi.fn(),
  getRunPreview: vi.fn(),
  getSessionThread: vi.fn(),
  getSessionProject: vi.fn(),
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
    getSessionThread: async (sid: string) => {
      const rows = await apiMock.getSessionThread(sid);
      return Array.isArray(rows) ? threadFixture(rows) : rows;
    },
    listPendingInputs: async () => ({ items: [] }),
  } };
});

vi.mock("@/hooks/useSSE", () => ({ useSSE: () => sseMock }));
vi.mock("@/components/chat/ModelRuntimeBar", () => ({ ModelRuntimeBar: () => null }));

type Handlers = Record<string, (data: Record<string, unknown>) => void>;

async function renderSession(): Promise<Handlers> {
  const router = createMemoryRouter([{ path: "/", element: <Agent /> }], { initialEntries: ["/?session=session-one"] });
  render(<RouterProvider router={router} />);
  await waitFor(() => expect(sseMock.connect).toHaveBeenCalled());
  return sseMock.connect.mock.calls.at(-1)![1] as Handlers;
}

describe("Agent research project stream events", () => {
  beforeAll(async () => { await i18n.changeLanguage("en"); });

  beforeEach(() => {
    useAgentStore.getState().reset();
    sseMock.connect.mockReset();
    apiMock.getGoal.mockResolvedValue(null);
    apiMock.getLLMSettings.mockResolvedValue(null);
    apiMock.getSessionThread.mockResolvedValue([{
      message_id: "reply", session_id: "session-one", role: "assistant", content: "done",
      created_at: "2026-12-01T00:00:00Z", linked_attempt_id: "turn-1", tool_trail: [], metadata: {},
    }]);
    apiMock.getSessionProject.mockResolvedValue({ project: null });
    Object.defineProperty(HTMLElement.prototype, "scrollTo", { configurable: true, value: vi.fn() });
  });

  it("keeps project research editable and never sends to a different project", async () => {
    const projectDraft = { id: "prj_1", name: "Momentum study", text: "Compare the last two closes" };
    const router = createMemoryRouter([{ path: "/", element: <Agent /> }], {
      initialEntries: [{ pathname: "/", state: { projectDraft } }],
    });
    apiMock.createSession.mockResolvedValue({ session_id: "draft-session" });
    apiMock.setSessionProject.mockResolvedValue({ project: { project_id: "prj_2", pinned: true, status: "active" } });
    render(<RouterProvider router={router} />);
    expect(await screen.findByDisplayValue(projectDraft.text)).toBeVisible();
    expect(apiMock.createSession).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: i18n.t("agent.send") }));
    await waitFor(() => expect(apiMock.setSessionProject).toHaveBeenCalledWith("draft-session", "prj_1"));
    expect(await screen.findByText(i18n.t("projects.attach.error"))).toBeVisible();
    expect(apiMock.sendMessage).not.toHaveBeenCalled();
  });

  it("shows a translated line for an agent save and refreshes the attach indicator", async () => {
    const handlers = await renderSession();
    expect(await screen.findByText("No project")).toBeInTheDocument();
    expect(apiMock.getSessionProject).toHaveBeenCalledTimes(1);

    apiMock.getSessionProject.mockResolvedValue({ project: { project_id: "prj_1", pinned: false, name: "Momentum study", status: "active" } });
    act(() => {
      handlers["project.attached"]({
        from: null, to: "prj_1", pinned: false, reason: "save", name: "Momentum study",
        message: "saved to project Momentum study (prj_1)", turn_id: "turn-1",
      });
    });

    const line = await screen.findByRole("link", { name: "Saved to project Momentum study" });
    expect(line).toHaveAttribute("href", "/projects/prj_1");
    expect(screen.queryByText(/saved to project Momentum study \(prj_1\)/)).not.toBeInTheDocument();
    await waitFor(() => expect(apiMock.getSessionProject).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("Auto")).toBeInTheDocument();

    // A replayed frame for the same change does not add a second line.
    act(() => {
      handlers["project.attached"]({ from: null, to: "prj_1", pinned: false, reason: "save", name: "Momentum study", turn_id: "turn-1" });
    });
    expect(screen.getAllByRole("link", { name: "Saved to project Momentum study" })).toHaveLength(1);
  });

  it("words a switch and a detach, and refetches on session.project", async () => {
    const handlers = await renderSession();
    await screen.findByText("No project");
    act(() => {
      handlers["project.attached"]({ from: "prj_1", to: "prj_2", pinned: false, reason: "attach", name: "Value", turn_id: "turn-1" });
      handlers["project.attached"]({ from: "prj_2", to: null, pinned: false, reason: "detach", name: null, turn_id: "turn-1" });
    });
    expect(await screen.findByText("Switched to project Value")).toBeInTheDocument();
    expect(screen.getByText("Detached from the research project")).toBeInTheDocument();

    const calls = apiMock.getSessionProject.mock.calls.length;
    act(() => { handlers["session.project"]({ session_id: "session-one", project: null }); });
    await waitFor(() => expect(apiMock.getSessionProject.mock.calls.length).toBeGreaterThan(calls));
  });

  it("rebuilds the line from a reloaded thread once, and a live frame for the same change adds none", async () => {
    const at = Date.parse("2026-12-01T00:00:00Z") / 1000;
    const change = { from: null, to: "prj_1", pinned: false, reason: "save", name: "Momentum {beta}", message: "saved" };
    apiMock.getSessionThread.mockResolvedValue({
      session_id: "session-one",
      has_more: false,
      cursor: 6,
      items: [
        { seq: 1, ts: at, turn_id: "turn-1", type: "turn_start", prompt: "keep it" },
        { seq: 2, ts: at, turn_id: "turn-1", type: "user", content: "keep it" },
        { seq: 3, ts: at + 1, turn_id: "turn-1", type: "assistant", phase: "commentary", tool_calls: [{ id: "c1", name: "project_write", arguments: {} }] },
        { seq: 4, ts: at + 2, turn_id: "turn-1", type: "tool_result", tool_call_id: "c1", name: "project_write", status: "ok", content: "{}", project_change: change },
        { seq: 5, ts: at + 3, turn_id: "turn-1", type: "assistant", phase: "final", content: "Saved." },
        { seq: 6, ts: at + 3, turn_id: "turn-1", type: "turn_end", status: "completed", summary: "Saved." },
      ],
    });
    const handlers = await renderSession();

    const line = await screen.findByRole("link", { name: "Saved to project Momentum {beta}" });
    expect(line).toHaveAttribute("href", "/projects/prj_1");
    expect(screen.queryByText("saved")).not.toBeInTheDocument();

    act(() => { handlers["project.attached"]({ ...change, turn_id: "turn-1" }); });
    expect(screen.getAllByRole("link", { name: "Saved to project Momentum {beta}" })).toHaveLength(1);

    act(() => { handlers["project.attached"]({ ...change, from: "prj_1", to: null, reason: "detach", name: null, turn_id: "turn-2" }); });
    expect(await screen.findByText("Detached from the research project")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "Saved to project Momentum {beta}" })).toHaveLength(1);
  });
});
