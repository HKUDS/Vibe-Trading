import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router";
import i18n, { type SupportedLanguageCode } from "@/i18n";
import { ApiError } from "@/lib/api";
import { Desk } from "../Desk";
import { DeskRun } from "../DeskRun";

const { desk, getDeskRun, deskSseUrl, retryDeskRun } = vi.hoisted(() => ({
  desk: { compose: vi.fn(), catalog: vi.fn(), definition: vi.fn(), runs: vi.fn(), plan: vi.fn(), create: vi.fn(), copy: vi.fn(), launch: vi.fn(), debates: vi.fn() },
  getDeskRun: vi.fn(),
  deskSseUrl: vi.fn(),
  retryDeskRun: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), api: { desk, getDeskRun, deskSseUrl, retryDeskRun } }));

async function loadDeskLocale(language: SupportedLanguageCode) {
  await i18n.changeLanguage(language);
  // The languageChanged handler imports the bundle after changeLanguage resolves.
  await waitFor(() => expect(i18n.hasResourceBundle(language, "translation")).toBe(true));
}

beforeEach(async () => {
  await i18n.changeLanguage("en");
  desk.catalog.mockReset().mockResolvedValue({ templates: ["builtin/investment_committee"], definitions: [] });
  desk.definition.mockReset().mockImplementation(async (id: string) => ({ definition_id: id }));
  desk.runs.mockReset().mockResolvedValue([{ id: "prior", definition_id: "builtin/investment_committee", status: "completed" }]);
  desk.plan.mockReset().mockImplementation(async (id: string) => ({
    definition_id: id, revision: 1, schema_version: 1, as_of: null,
    data_requirements: [{ data_surface: "income_statement", tool_name: "financial_statements", required: true }],
    variables: [{ name: "target", value_type: "instrument", required: true }],
    budget: { tokens: 3000000, requests: null, seconds: 1200 },
  }));
  desk.copy.mockReset().mockResolvedValue({ definition_id: "user/local" });
  desk.launch.mockReset().mockResolvedValue({ id: "new-run", status: "pending" });
  desk.debates.mockReset().mockResolvedValue([]);
  getDeskRun.mockReset();
  retryDeskRun.mockReset().mockResolvedValue({ id: "resumed-run", status: "pending" });
  deskSseUrl.mockReset().mockResolvedValue("/api/desk/runs/new-run/events");
});

afterEach(() => vi.unstubAllGlobals());

it("opens a new workflow directly in the editor without a template", async () => {
  desk.create.mockResolvedValue({ definition_id: "user/custom" });
  function Editor() {
    return <div>{useLocation().search}</div>;
  }
  render(<MemoryRouter><Routes><Route path="/" element={<Desk />} /><Route path="/desk/edit" element={<Editor />} /></Routes></MemoryRouter>);
  fireEvent.click(await screen.findByText("Start from scratch"));
  fireEvent.change(screen.getByLabelText(/Workflow ID/), { target: { value: "custom" } });
  fireEvent.click(screen.getByRole("button", { name: "Create workflow" }));
  expect(await screen.findByText("?id=user%2Fcustom")).toBeVisible();
  expect(desk.create).toHaveBeenCalledWith("user/custom");
  expect(desk.copy).not.toHaveBeenCalled();
});

it("lists actual plans, uses a namespaced copy, and opens saved workflows and past runs", async () => {
  render(<Desk />, { wrapper: MemoryRouter });
  fireEvent.click(await screen.findByRole("button", { name: "Investment Committee" }));
  expect(await screen.findByText("income_statement")).toBeVisible();
  expect(screen.getByText("3,000,000")).toBeVisible();
  expect(screen.getByRole("button", { name: "Run Desk" })).toBeEnabled();

  fireEvent.change(screen.getByLabelText("Copy ID (letters, numbers, _ or -)"), { target: { value: "local" } });
  fireEvent.click(screen.getByRole("button", { name: "Copy template" }));
  expect(desk.copy).toHaveBeenCalledWith("builtin/investment_committee", "user/local");
  expect(await screen.findByRole("link", { name: "Open editor" })).toHaveAttribute("href", "/desk/edit?id=user%2Flocal");
  expect(within(screen.getByRole("link", { name: /Investment Committee/ })).getByText("Completed")).toBeVisible();
});

