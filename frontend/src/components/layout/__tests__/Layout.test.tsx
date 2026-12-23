import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router";
import { Layout } from "../Layout";
import { api } from "@/lib/api";
import { toast } from "sonner";
import { useSessionsStore } from "@/stores/sessions";

vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));

const sessions = [
  {
    session_id: "session-1",
    title: "A very long session title that must truncate",
  },
];

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => ({
      "app.version": "v0.1.21",
      "layout.agent": "Agent",
      "topbar.actions": "Conversation actions",
      "layout.alphaZoo": "Alpha Zoo",
      "layout.cancel": "Cancel",
      "layout.collapse": "Collapse",
      "layout.confirm": "Confirm",
      "layout.correlation": "Correlation Matrix",
      "layout.dark": "Dark",
      "layout.delete": "Delete",
      "layout.expand": "Expand",
      "layout.home": "Home",
      "layout.language": "Language",
      "layout.light": "Light",
      "layout.mainNavigation": "Main navigation",
      "layout.newChat": "New Chat",
      "layout.noSessions": "No sessions yet",
      "layout.rename": "Rename",
      "layout.reports": "Reports",
      "layout.runtime": "Runtime",
      "layout.sessions": "Sessions",
      "layout.settings": "Settings",
      "layout.sidebar": "Vibe-Trading sidebar",
      "layout.skipToMain": "Skip to main content",
    })[key] ?? key,
    i18n: {
      language: "en",
      languages: ["en"],
      changeLanguage: vi.fn().mockResolvedValue(undefined),
    },
  }),
}));

vi.mock("@/hooks/useDarkMode", () => ({
  useDarkMode: () => ({ dark: false, toggle: vi.fn() }),
}));

vi.mock("@/lib/api", () => ({
  api: {
    listSessions: vi.fn().mockResolvedValue([
      {
        session_id: "session-1",
        title: "A very long session title that must truncate",
      },
    ]),
    searchSessions: vi.fn().mockResolvedValue([]),
    deleteSession: vi.fn().mockResolvedValue(undefined),
    renameSession: vi.fn().mockResolvedValue(undefined),
  },
}));

vi.mock("@/stores/agent", () => ({
  useAgentStore: (selector: (state: {
    sseStatus: string;
    sseRetryAttempt: number;
    streamingSessionId: null;
  }) => unknown) => selector({
    sseStatus: "connected",
    sseRetryAttempt: 0,
    streamingSessionId: null,
  }),
}));

function SwitchSessionButton({ to }: { to: string }) {
  const navigate = useNavigate();
  return (
    <button type="button" onClick={() => navigate(`/agent?session=${to}`)}>
      Switch session
    </button>
  );
}

