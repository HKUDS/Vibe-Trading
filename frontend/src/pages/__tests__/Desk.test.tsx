import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import i18n from "@/i18n";
import { Desk } from "../Desk";
import { DeskRun } from "../DeskRun";

const { desk, getSwarmRun, swarmSseUrl } = vi.hoisted(() => ({
  desk: { catalog: vi.fn(), runs: vi.fn(), plan: vi.fn(), copy: vi.fn(), launch: vi.fn(), debates: vi.fn() },
  getSwarmRun: vi.fn(),
  swarmSseUrl: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ api: { desk, getSwarmRun, swarmSseUrl } }));

beforeEach(async () => {
  await i18n.changeLanguage("en");
  desk.catalog.mockReset().mockResolvedValue({ templates: ["builtin/investment_committee"], definitions: [] });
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
  getSwarmRun.mockReset();
  swarmSseUrl.mockReset().mockResolvedValue("/swarm/runs/new-run/events");
});

afterEach(() => vi.unstubAllGlobals());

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
    definition_id: "builtin/investment_committee", revision: 1, user_vars: { target: "DEMO" },
  });
  expect(await screen.findByText("/desk/runs/new-run")).toBeVisible();
});

it("submits the historical cutoff and keeps the plan visible when launch is rejected", async () => {
  const cutoff = "2026-01-02T08:30";
  desk.launch.mockRejectedValue(new Error("Historical Desk runs require frozen collectors."));
  render(<MemoryRouter initialEntries={["/desk?definition=builtin%2Finvestment_committee"]}><Desk /></MemoryRouter>);
  const run = await screen.findByRole("button", { name: "Run Desk" });
  fireEvent.change(screen.getByLabelText("Instrument"), { target: { value: "DEMO" } });
  fireEvent.change(screen.getByLabelText("Evidence cutoff"), { target: { value: cutoff } });
  fireEvent.click(run);
  expect(desk.launch).toHaveBeenCalledExactlyOnceWith({
    definition_id: "builtin/investment_committee", revision: 1, user_vars: { target: "DEMO" },
    as_of: new Date(cutoff).toISOString(),
  });
  expect(await screen.findByRole("alert")).toHaveTextContent("Historical Desk runs require frozen collectors.");
  expect(screen.getByRole("button", { name: "Run Desk" })).toBeEnabled();
  expect(screen.getByLabelText("Instrument")).toHaveValue("DEMO");
});

it("localizes the model configuration error next to the run button and links to Settings", async () => {
  await i18n.changeLanguage("zh-CN");
  desk.launch.mockRejectedValue(Object.assign(new Error("Use the model settings"), { code: "desk_model_key_missing" }));
  render(<MemoryRouter initialEntries={["/desk?definition=builtin%2Finvestment_committee"]}><Desk /></MemoryRouter>);
  const run = await screen.findByRole("button", { name: i18n.t("desk.run") });
  fireEvent.change(screen.getByLabelText(i18n.t("desk.target")), { target: { value: "DEMO" } });
  fireEvent.click(run);
  expect(await screen.findByRole("alert")).toHaveTextContent("请在设置中为模型提供商添加 API 密钥。");
  expect(screen.getByRole("link", { name: "打开模型设置" })).toHaveAttribute("href", "/settings");
});

it("shows migration results and manual confirmations from the Desk catalog", async () => {
  desk.catalog.mockResolvedValue({
    templates: [], definitions: ["user/local"],
    migration_report: "# Desk migration report\n\n## local.yaml\n\n- Manual confirmation: Review this role.\n",
  });
  render(<Desk />, { wrapper: MemoryRouter });
  fireEvent.click(await screen.findByText("Swarm migration report"));
  expect(screen.getByRole("heading", { name: "local.yaml" })).toBeVisible();
  expect(screen.getByText("Manual confirmation: Review this role.")).toBeVisible();
});

it("uses the language of the run page for primary step labels and retains the identifiers", async () => {
  await i18n.changeLanguage("zh-CN");
  getSwarmRun.mockResolvedValue({
    id: "prior", kind: "desk", preset_name: "builtin/investment_committee", status: "completed",
    tasks: [
      { id: "collect", agent_id: "collect", status: "completed" },
      { id: "bull_bear_debate", agent_id: "bull_bear_debate", status: "completed" },
    ],
    desk_steps: {
      collect: { kind: "collect" },
      bull_bear_debate: { kind: "debate", name_en: "Bull/Bear Debate", name_zh: "多空辩论" },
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
  await act(() => i18n.changeLanguage("en"));
  expect(await screen.findAllByText("Bull/Bear Debate")).toHaveLength(2);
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
  getSwarmRun.mockResolvedValueOnce({ ...snapshot, status: "pending" });
  render(<MemoryRouter initialEntries={["/desk/runs/new-run"]}>
    <Routes><Route path="/desk/runs/:runId" element={<DeskRun />} /></Routes>
  </MemoryRouter>);
  await waitFor(() => expect(streams[0]?.url).toBe("/swarm/runs/new-run/events"));
  expect(screen.getByText("Pending", { selector: "[role=status]" })).toBeVisible();
  expect(swarmSseUrl).toHaveBeenCalledWith("new-run", 0);

  getSwarmRun.mockResolvedValue({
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
    expect(swarmSseUrl).toHaveBeenLastCalledWith("new-run", 4);
    expect(streams).toHaveLength(2);
  } finally {
    vi.useRealTimers();
  }

  getSwarmRun.mockResolvedValue({ ...snapshot, status: "completed", final_report: "# Research result" });
  act(() => { streams[1].dispatchEvent(new MessageEvent("done")); });
  expect(await screen.findByRole("heading", { name: "Research result" })).toBeVisible();
  expect(screen.getByText("Completed", { selector: "[role=status]" })).toBeVisible();
  expect(desk.debates).toHaveBeenCalledWith("new-run");
  expect(streams[1].close).toHaveBeenCalled();
});