it("carries inputs and cutoff to the copied plan only", async () => {
  render(<Desk />, { wrapper: MemoryRouter });
  fireEvent.click(await screen.findByRole("button", { name: "Investment Committee" }));
  fireEvent.change(await screen.findByLabelText("Instrument"), { target: { value: "DEMO" } });
  fireEvent.change(screen.getByLabelText("Evidence cutoff"), { target: { value: "2026-01-02T08:30" } });
  fireEvent.change(screen.getByLabelText("Copy ID (letters, numbers, _ or -)"), { target: { value: "local" } });
  fireEvent.click(screen.getByRole("button", { name: "Copy template" }));
  await screen.findByRole("link", { name: "Open editor" });
  expect(desk.plan).toHaveBeenLastCalledWith("user/local", new Date("2026-01-02T08:30").toISOString());
  expect(screen.getByLabelText("Instrument")).toHaveValue("DEMO");
  expect(screen.getByLabelText("Evidence cutoff")).toHaveValue("2026-01-02T08:30");
  fireEvent.click(screen.getByRole("button", { name: "Investment Committee" }));
  await screen.findByRole("button", { name: "Copy template" });
  expect(screen.getByLabelText("Instrument")).toHaveValue("");
  expect(screen.getByLabelText("Evidence cutoff")).toHaveValue("");
});

it("launches the displayed revision with the entered target and opens its run page", async () => {
  function Destination() {
    return <p>{useLocation().pathname}</p>;
  }
  render(<MemoryRouter initialEntries={["/desk?definition=builtin%2Finvestment_committee"]}>
    <Routes>
      <Route path="/desk" element={<Desk />} />
      <Route path="/desk/runs/:runId" element={<Destination />} />
    </Routes>
  </MemoryRouter>);

  const run = await screen.findByRole("button", { name: "Run Desk" });
  fireEvent.click(run);
  expect(desk.launch).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Instrument"), { target: { value: "DEMO" } });
  fireEvent.click(run);
  expect(desk.launch).toHaveBeenCalledExactlyOnceWith({
    definition_id: "builtin/investment_committee", revision: 1, user_vars: { target: "DEMO" }, language: "en",
  });
  expect(await screen.findByText("/desk/runs/new-run")).toBeVisible();
});

it("submits the historical cutoff and keeps the plan visible when launch is rejected", async () => {
  const cutoff = "2026-01-02T08:30";
  desk.launch.mockRejectedValue(new ApiError("Historical Desk runs require frozen collectors. Live research tools are disabled.", 400));
  render(<MemoryRouter initialEntries={["/desk?definition=builtin%2Finvestment_committee"]}><Desk /></MemoryRouter>);
  const run = await screen.findByRole("button", { name: "Run Desk" });
  fireEvent.change(screen.getByLabelText("Instrument"), { target: { value: "DEMO" } });
  fireEvent.change(screen.getByLabelText("Evidence cutoff"), { target: { value: cutoff } });
  fireEvent.click(run);
  expect(desk.launch).toHaveBeenCalledExactlyOnceWith({
    definition_id: "builtin/investment_committee", revision: 1, user_vars: { target: "DEMO" },
    as_of: new Date(cutoff).toISOString(), language: "en",
  });
  expect(await screen.findByRole("alert")).toHaveTextContent("Historical Desk runs require frozen collectors.");
  expect(screen.getByRole("button", { name: "Run Desk" })).toBeEnabled();
  expect(screen.getByLabelText("Instrument")).toHaveValue("DEMO");
});

it("localizes the model configuration error next to the run button and links to Settings", async () => {
  await loadDeskLocale("zh-CN");
  desk.launch.mockRejectedValue(Object.assign(new Error("Use the model settings"), { code: "desk_model_key_missing" }));
  render(<MemoryRouter initialEntries={["/desk?definition=builtin%2Finvestment_committee"]}><Desk /></MemoryRouter>);
  const run = await screen.findByRole("button", { name: i18n.t("desk.run") });
  fireEvent.change(screen.getByLabelText(i18n.t("desk.target")), { target: { value: "DEMO" } });
  fireEvent.click(run);
  expect(desk.launch).toHaveBeenCalledExactlyOnceWith({
    definition_id: "builtin/investment_committee", revision: 1, user_vars: { target: "DEMO" }, language: "zh-CN",
  });
  expect(await screen.findByRole("alert")).toHaveTextContent("请在设置中为模型提供商添加 API 密钥。");
  expect(screen.getByRole("link", { name: "打开模型设置" })).toHaveAttribute("href", "/settings");
});

