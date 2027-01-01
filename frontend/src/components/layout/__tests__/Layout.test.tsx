import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router";
import { Layout } from "../Layout";
import { api } from "@/lib/api";
import { toast } from "sonner";
import { useSessionsStore } from "@/stores/sessions";

vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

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
      "shell.pin": "Pin chat",
      "shell.unpin": "Unpin chat",
      "shell.pinned": "Pinned",
      "projects.archive": "Archive",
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
    pinChat: vi.fn(),
    archiveChat: vi.fn(),
    deleteSession: vi.fn().mockResolvedValue(undefined),
    renameSession: vi.fn().mockResolvedValue(undefined),
  },
}));

vi.mock("@/stores/agent", () => ({
  useAgentStore: (selector: (state: {
    sseStatus: string;
    sseRetryAttempt: number;
    streamingSessionId: null;
    sessionId: string;
  }) => unknown) => selector({
    sseStatus: "connected",
    sseRetryAttempt: 0,
    streamingSessionId: null,
    sessionId: "session-1",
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
  vi.mocked(api.archiveChat).mockReset().mockResolvedValue({ status: "archived" });
  vi.mocked(api.deleteSession).mockReset().mockResolvedValue({ status: "ok" });
});

describe("Layout accessibility", () => {
  it("offers pin and archive directly without exposing deletion", async () => {
    renderLayout();
    await screen.findByText(sessions[0].title);
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(screen.getByRole("button", { name: "Archive" })).toHaveAccessibleDescription(sessions[0].title);
    vi.mocked(api.pinChat).mockResolvedValueOnce({ pinned_at: "2027-01-01" }).mockResolvedValueOnce({ pinned_at: null });
    vi.mocked(api.listSessions).mockResolvedValueOnce([{ ...sessions[0], pinned_at: "2027-01-01" }]);
    fireEvent.click(screen.getByRole("button", { name: "Pin chat" }));
    await screen.findByRole("region", { name: "Pinned" });
    expect(api.pinChat).toHaveBeenCalledWith("session-1", true);
    fireEvent.click(screen.getByRole("button", { name: "Unpin chat" }));
    await screen.findByRole("button", { name: "Pin chat" });
    expect(api.pinChat).toHaveBeenCalledWith("session-1", false);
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

    fireEvent.keyDown(title, { key: "F2" });
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Escape" });
    expect(screen.queryByRole("textbox")).toBeNull();
    fireEvent.contextMenu(screen.getByText(sessions[0].title));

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
    fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "My renamed chat" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("topbar.renameFailed"));
    expect(input).toHaveValue("My renamed chat");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(await screen.findByText("My renamed chat")).toBeInTheDocument();
  });

  it("keeps a failed archive visible for retry without deleting the conversation", async () => {
    vi.mocked(api.archiveChat).mockRejectedValueOnce(new Error("offline"));
    renderLayout();
    await screen.findByText(sessions[0].title);
    fireEvent.click(screen.getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("settings.archiveError"));
    vi.mocked(api.listSessions).mockResolvedValueOnce([]);
    fireEvent.click(screen.getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(screen.queryByText(sessions[0].title)).not.toBeInTheDocument());
    expect(api.deleteSession).not.toHaveBeenCalled();
  });

  it("does not submit rename twice when Enter is followed by blur", async () => {
    let complete!: (value: { status: string }) => void;
    vi.mocked(api.renameSession).mockReturnValueOnce(new Promise((resolve) => { complete = resolve; }));
    renderLayout();
    await screen.findByText(sessions[0].title);
    fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "Renamed once" } });
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.blur(input);
    expect(api.renameSession).toHaveBeenCalledOnce();
    await act(async () => complete({ status: "ok" }));
    expect(screen.getByText("Renamed once")).toBeInTheDocument();
  });

  it.each(["rename", "archive"])("does not let a stale list undo a completed %s", async (action) => {
    const { container } = renderLayout();
    await screen.findByText(sessions[0].title);
    let resolveList!: (value: typeof sessions) => void;
    vi.mocked(api.listSessions)
      .mockReturnValueOnce(new Promise((resolve) => { resolveList = resolve; }) as never)
      .mockResolvedValueOnce(action === "rename" ? [{ ...sessions[0], title: "New title" }] : []);
    act(() => window.dispatchEvent(new Event("focus")));

    if (action === "rename") {
      fireEvent.click(screen.getByRole("button", { name: "Rename" }));
      fireEvent.change(screen.getByRole("textbox"), { target: { value: "New title" } });
      fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
      await screen.findByText("New title");
    } else {
      fireEvent.click(screen.getByRole("button", { name: "Archive" }));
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

describe("Desktop history startup", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  function startDesktop() {
    const stream = new EventTarget();
    const remove = vi.fn();
    vi.stubGlobal("vibeDesktop", {
      onAvailability: (listener: (online: boolean) => void) => { listener(true); return remove; },
    });
    vi.stubGlobal("EventSource", class {
      addEventListener = stream.addEventListener.bind(stream);
      close = vi.fn();
    });
    const { unmount } = renderLayout();
    return { stream, remove, unmount };
  }

  it("takes one subscribed snapshot and keeps later invalidations", async () => {
    const { stream, unmount, remove } = startDesktop();
    expect(api.listSessions).not.toHaveBeenCalled();
    const change = () => stream.dispatchEvent(new MessageEvent("sessions.changed", { data: "{}" }));
    await act(async () => { change(); });
    expect(api.listSessions).toHaveBeenCalledTimes(1);
    act(() => { change(); });
    await waitFor(() => expect(api.listSessions).toHaveBeenCalledTimes(2));
    unmount();
    expect(remove).toHaveBeenCalledOnce();
  });

  it("still reads history if the local stream never opens", async () => {
    vi.useFakeTimers();
    startDesktop();
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(api.listSessions).toHaveBeenCalledTimes(1);
    expect(useSessionsStore.getState().sessions).toEqual(sessions);
  });
});

describe("Mobile web shell", () => {
  beforeEach(() => {
    useSessionsStore.getState().reset();
    vi.mocked(api.listSessions).mockReset().mockResolvedValue(sessions as never);
    const query = window.matchMedia("all");
    vi.spyOn(window, "matchMedia").mockReturnValue({ ...query, matches: true });
    // jsdom has no top layer. Real dialog focus and dismissal are checked
    // in a browser. These stubs expose open/closed state for DOM assertions.
    Object.defineProperties(HTMLDialogElement.prototype, {
      showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true; } },
      close: { configurable: true, value(this: HTMLDialogElement) { this.open = false; } },
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
    Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
  });

  it("opens all destinations and recent sessions without a permanent rail", async () => {
    renderLayout();
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "New Chat" })).toHaveAttribute("href", "/agent");
    fireEvent.click(screen.getByRole("button", { name: "navigation.menu" }));
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(within(screen.getByRole("dialog")).getByRole("navigation").querySelectorAll("a")).toHaveLength(14);
    expect(screen.getByRole("combobox", { name: "Language" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "navigation.close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Sessions" }));
    fireEvent.click(await screen.findByText(sessions[0].title));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("banner")).toHaveTextContent(sessions[0].title);
  });

  it("returns to the active chat from Reports and keeps New Chat separate", async () => {
    render(
      <MemoryRouter initialEntries={["/reports"]}>
        <Routes>
          <Route element={<Layout />}>
            <Route path="/reports" element={<div>Library</div>} />
            <Route path="/agent" element={<div>Assistant</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );
    const nav = screen.getByRole("navigation", { name: "Main navigation" });
    await waitFor(() => expect(within(nav).getByRole("link", { name: "mobile.chat" }))
      .toHaveAttribute("href", "/agent?session=session-1"));
    expect(screen.getByRole("link", { name: "New Chat" })).toHaveAttribute("href", "/agent");
    fireEvent.click(within(nav).getByRole("link", { name: "mobile.chat" }));
    expect(await screen.findByText("Assistant")).toBeVisible();
    expect(screen.getByRole("banner")).toHaveTextContent(sessions[0].title);
  });

  it("refreshes an open list on a remote change, coalesces bursts and unsubscribes", async () => {
    const stream = new EventTarget();
    const close = vi.fn();
    const sources: string[] = [];
    vi.stubGlobal("EventSource", class {
      constructor(url: string) { sources.push(url); }
      addEventListener = stream.addEventListener.bind(stream);
      close = close;
    });
    vi.mocked(api.listSessions).mockResolvedValueOnce([]);
    const { unmount } = renderLayout();
    await waitFor(() => expect(useSessionsStore.getState().phase).toBe("settled"));
    expect(sources).toEqual(["/sessions/list/changes"]);
    expect(useSessionsStore.getState().sessions).toEqual([]);
    act(() => {
      for (let i = 0; i < 3; i++) {
        stream.dispatchEvent(new MessageEvent("sessions.changed", { data: "{}" }));
      }
    });
    await waitFor(() => expect(useSessionsStore.getState().sessions).toEqual(sessions));
    expect(api.listSessions).toHaveBeenCalledTimes(2);
    unmount();
    expect(close).toHaveBeenCalledOnce();
  });

  it("keeps Reports selected when reading an individual run", () => {
    render(
      <MemoryRouter initialEntries={["/runs/sample"]}>
        <Routes>
          <Route element={<Layout />}>
            <Route path="/runs/:runId" element={<div>Report</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByRole("link", { name: "Reports" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("button", { name: "navigation.menu" })).not.toHaveAttribute("data-current");
  });

  it("finds a session created on another client on return to the foreground", async () => {
    vi.mocked(api.listSessions).mockResolvedValueOnce([]);
    renderLayout();
    await waitFor(() => expect(useSessionsStore.getState().phase).toBe("settled"));
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
      window.dispatchEvent(new Event("focus"));
    });
    await waitFor(() => expect(useSessionsStore.getState().sessions).toHaveLength(1));
    expect(api.listSessions).toHaveBeenCalledTimes(2);
  });

  it("tracks the visual keyboard viewport without changing the layout on pinch zoom", async () => {
    const viewport = Object.assign(new EventTarget(), { height: 620, offsetTop: 0, scale: 1 });
    vi.stubGlobal("visualViewport", viewport);
    const { container } = renderLayout();
    await waitFor(() => expect(useSessionsStore.getState().phase).toBe("settled"));
    const shell = container.querySelector<HTMLElement>(".phone-shell")!;
    // 100vh includes the browser toolbar on Android and clips the tabs.
    expect(shell.classList.contains("h-screen")).toBe(false);
    viewport.height = 325;
    viewport.offsetTop = 30;
    viewport.dispatchEvent(new Event("resize"));
    expect(shell.style.getPropertyValue("--phone-height")).toBe("325px");
    expect(shell.style.getPropertyValue("--phone-top")).toBe("30px");
    viewport.scale = 2;
    viewport.height = 180;
    viewport.dispatchEvent(new Event("scroll"));
    expect(shell.style.getPropertyValue("--phone-height")).toBe("325px");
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