function renderWithSwitch(to: string) {
  return render(
    <MemoryRouter initialEntries={["/agent?session=session-1"]}>
      <Routes>
        <Route element={<Layout />}>
          <Route path="/agent" element={<SwitchSessionButton to={to} />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

function openSessionActions() {
  fireEvent.click(screen.getByRole("button", { name: /Conversation actions/ }));
}

function renderLayout() {
  return render(
    <MemoryRouter initialEntries={["/agent"]}>
      <Routes>
        <Route element={<Layout />}>
          <Route path="/agent" element={<div>Agent content</div>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  window.localStorage.removeItem("qa-sidebar");
  useSessionsStore.getState().reset();
  vi.mocked(toast.error).mockClear();
  vi.mocked(api.listSessions).mockReset().mockResolvedValue(sessions as never);
  vi.mocked(api.searchSessions).mockReset().mockResolvedValue([]);
  vi.mocked(api.renameSession).mockReset().mockResolvedValue({ status: "ok" });
  vi.mocked(api.deleteSession).mockReset().mockResolvedValue({ status: "ok" });
});

describe("Layout accessibility", () => {
  it("opens one session menu with the full title and dismisses it with Escape", async () => {
    renderLayout();
    await screen.findByText(sessions[0].title);
    openSessionActions();
    expect(screen.getAllByText(sessions[0].title)).toHaveLength(2);
    const rename = screen.getByRole("button", { name: "Rename" });
    fireEvent.keyDown(rename, { key: "Escape" });
    expect(screen.queryByRole("button", { name: "Rename" })).toBeNull();
    expect(screen.getByRole("button", { name: /Conversation actions/ })).toHaveFocus();
  });

  it("uses the current page and selected session for the browser title", async () => {
    render(<MemoryRouter initialEntries={["/agent?session=session-1"]}><Routes><Route element={<Layout />}><Route path="*" element={<div />} /></Route></Routes></MemoryRouter>);
    await screen.findByText(sessions[0].title);
    expect(document.title).toBe(`${sessions[0].title} · Vibe-Trading`);
    fireEvent.click(screen.getByRole("button", { name: "navigation.menu" }));
    fireEvent.click(screen.getByRole("link", { name: "Reports" }));
    await waitFor(() => expect(document.title).toBe("Reports · Vibe-Trading"));
  });
  it("labels landmarks, brand, main content, and the new-chat affordance", () => {
    renderLayout();

    expect(screen.getByRole("complementary", { name: "Vibe-Trading sidebar" })).toHaveClass("max-md:hidden");
    expect(screen.getByRole("navigation", { name: "Main navigation" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Vibe-Trading" })).toBeInTheDocument();
    // One new-chat link while the conversation column is open; the rail adds its own only when collapsed.
    expect(screen.getAllByRole("link", { name: "New Chat" })).toHaveLength(1);
    expect(screen.getByText("Skip to main content")).toHaveAttribute("href", "#main");
    expect(screen.getByRole("main")).toHaveAttribute("id", "main");
    expect(screen.getByRole("main").parentElement).toHaveClass("relative");
    // A second scroll container here lets section jumps move the mobile menu off screen.
    expect(screen.getByRole("main").parentElement).toHaveClass("overflow-clip");
    expect(screen.getByRole("main")).toHaveClass("flex-1", "min-h-0", "overflow-auto");
  });

  it("exposes session actions on keyboard focus and labels the rename input", async () => {
    renderLayout();

    const title = await screen.findByText(sessions[0].title);
    expect(title).toHaveClass("min-w-0", "truncate");

    const more = screen.getByRole("button", { name: /Conversation actions/ });
    expect(more.parentElement).toHaveClass("absolute", "group-hover:opacity-100", "group-focus-within:opacity-100");
    expect(screen.queryByRole("button", { name: "Rename" })).toBeNull();
    openSessionActions();
    const renameButton = screen.getByRole("button", { name: "Rename" });
    fireEvent.click(renameButton);

    expect(screen.getByRole("textbox", { name: `Rename: ${sessions[0].title}` })).toHaveClass(
      "focus:ring-2",
      "focus:ring-primary/40",
    );
  });

  it("does not crash when localStorage access is blocked", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("Blocked", "SecurityError");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Blocked", "SecurityError");
    });

    expect(() => renderLayout()).not.toThrow();
  });

  it("exposes all eleven language choices through a labeled picker", () => {
    renderLayout();

    const picker = screen.getByRole("combobox", { name: "Language" });
    expect(within(picker).getAllByRole("option")).toHaveLength(11);
    expect(picker).toHaveValue("en");
  });

  it("synchronizes the sidebar preference from another tab", () => {
    window.localStorage.setItem("qa-sidebar", "expanded");
    renderLayout();
    const sidebar = screen.getByRole("complementary", { name: "Vibe-Trading sidebar" });
    expect(within(sidebar).getByRole("searchbox")).toBeInTheDocument();

    window.localStorage.setItem("qa-sidebar", "collapsed");
    fireEvent(window, new StorageEvent("storage", { key: "qa-sidebar" }));

    expect(within(sidebar).queryByRole("searchbox")).toBeNull();
    expect(within(sidebar).getByRole("navigation")).toBeInTheDocument();
  });

  it("shows a connection failure instead of an empty history, and retries", async () => {
    vi.mocked(api.listSessions).mockRejectedValueOnce(new Error("Backend unavailable"));
    renderLayout();
    expect(await screen.findByRole("alert")).toHaveTextContent("layout.sessionsLoadFailed");
    expect(screen.getByRole("alert")).not.toHaveTextContent("Backend unavailable");
    expect(screen.queryByText("No sessions yet")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "connection.retry" }));
    expect(await screen.findByText(sessions[0].title)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("retains the rename draft and surfaces a failed save", async () => {
    vi.mocked(api.renameSession).mockRejectedValueOnce(new Error("Rename failed"));
    renderLayout();
    await screen.findByText(sessions[0].title);
    openSessionActions();
    fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "My renamed chat" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("topbar.renameFailed"));
    expect(input).toHaveValue("My renamed chat");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(await screen.findByText("My renamed chat")).toBeInTheDocument();
  });

  it("keeps a failed deletion visible so it can be retried", async () => {
    vi.mocked(api.deleteSession).mockRejectedValueOnce(new Error("Delete failed"));
    renderLayout();
    await screen.findByText(sessions[0].title);
    openSessionActions();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm · Delete" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("topbar.deleteFailed"));
    expect(screen.getAllByText(sessions[0].title)).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Confirm · Delete" }));
    await waitFor(() => expect(screen.queryByText(sessions[0].title)).not.toBeInTheDocument());
  });

  it("does not submit rename twice when Enter is followed by blur", async () => {
    let complete!: (value: { status: string }) => void;
    vi.mocked(api.renameSession).mockReturnValueOnce(new Promise((resolve) => { complete = resolve; }));
    renderLayout();
    await screen.findByText(sessions[0].title);
    openSessionActions();
    fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "Renamed once" } });
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.blur(input);
    expect(api.renameSession).toHaveBeenCalledOnce();
    await act(async () => complete({ status: "ok" }));
    expect(screen.getByText("Renamed once")).toBeInTheDocument();
  });

  it.each(["rename", "delete"])("does not let a stale list undo a completed %s", async (action) => {
    const { container } = renderLayout();
    await screen.findByText(sessions[0].title);
    let resolveList!: (value: typeof sessions) => void;
    vi.mocked(api.listSessions)
      .mockReturnValueOnce(new Promise((resolve) => { resolveList = resolve; }) as never)
      .mockResolvedValueOnce(action === "rename" ? [{ ...sessions[0], title: "New title" }] : []);
    act(() => window.dispatchEvent(new Event("focus")));

    if (action === "rename") {
      openSessionActions();
      fireEvent.click(screen.getByRole("button", { name: "Rename" }));
      fireEvent.change(screen.getByRole("textbox"), { target: { value: "New title" } });
      fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
      await screen.findByText("New title");
    } else {
      openSessionActions();
      fireEvent.click(screen.getByRole("button", { name: "Delete" }));
      fireEvent.click(screen.getByRole("button", { name: "Confirm · Delete" }));
      await waitFor(() => expect(screen.queryByText(sessions[0].title)).not.toBeInTheDocument());
    }
    await act(async () => resolveList(sessions));
    expect(screen.queryByText(sessions[0].title)).not.toBeInTheDocument();
    if (action === "rename") expect(screen.getByText("New title")).toBeInTheDocument();
    expect(container.querySelector("aside .animate-pulse")).toBeNull();
  });

  it("does not re-list when switching to a session that is already listed", async () => {
    vi.mocked(api.listSessions).mockResolvedValue([
      ...sessions,
      { session_id: "session-2", title: "Second session" },
    ] as never);
    renderWithSwitch("session-2");
    await screen.findByText(sessions[0].title);
    await waitFor(() => expect(api.listSessions).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole("button", { name: "Switch session" }));

    await act(async () => {});
    expect(api.listSessions).toHaveBeenCalledTimes(1);
  });

  it("re-lists once without a skeleton when switching to an unlisted session", async () => {
    const { container } = renderWithSwitch("session-from-feishu");
    await screen.findByText(sessions[0].title);
    vi.mocked(api.listSessions).mockReturnValueOnce(new Promise(() => {}));

    fireEvent.click(screen.getByRole("button", { name: "Switch session" }));

    await waitFor(() => expect(api.listSessions).toHaveBeenCalledTimes(2));
    expect(container.querySelector("aside .animate-pulse")).toBeNull();
    expect(screen.getByText(sessions[0].title)).toBeInTheDocument();
  });

  it.each(["metaKey", "ctrlKey"])("remembers column collapse from %s B and restores it from the rail", async (modifier) => {
    const view = renderLayout();
    await screen.findByText(sessions[0].title);
    fireEvent.keyDown(document, { key: "b", [modifier]: true });
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(window.localStorage.getItem("qa-sidebar")).toBe("collapsed");
    view.unmount();
    renderLayout();
    const toggle = screen.getByRole("button", { name: "Expand" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    const rail = within(screen.getByRole("navigation"));
    expect(rail.getByRole("link", { name: "New Chat" })).toHaveAttribute("href", "/agent");
    expect(rail.getByRole("combobox", { name: "Language" })).toBeInTheDocument();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByText(sessions[0].title)).toBeInTheDocument();
    expect(window.localStorage.getItem("qa-sidebar")).toBe("expanded");
  });
});

it("searches recorded conversations through the API and navigates to a match", async () => {
  vi.useFakeTimers();
  try {
    vi.mocked(api.searchSessions).mockResolvedValue([{ session_id: "found", title: "Matching thesis" }]);
    renderLayout();
    fireEvent.change(screen.getByRole("searchbox", { name: "shell.searchSessions" }), { target: { value: "valuation" } });
    await act(async () => { vi.advanceTimersByTime(250); });
    const match = screen.getByRole("link", { name: /Matching thesis/ });
    expect(api.searchSessions).toHaveBeenCalledWith("valuation", expect.any(AbortSignal));
    expect(match).toHaveAttribute("href", "/agent?session=found");
  } finally {
    vi.useRealTimers();
  }
});