it.each([
  ["desk_undeclared_user_vars", "当前流程未声明部分输入。请刷新计划后重试。"],
  ["desk_missing_user_vars", "请填写所有必填字段后重试。"],
])("localizes the %s launch error next to Run Desk", async (code, message) => {
  await loadDeskLocale("zh-CN");
  desk.launch.mockRejectedValue(new ApiError("Server input error", 422, code));
  render(<MemoryRouter initialEntries={["/desk?definition=builtin%2Finvestment_committee"]}><Desk /></MemoryRouter>);
  const run = await screen.findByRole("button", { name: i18n.t("desk.run") });
  fireEvent.change(screen.getByLabelText(i18n.t("desk.target")), { target: { value: "DEMO" } });
  fireEvent.click(run);

  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(run).toBeEnabled();
  expect(screen.getByLabelText(i18n.t("desk.target"))).toHaveValue("DEMO");
  expect(screen.queryByRole("link", { name: i18n.t("desk.openModelSettings") })).toBeNull();
});

it("shows migration results and manual confirmations from the Desk catalog", async () => {
  desk.catalog.mockResolvedValue({
    templates: [], definitions: ["user/local"],
    migration_report: "# Desk migration report\n\n## local.yaml\n\n- Manual confirmation: Review this role.\n",
  });
  render(<Desk />, { wrapper: MemoryRouter });
  fireEvent.click(await screen.findByText("Desk migration report"));
  expect(screen.getByRole("heading", { name: "local.yaml" })).toBeVisible();
  expect(screen.getByText("Manual confirmation: Review this role.")).toBeVisible();
});

it("shows the original name and secondary ID in the catalog, plan and recent runs", async () => {
  const id = "user/credit-research";
  const originalName = "Credit: 収益 & FX";
  desk.catalog.mockResolvedValue({ templates: [], definitions: [id, "user/plain-workflow"] });
  desk.runs.mockResolvedValue([
    { id: "named-run", definition_id: id, status: "completed" },
    { id: "old-run", definition_id: "user/removed-workflow", status: "completed" },
  ]);
  desk.definition.mockImplementation(async (definitionId: string) => {
    if (definitionId === "user/removed-workflow") throw new ApiError("Definition not found", 404);
    return { definition_id: definitionId, display_name: definitionId === id ? originalName : null };
  });
  render(<Desk />, { wrapper: MemoryRouter });

  const button = await screen.findByRole("button", { name: originalName });
  expect(button).toHaveAttribute("aria-description", id);
  expect(within(button).getByText(id)).toHaveClass("font-mono", "text-xs");
  expect(within(screen.getByRole("button", { name: "plain workflow" })).queryByText("user/plain-workflow")).toBeNull();

  const link = screen.getByRole("link", { name: new RegExp(originalName) });
  expect(link).toHaveAttribute("href", "/desk/runs/named-run");
  expect(within(link).getByText(id)).toHaveClass("font-mono", "text-xs");
  const oldRun = screen.getByRole("link", { name: /removed workflow/ });
  expect(within(oldRun).queryByText("user/removed-workflow")).toBeNull();

  fireEvent.click(button);
  const heading = await screen.findByRole("heading", { name: originalName, level: 3 });
  expect(heading.nextElementSibling).toHaveTextContent(id);
  expect(heading.nextElementSibling).toHaveClass("font-mono", "text-xs");
  expect(desk.plan).toHaveBeenCalledExactlyOnceWith(id);
});

it.each([
  ["Credit: 収益 & FX", "Credit: 収益 & FX"],
  [undefined, "Desk run"],
])("sets the run heading from optional definition display_name %s", async (displayName, heading) => {
  const id = "user/credit-research";
  getDeskRun.mockResolvedValue({ id: "prior", kind: "desk", preset_name: id, status: "completed" });
  desk.definition.mockResolvedValue({ definition_id: id, display_name: displayName });
  render(<MemoryRouter initialEntries={["/desk/runs/prior"]}>
    <Routes><Route path="/desk/runs/:runId" element={<DeskRun />} /></Routes>
  </MemoryRouter>);

  expect(await screen.findByRole("heading", { name: heading, level: 1 })).toBeVisible();
  const identifier = await screen.findByText(id);
  if (displayName) {
    expect(identifier).toHaveClass("font-mono", "text-xs");
  } else {
    expect(identifier).not.toHaveClass("font-mono");
  }
});

it("lists the name frozen for each run while the catalog shows the renamed definition", async () => {
  const id = "user/local";
  desk.catalog.mockResolvedValue({ templates: [], definitions: [id] });
  desk.definition.mockResolvedValue({ definition_id: id, display_name: "Current name" });
  desk.runs.mockResolvedValue([
    { id: "a", definition_id: id, revision: 1, display_name: "First name", status: "completed" },
    { id: "b", definition_id: id, revision: 2, display_name: "Second name", status: "completed" },
    { id: "c", definition_id: id, revision: 3, status: "completed" },
  ]);
  render(<Desk />, { wrapper: MemoryRouter });

  expect(await screen.findByRole("button", { name: "Current name" })).toBeVisible();
  expect(screen.getByRole("link", { name: /First name/ })).toHaveAttribute("href", "/desk/runs/a");
  expect(screen.getByRole("link", { name: /Second name/ })).toHaveAttribute("href", "/desk/runs/b");
  expect(screen.getByRole("link", { name: "local Completed" })).toHaveAttribute("href", "/desk/runs/c");
  expect(screen.queryByRole("link", { name: /Current name/ })).toBeNull();
});

it("uses the frozen name and ID on the run page without the current definition", async () => {
  getDeskRun.mockResolvedValue({
    id: "prior", kind: "desk", preset_name: "launch_alias", status: "completed",
    definition_id: "user/credit-research", revision: 2, display_name: "Credit: 収益 & FX",
  });
  desk.definition.mockRejectedValue(new ApiError("Definition not found", 404));
  render(<MemoryRouter initialEntries={["/desk/runs/prior"]}>
    <Routes><Route path="/desk/runs/:runId" element={<DeskRun />} /></Routes>
  </MemoryRouter>);

  expect(await screen.findByRole("heading", { name: "Credit: 収益 & FX", level: 1 })).toBeVisible();
  expect(screen.getByText("user/credit-research")).toHaveClass("font-mono", "text-xs");
  expect(desk.definition).not.toHaveBeenCalled();
});

it("uses the language of the run page for primary step labels and retains the identifiers", async () => {
  await loadDeskLocale("zh-CN");
  getDeskRun.mockResolvedValue({
    id: "prior", kind: "desk", preset_name: "builtin/investment_committee", status: "completed",
    tasks: [
      { id: "collect", agent_id: "collect", status: "completed" },
      { id: "bull_bear_debate", agent_id: "bull_bear_debate", status: "completed" },
    ],
    desk_steps: {
      collect: { kind: "collect" },
      bull_bear_debate: { kind: "debate", name_en: "Bull–Bear Debate", name_zh: "多空辩论" },
    },
  });
  const { container } = render(<MemoryRouter initialEntries={["/desk/runs/prior"]}>
    <Routes><Route path="/desk/runs/:runId" element={<DeskRun />} /></Routes>
  </MemoryRouter>);
  expect(await screen.findAllByText(i18n.t("desk.collect"))).toHaveLength(2);
  for (const layout of ["wide", "narrow"]) {
    const dashboard = within(container.querySelector<HTMLElement>(`[data-agent-layout="${layout}"]`)!);
    const primary = dashboard.getByText("多空辩论").parentElement;
    const secondary = dashboard.getByText("bull_bear_debate").parentElement;
    expect(primary?.nextElementSibling).toBe(secondary);
  }
  await act(() => i18n.changeLanguage("ar"));
  expect(await screen.findAllByText("مناظرة الصعود والهبوط")).toHaveLength(2);
  await act(() => i18n.changeLanguage("en"));
  expect(await screen.findAllByText("Bull–Bear Debate")).toHaveLength(2);
});

it("refreshes task progress and the terminal report from the existing Swarm SSE stream", async () => {
  const streams: TestStream[] = [];
  class TestStream extends EventTarget {
    close = vi.fn();
    onerror?: () => void;
    constructor(readonly url: string) {
      super();
      streams.push(this);
    }
  }
  vi.stubGlobal("EventSource", TestStream);
  const snapshot = { id: "new-run", kind: "desk", preset_name: "builtin/investment_committee" };
  getDeskRun.mockResolvedValueOnce({ ...snapshot, status: "pending" });
  render(<MemoryRouter initialEntries={["/desk/runs/new-run"]}>
    <Routes><Route path="/desk/runs/:runId" element={<DeskRun />} /></Routes>
  </MemoryRouter>);
  await waitFor(() => expect(streams[0]?.url).toBe("/api/desk/runs/new-run/events"));
  expect(screen.getByText("Pending", { selector: "[role=status]" })).toBeVisible();
  expect(deskSseUrl).toHaveBeenCalledWith("new-run", 0);

  getDeskRun.mockResolvedValue({
    ...snapshot, status: "running", tasks: [{ id: "collect", agent_id: "collect", status: "in_progress" }],
  });
  act(() => { streams[0].dispatchEvent(new MessageEvent("task_started", { lastEventId: "4" })); });
  expect(await screen.findByText("Running", { selector: "[role=status]" })).toBeVisible();
  expect(screen.getAllByText("collect").length).toBeGreaterThan(0);

  vi.useFakeTimers();
  try {
    act(() => streams[0].onerror?.());
    await act(async () => vi.advanceTimersByTimeAsync(1800));
    expect(streams[0].close).toHaveBeenCalled();
    expect(deskSseUrl).toHaveBeenLastCalledWith("new-run", 4);
    expect(streams).toHaveLength(2);
  } finally {
    vi.useRealTimers();
  }

  getDeskRun.mockResolvedValue({ ...snapshot, status: "completed", final_report: "# Research result" });
  act(() => { streams[1].dispatchEvent(new MessageEvent("done")); });
  expect(await screen.findByRole("heading", { name: "Research result" })).toBeVisible();
  expect(screen.getByText("Completed", { selector: "[role=status]" })).toBeVisible();
  expect(desk.debates).toHaveBeenCalledWith("new-run");
  expect(streams[1].close).toHaveBeenCalled();
});

const runFixture = { id: "new-run", kind: "desk", preset_name: "builtin/investment_committee", status: "running" };

it("shows global recorded usage and keeps missing limits distinct from zero", async () => {
  getDeskRun.mockResolvedValue({
    ...runFixture, status: "completed",
    lead: {
      status: "partial", subtasks: [], evidence_ids: ["e1", "e2"],
      required_progress: { completed: 1, total: 3 }, missing_steps: ["risk", "valuation"],
      usage: { tokens_used: 12480, token_budget: null, requests: 8, unavailable_requests: 0 },
    },
  });
  render(<MemoryRouter initialEntries={["/desk/runs/new-run"]}>
    <Routes><Route path="/desk/runs/:runId" element={<DeskRun />} /></Routes>
  </MemoryRouter>);

  expect((await screen.findByText("Total tokens recorded")).nextElementSibling).toHaveTextContent("12,480");
  expect(screen.getByRole("progressbar", { name: "Required steps completed" })).toHaveAttribute("value", "1");
  expect(screen.getByText("risk")).toBeVisible();
  expect(screen.getByText("Evidence · 2")).toBeVisible();
  expect(screen.getByText("Token limit").nextElementSibling).toHaveTextContent("—");
  expect(screen.getByText("Requests", { exact: true }).nextElementSibling).toHaveTextContent("8");
  expect(screen.getByText("Requests with unknown usage").nextElementSibling).toHaveTextContent("0");
});

async function mountRunningDesk() {
  const streams: TestStream[] = [];
  class TestStream extends EventTarget {
    close = vi.fn();
    onerror?: () => void;
    constructor() {
      super();
      streams.push(this);
    }
  }
  vi.stubGlobal("EventSource", TestStream);
  getDeskRun.mockResolvedValue(runFixture);
  render(<MemoryRouter initialEntries={["/desk/runs/new-run"]}>
    <Routes><Route path="/desk/runs/:runId" element={<DeskRun />} /></Routes>
  </MemoryRouter>);
  await waitFor(() => expect(streams).toHaveLength(1));
  return streams;
}

it("rejects replayed SSE ids and coalesces overlapping detail reads", async () => {
  const [stream] = await mountRunningDesk();
  const detail = Promise.withResolvers<typeof runFixture>();
  getDeskRun.mockReturnValueOnce(detail.promise);
  const update = async (id: number) => {
    await act(async () => { stream.dispatchEvent(new MessageEvent("task_started", { lastEventId: String(id) })); });
  };
  await update(8);
  await update(8);
  await update(7);
  await update(9);
  await update(10);
  expect(getDeskRun).toHaveBeenCalledTimes(2);
  await act(async () => detail.resolve(runFixture));
  expect(getDeskRun).toHaveBeenCalledTimes(3);
  await update(10);
  await update(7);
  expect(getDeskRun).toHaveBeenCalledTimes(3);

  vi.useFakeTimers();
  try {
    act(() => stream.onerror?.());
    await act(async () => vi.advanceTimersByTimeAsync(1800));
    expect(deskSseUrl).toHaveBeenLastCalledWith("new-run", 10);
  } finally {
    vi.useRealTimers();
  }
});

it("retries after done through a failed read and a stale running snapshot", async () => {
  const [stream] = await mountRunningDesk();
  getDeskRun.mockRejectedValueOnce(new Error("Temporary detail failure"))
    .mockResolvedValueOnce(runFixture)
    .mockResolvedValue({ ...runFixture, status: "completed", final_report: "# Recovered result" });
  vi.useFakeTimers();
  try {
    await act(async () => { stream.dispatchEvent(new MessageEvent("done")); });
    expect(stream.close).toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Reload progress" })).toBeEnabled();
    await act(async () => vi.runAllTimersAsync());
    expect(screen.getByRole("heading", { name: "Recovered result" })).toBeVisible();
    expect(getDeskRun).toHaveBeenCalledTimes(4);
  } finally {
    vi.useRealTimers();
  }
});

it("caps automatic retries after done and retains manual recovery", async () => {
  const [stream] = await mountRunningDesk();
  getDeskRun.mockRejectedValue(new Error("Temporary detail failure"));
  vi.useFakeTimers();
  try {
    await act(async () => { stream.dispatchEvent(new MessageEvent("done")); });
    await act(async () => vi.runAllTimersAsync());
    expect(getDeskRun).toHaveBeenCalledTimes(7); // Initial, done, and five retries.
    getDeskRun.mockResolvedValue({ ...runFixture, status: "completed", final_report: "# Manual result" });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Reload progress" })));
    expect(screen.getByRole("heading", { name: "Manual result" })).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it.each(["/other", "/desk?definition=user%2Fsecond"])("keeps %s open when an earlier copy completes", async (destination) => {
  const pending = Promise.withResolvers<{ definition_id: string }>();
  desk.copy.mockReturnValueOnce(pending.promise);
  function CurrentRoute() {
    const { pathname, search } = useLocation();
    return <output aria-label="Current route">{pathname + search}</output>;
  }
  render(<MemoryRouter initialEntries={["/desk?definition=builtin%2Finvestment_committee"]}>
    <Link to={destination}>Leave plan</Link>
    <CurrentRoute />
    <Routes><Route path="/desk" element={<Desk />} /><Route path="/other" element={<p>Other route</p>} /></Routes>
  </MemoryRouter>);
  fireEvent.change(await screen.findByLabelText("Copy ID (letters, numbers, _ or -)"), { target: { value: "local" } });
  fireEvent.click(screen.getByRole("button", { name: "Copy template" }));
  expect(desk.copy).toHaveBeenCalledOnce();
  expect(screen.getByRole("button", { name: "Preview plan" })).toBeDisabled();
  fireEvent.click(screen.getByRole("link", { name: "Leave plan" }));
  await act(async () => pending.resolve({ definition_id: "user/local" }));
  expect(screen.getByLabelText("Current route")).toHaveTextContent(destination);
});

it("localizes a Desk API status without displaying its server message", async () => {
  await loadDeskLocale("fa");
  desk.plan.mockRejectedValueOnce(new ApiError("Internal details", 404));
  render(<MemoryRouter initialEntries={["/desk?definition=user%2Fmissing"]}><Desk /></MemoryRouter>);
  expect(await screen.findByRole("alert")).toHaveTextContent("منبع میز پیدا نشد.");
});

it("stops the done retry timer when the run page is left", async () => {
  const [stream] = await mountRunningDesk();
  getDeskRun.mockRejectedValue(new Error("Temporary detail failure"));
  vi.useFakeTimers();
  try {
    await act(async () => { stream.dispatchEvent(new MessageEvent("done")); });
    expect(getDeskRun).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole("link", { name: "Back to Desk" }));
    await act(async () => vi.runAllTimersAsync());
    expect(getDeskRun).toHaveBeenCalledTimes(2);
  } finally {
    vi.useRealTimers();
  }
});

it("saves a team from the question and opens the editor without starting research", async () => {
  desk.compose.mockResolvedValue({ definition: { definition_id: "user/team-abc" } });
  function Editor() {
    return <div>{useLocation().search}</div>;
  }
  render(<MemoryRouter><Routes><Route path="/" element={<Desk />} /><Route path="/desk/edit" element={<Editor />} /></Routes></MemoryRouter>);
  const button = await screen.findByRole("button", { name: "Build my team" });
  expect(button).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Research question"), { target: { value: "Compare two ETFs" } });
  fireEvent.click(button);
  expect(await screen.findByText("?id=user%2Fteam-abc")).toBeVisible();
  expect(desk.compose).toHaveBeenCalledWith("Compare two ETFs");
  expect(desk.launch).not.toHaveBeenCalled();
});


it.each([
  ["failed", undefined], ["cancelled", undefined], ["completed", "partial"],
])("offers a new run for unfinished Desk status %s / %s", async (status, leadStatus) => {
  getDeskRun.mockResolvedValue({
    ...runFixture, status,
    ...(leadStatus && { lead: { status: leadStatus, usage: {}, subtasks: [], evidence_ids: [] } }),
  });
  function Destination() { return <p>Resumed run page</p>; }
  render(<MemoryRouter initialEntries={["/desk/runs/new-run"]}><Routes>
    <Route path="/desk/runs/:runId" element={<DeskRun />} />
    <Route path="/desk/runs/resumed-run" element={<Destination />} />
  </Routes></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Resume unfinished work" }));
  expect(retryDeskRun).toHaveBeenCalledExactlyOnceWith("new-run", true);
  expect(await screen.findByText("Resumed run page")).toBeVisible();
});

it("can restart a failed Desk and keeps retry errors visible", async () => {
  getDeskRun.mockResolvedValue({ ...runFixture, status: "failed" });
  retryDeskRun.mockRejectedValue(new ApiError("Cannot resume", 409));
  render(<MemoryRouter initialEntries={["/desk/runs/new-run"]}><Routes>
    <Route path="/desk/runs/:runId" element={<DeskRun />} />
  </Routes></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Run again from scratch" }));
  expect(retryDeskRun).toHaveBeenCalledExactlyOnceWith("new-run", false);
  expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("desk.errors.conflict"));
  expect(screen.getByRole("button", { name: "Resume unfinished work" })).toBeEnabled();
});


it("offers only supported recovery actions for history without a compatible checkpoint", async () => {
  getDeskRun.mockResolvedValue({ ...runFixture, status: "failed", can_resume: false, can_retry: true });
  render(<MemoryRouter initialEntries={["/desk/runs/new-run"]}><Routes>
    <Route path="/desk/runs/:runId" element={<DeskRun />} />
  </Routes></MemoryRouter>);
  expect(await screen.findByRole("button", { name: "Run again from scratch" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Resume unfinished work" })).toBeNull();
});

it.each(["catalog", "runs"] as const)("retries only the failed Desk %s read", async (source) => {
  desk[source].mockRejectedValueOnce(new Error("Offline"));
  render(<MemoryRouter><Desk /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("button", { name: "Investment Committee" })).toBeVisible();
  expect(await screen.findByRole("link", { name: /Investment Committee/ })).toBeVisible();
  expect(desk.catalog).toHaveBeenCalledTimes(source === "catalog" ? 2 : 1);
  expect(desk.runs).toHaveBeenCalledTimes(source === "runs" ? 2 : 1);
  expect(desk.launch).not.toHaveBeenCalled();
});
