import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, Link, Outlet, RouterProvider } from "react-router";
import i18n from "@/i18n";
import { ApiError } from "@/lib/api";
import { DeskEditor } from "../DeskEditor";
import { REBUTTAL_DRAG_TYPE, ROLE_DRAG_TYPE, STEP_DRAG_TYPE } from "../DeskCanvas";
import { controlStages } from "../graph";
import type { DeskDefinition, DeskRoleLibrary } from "../types";

const desk = vi.hoisted(() => ({ validate: vi.fn(), save: vi.fn(), remove: vi.fn(), definition: vi.fn() }));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), api: { desk } }));

const definition: DeskDefinition = {
  definition_id: "user/example", revision: 1, schema_version: 1,
  nodes: [
    { node_id: "collect", kind: "collect", position: { x: 0, y: 30 }, outputs: [{ name: "snapshot", schema: "snapshot/v1" }] },
    { node_id: "report", kind: "report", position: { x: 460, y: 30 }, inputs: [{ name: "finding", schema: "finding/v1" }] },
  ],
  edges: [{ source: "collect", target: "report" }],
};
const library: DeskRoleLibrary = {
  cards: [{
    role_id: "builtin/bull_bear_debate", revision: 1, group: "辩论",
    name_en: "Bull–Bear Debate", name_zh: "多空辩论", modes: [{ name: "bull", methods: ["Challenge the thesis"] }],
    output_fields: [{ name: "finding", schema: "finding/v1" }],
  }, {
    role_id: "builtin/macro_analysis", revision: 1, group: "宏观",
    name_en: "Macro Analyst", name_zh: "宏观分析", methods: ["Compare GDP and inflation"], modes: [],
  }],
  lenses: ["munger-inversion"], max_debate_rounds: 2,
};

function renderEditor(initial = definition) {
  const router = createMemoryRouter([{
    element: <><Link to="/desk">Sidebar Desk</Link><Link to="/desk/edit?id=user%2Fother">Other editor</Link><Outlet /></>,
    children: [
      { path: "/desk", element: <h1>Catalog route</h1> },
      { path: "/desk/edit", element: <DeskEditor initial={initial} library={library} /> },
    ],
  }], { initialEntries: ["/desk", "/desk/edit?id=user%2Fexample"] });
  return { ...render(<RouterProvider router={router} />), router };
}

beforeEach(async () => {
  await i18n.changeLanguage("en");
  desk.validate.mockReset().mockResolvedValue({ valid: true });
  desk.save.mockReset().mockImplementation(async (document: DeskDefinition) => ({ ...document, revision: 2 }));
});

it.each([
  ["Credit: 収益 & FX", "Credit: 収益 & FX"],
  [undefined, "user/example"],
  ["  ", "user/example"],
])("sets the editor heading from optional definition display_name %s", (displayName, heading) => {
  renderEditor({ ...definition, display_name: displayName });

  const title = screen.getByRole("heading", { name: heading, level: 1 });
  expect(title).toBeVisible();
  const identifier = screen.getByText(definition.definition_id);
  if (displayName?.trim()) {
    expect(title.nextElementSibling).toBe(identifier);
    expect(identifier).toHaveClass("font-mono", "text-xs");
  } else {
    expect(title).toContainElement(identifier);
  }
});

it("adds a role by keyboard with a complete dependency path and saves the new stage", async () => {
  const user = userEvent.setup();
  renderEditor();
  // jsdom lacks native keyboard activation for HTML summary elements.
  const group = screen.getByText("Debate", { selector: "summary" });
  expect(group.parentElement).toHaveAttribute("open");
  group.focus();
  await user.tab();
  expect(screen.getByRole("button", { name: "Add Bull–Bear Debate" })).toHaveFocus();
  await user.keyboard("{Enter}");

  const node = screen.getByRole("button", { name: "Bull–Bear Debate" });
  expect(node).toHaveFocus();
  expect(node).toHaveAttribute("aria-pressed", "true");
  expect(within(screen.getByRole("region", { name: "Stage 1" })).getByRole("button", { name: "Bull–Bear Debate" })).toBe(node);
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  await user.click(save);
  expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({
    playbook: { stages: [["bull_bear_debate"]] },
    edges: [...definition.edges,
      { source: "collect", target: "bull_bear_debate" }, { source: "bull_bear_debate", target: "report" },
    ],
  }));
});

it("saves selected modes, lenses, rounds, and optional data bindings", async () => {
  vi.useFakeTimers();
  try {
    renderEditor({
      ...definition,
      nodes: [...definition.nodes, {
        node_id: "bull_bear_debate", kind: "debate", role_ref: { role_id: "builtin/bull_bear_debate", revision: 1 },
      }],
      edges: [
        { source: "collect", target: "bull_bear_debate" },
        { source: "bull_bear_debate", target: "report" },
      ],
    });
    fireEvent.click(screen.getByRole("button", { name: "Bull–Bear Debate" }));
    const properties = within(screen.getByRole("region", { name: "Step properties" }));
    fireEvent.change(properties.getByLabelText("Mode"), { target: { value: "bull" } });
    fireEvent.change(properties.getByLabelText("Debate rounds"), { target: { value: "1" } });
    fireEvent.click(properties.getByText("Investor lenses"));
    fireEvent.click(properties.getByLabelText("munger-inversion"));
    fireEvent.click(screen.getByText("Connections", { selector: "summary" }));
    fireEvent.change(screen.getByLabelText("From step"), { target: { value: "bull_bear_debate" } });
    fireEvent.change(screen.getByLabelText("To step"), { target: { value: "report" } });
    fireEvent.click(screen.getByText("Data bindings"));
    fireEvent.change(screen.getByLabelText("Output"), { target: { value: "finding" } });
    fireEvent.change(screen.getByLabelText("Input"), { target: { value: "finding" } });
    fireEvent.click(screen.getByRole("button", { name: "Bind ports" }));
    fireEvent.click(screen.getByLabelText("Require Bull–Bear Debate / finding to Report / finding"));
    await act(async () => vi.advanceTimersByTimeAsync(250));
    const save = screen.getByRole("button", { name: "Save workflow" });
    expect(save).toBeEnabled();
    await act(async () => fireEvent.click(save));

    expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({
      nodes: expect.arrayContaining([expect.objectContaining({
        mode: "bull", parameters: { rounds: 1 }, lenses: [{ ref: "munger-inversion" }],
      })]),
      edges: expect.arrayContaining([{ source: "bull_bear_debate", target: "report",
        binding: { input_port: "finding", output_port: "finding", required: false } }]),
    }));
    expect(screen.getByText("Workflow saved.")).toBeInTheDocument();
  } finally {
    vi.useRealTimers();
  }
});

it("persists a required-step override without changing the control graph", async () => {
  vi.useFakeTimers();
  try {
    const edges = [
      { source: "collect", target: "bull_bear_debate" },
      { source: "bull_bear_debate", target: "report" },
    ];
    renderEditor({
      ...definition,
      nodes: [...definition.nodes, {
        node_id: "bull_bear_debate", kind: "debate", role_ref: { role_id: "builtin/bull_bear_debate", revision: 1 },
      }],
      edges,
      playbook: { report_sections: ["Decision", "Risk"] },
    });
    fireEvent.click(screen.getByRole("button", { name: "Bull–Bear Debate" }));
    const properties = within(screen.getByRole("region", { name: "Step properties" }));
    const required = properties.getByRole("checkbox", { name: "Required" });
    expect(required).toBeChecked();
    fireEvent.click(required);
    await act(async () => vi.advanceTimersByTimeAsync(250));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Save workflow" })));
    expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({
      edges,
      playbook: { report_sections: ["Decision", "Risk"], required: { bull_bear_debate: false } },
    }));
    expect(required).not.toBeChecked();
  } finally {
    vi.useRealTimers();
  }
});

it("drops a card on the canvas, rejects a self-cycle immediately, and deletes the step by keyboard", async () => {
  const user = userEvent.setup();
  const { container } = renderEditor();
  const stage = container.querySelector(".desk-stage")!;
  const drop = new MouseEvent("drop", { bubbles: true, clientX: 180, clientY: 95 });
  Object.defineProperty(drop, "dataTransfer", {
    value: { getData: (key: string) => key === ROLE_DRAG_TYPE ? "builtin/bull_bear_debate" : "" },
  });
  fireEvent(stage, drop);
  expect(screen.getByRole("button", { name: "Bull–Bear Debate" })).toBeInTheDocument();
  fireEvent.click(screen.getByText("Connections", { selector: "summary" }));
  fireEvent.change(screen.getByLabelText("From step"), { target: { value: "bull_bear_debate" } });
  fireEvent.change(screen.getByLabelText("To step"), { target: { value: "bull_bear_debate" } });
  fireEvent.click(screen.getByRole("button", { name: "Add connection" }));
  expect(screen.getByRole("alert")).toHaveTextContent("This connection would create a cycle.");

  screen.getByRole("button", { name: "Remove step" }).focus();
  await user.keyboard("{Enter}");
  expect(screen.queryByRole("button", { name: "Bull–Bear Debate" })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Workflow canvas" })).toHaveFocus();
});

it.each(["ar", "fa"])("mirrors the canvas and control direction in %s", async (language) => {
  await i18n.changeLanguage(language);
  const { container } = renderEditor();
  expect(container.querySelector('.desk-stage')?.closest('[dir]')).toHaveAttribute('dir', 'rtl');
  expect(container.querySelector(".desk-stage-connector svg")).toHaveClass("rtl:rotate-180");
  expect(screen.getByRole("button", { name: i18n.t("desk.collect") }).compareDocumentPosition(
    screen.getByRole("button", { name: i18n.t("desk.report") }),
  )).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
});

it("filters roles by either name and by card or mode methods", () => {
  renderEditor();
  const search = screen.getByRole("searchbox", { name: "Search roles" });
  const macro = screen.getByText("Macro", { selector: "summary" }).parentElement;
  expect(macro).not.toHaveAttribute("open");

  for (const query of ["宏观分析", "macro analyst", "GDP inflation"]) {
    fireEvent.change(search, { target: { value: query } });
    expect(screen.getByRole("button", { name: "Add Macro Analyst" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Add Bull–Bear Debate" })).not.toBeInTheDocument();
  }
  fireEvent.change(search, { target: { value: "challenge thesis" } });
  expect(screen.getByRole("button", { name: "Add Bull–Bear Debate" })).toBeVisible();
  fireEvent.change(search, { target: { value: "no such method" } });
  expect(screen.getByText("No matching roles.")).toBeVisible();
  fireEvent.change(search, { target: { value: "" } });
  expect(screen.getByText("Macro", { selector: "summary" }).parentElement).not.toHaveAttribute("open");
});

it("requires a complete control path after editing connections and restores it on discard", async () => {
  const user = userEvent.setup();
  renderEditor();
  expect(screen.getByText("Connections", { selector: "summary" }).parentElement).not.toHaveAttribute("open");
  await user.click(screen.getByText("Connections", { selector: "summary" }));
  const edge = screen.getByRole("button", { name: "Remove Collect data to Report" });
  edge.focus();
  await user.keyboard("{Enter}");
  expect(screen.queryByRole("button", { name: "Remove Collect data to Report" })).not.toBeInTheDocument();
  expect(screen.getByText("Connections", { selector: "summary" })).toHaveFocus();
  expect(screen.getByRole("status")).toHaveTextContent("Connect these steps");
  expect(screen.getByRole("button", { name: "Save workflow" })).toBeDisabled();

  fireEvent.click(screen.getByRole("button", { name: "Discard changes" }));
  expect(screen.getByRole("button", { name: "Remove Collect data to Report" })).toBeInTheDocument();
});

const stagedDefinition: DeskDefinition = {
  ...definition,
  nodes: [
    definition.nodes[1],
    { node_id: "first", kind: "role", position: { x: 700, y: 48 } },
    { node_id: "second", kind: "role" },
    { node_id: "third", kind: "role" },
    definition.nodes[0],
  ],
  edges: [
    { source: "collect", target: "first" }, { source: "collect", target: "second" },
    { source: "first", target: "third" }, { source: "second", target: "third" },
    { source: "third", target: "report" }, ...definition.edges,
  ],
};

function stage(name: number) {
  return within(screen.getByRole("region", { name: `Stage ${name}` }));
}

it("derives parallel stages from control fan-in in definition order, ignoring data edges and coordinates", () => {
  const graph = {
    ...stagedDefinition,
    edges: [...stagedDefinition.edges, {
      source: "first", target: "second", binding: { output_port: "x", input_port: "y" },
    }],
  };
  expect(controlStages(graph)).toEqual([["first", "second"], ["third"]]);
  renderEditor(graph);
  expect(stage(1).getByText("Parallel group")).toBeVisible();
  expect(stage(1).getAllByRole("button").map((button) => button.textContent)).toEqual(["first", "second"]);
  expect(stage(2).getByRole("button", { name: "third" })).toBeVisible();
});

it("auto arranges every stored position and custom stage, restores them on discard, and saves the graph defaults", async () => {
  vi.useFakeTimers();
  try {
    renderEditor({ ...stagedDefinition, playbook: {
      stages: [["third"], ["first", "second"]], report_sections: ["Decision"],
    } });
    expect(stage(1).getByRole("button", { name: "third" })).toBeVisible();
    const arrange = screen.getByRole("button", { name: "Auto arrange" });
    fireEvent.click(arrange);
    expect(stage(1).getByRole("button", { name: "first" })).toBeVisible();
    expect(stage(2).getByRole("button", { name: "third" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Discard changes" }));
    expect(stage(1).getByRole("button", { name: "third" })).toBeVisible();
    expect(desk.save).not.toHaveBeenCalled();

    fireEvent.click(arrange);
    await act(async () => vi.advanceTimersByTimeAsync(250));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Save workflow" })));
    const { nodes, edges, playbook } = desk.save.mock.calls[0][0] as DeskDefinition;
    expect(nodes.every((node) => !("position" in node))).toBe(true);
    expect(edges).toEqual(stagedDefinition.edges);
    expect(playbook).toEqual({ report_sections: ["Decision"] });
    expect(stage(2).getByRole("button", { name: "third" })).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it("edits parallel groups and stage order, and moves paired seats together on drop", async () => {
  renderEditor({ ...stagedDefinition, playbook: { stages: [["first"], ["second"], ["third"]] } });
  const second = screen.getByRole("button", { name: "second" });
  fireEvent.click(second);
  fireEvent.change(screen.getByLabelText("Move step to"), { target: { value: "0" } });
  expect(stage(1).getByText("Parallel group")).toBeVisible();

  fireEvent.change(screen.getByLabelText("Bull seat"), { target: { value: "first" } });
  const bear = screen.getByLabelText("Bear seat");
  expect(within(bear).getAllByRole("option").map((option) => (option as HTMLOptionElement).value)).toEqual(["", "second"]);
  fireEvent.change(bear, { target: { value: "second" } });
  fireEvent.click(screen.getByRole("button", { name: "Add debate pair" }));
  expect(screen.getByRole("button", { name: "second" })).toHaveAccessibleDescription("Blind debate");
  const properties = within(screen.getByRole("region", { name: "Step properties" }));
  expect(properties.getByRole("checkbox", { name: "Required" })).toBeChecked();

  fireEvent.click(screen.getByRole("button", { name: "Move stage later" }));
  expect(stage(2).getByRole("button", { name: "second" })).toBeVisible();
  fireEvent.drop(screen.getByRole("region", { name: "Stage 1" }), { dataTransfer: {
    getData: (type: string) => type === STEP_DRAG_TYPE ? "second" : "",
  } });
  expect(stage(1).getByRole("button", { name: "first" })).toBeVisible();
  expect(stage(1).getByRole("button", { name: "second" })).toBeVisible();
  expect(screen.queryByRole("region", { name: "Stage 2" })).not.toBeInTheDocument();

  // Split the unpaired member back out using the non-drag control.
  fireEvent.click(screen.getByRole("button", { name: "third" }));
  fireEvent.change(screen.getByLabelText("Move step to"), { target: { value: "new" } });
  expect(stage(2).getByRole("button", { name: "third" })).toBeVisible();

  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  expect(await screen.findByText("Workflow saved.")).toBeVisible();
  expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({
    edges: stagedDefinition.edges,
    playbook: { stages: [["first", "second"], ["third"]], blind_pairs: [["first", "second"]] },
  }));
});

it("saves ordered report headings after adding, editing, and removing sections", async () => {
  renderEditor({ ...definition, playbook: { goal: "Retain this goal" }, nodes: [
    definition.nodes[0], { ...definition.nodes[1], inputs: [
      { name: "risk_factors", schema: "finding/v1" }, { name: "decision", schema: "finding/v1" },
    ] },
  ] });
  expect(screen.getByLabelText("Section 1 title")).toHaveValue("Risk factors");
  expect(screen.getByLabelText("Section 2 title")).toHaveValue("Decision");
  fireEvent.click(screen.getByRole("button", { name: "Add section" }));
  const added = screen.getByLabelText("Section 3 title");
  expect(added).toHaveFocus();
  expect(screen.getByRole("status")).toHaveTextContent("Enter a title for each report section.");
  expect(screen.getByRole("button", { name: "Save workflow" })).toBeDisabled();
  fireEvent.change(added, { target: { value: "Evidence and caveats" } });
  fireEvent.click(screen.getByRole("button", { name: "Move section 3 up" }));
  fireEvent.click(screen.getByRole("button", { name: "Remove section 1" }));
  expect(screen.getByLabelText("Section 1 title")).toHaveValue("Evidence and caveats");
  expect(screen.getByLabelText("Section 2 title")).toHaveValue("Decision");

  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  expect(await screen.findByText("Workflow saved.")).toBeVisible();
  expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({
    playbook: { goal: "Retain this goal", report_sections: ["Evidence and caveats", "Decision"] },
  }));
});

it("removes seat references and preserves the control path for other steps when deleting a role", async () => {
  const edges = stagedDefinition.edges.filter(({ source, target }) =>
    !(source === "second" && target === "third") && !(source === "collect" && target === "report"));
  edges.push({ source: "second", target: "report" });
  renderEditor({ ...stagedDefinition, edges, playbook: {
    stages: [["first", "second"], ["third"]], blind_pairs: [["first", "second"]], required: { first: false, second: true },
  } });
  fireEvent.click(screen.getByRole("button", { name: "first" }));
  fireEvent.click(screen.getByRole("button", { name: "Remove step" }));
  expect(screen.queryByRole("button", { name: "Remove debate pair 1" })).not.toBeInTheDocument();
  expect(stage(1).getByRole("button", { name: "second" })).toBeVisible();
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  expect(await screen.findByText("Workflow saved.")).toBeVisible();
  expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({
    edges: [
      { source: "collect", target: "second" }, { source: "third", target: "report" },
      { source: "second", target: "report" }, { source: "collect", target: "third" },
    ],
    playbook: { stages: [["second"], ["third"]], blind_pairs: [], required: { second: true } },
  }));
});

it("keeps an implicit blind debate together when deleting a prerequisite would split it", async () => {
  const nodes: DeskDefinition["nodes"] = [...stagedDefinition.nodes, { node_id: "gate", kind: "role" }];
  const edges = [
    { source: "collect", target: "gate" }, { source: "collect", target: "third" },
    { source: "gate", target: "first" }, { source: "third", target: "second" },
    { source: "first", target: "report" }, { source: "second", target: "report" },
  ];
  renderEditor({ ...definition, nodes, edges, playbook: { blind_pairs: [["first", "second"]] } });
  fireEvent.click(screen.getByRole("button", { name: "gate" }));
  fireEvent.click(screen.getByRole("button", { name: "Remove step" }));
  expect(stage(2).getByRole("button", { name: "first" })).toBeVisible();
  expect(stage(2).getByRole("button", { name: "second" })).toBeVisible();
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  expect(await screen.findByText("Workflow saved.")).toBeVisible();
  expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({
    playbook: { stages: [["third"], ["first", "second"]], blind_pairs: [["first", "second"]] },
  }));
});

it.each(["sidebar", "back", "query"])("protects a dirty draft on %s navigation", async (kind) => {
  const { router } = renderEditor();
  const origin = router.state.location;
  const destination = kind === "query" ? "/desk/edit?id=user%2Fother" : "/desk";
  const navigate = async () => {
    if (kind === "back") await act(async () => { await router.navigate(-1); });
    else fireEvent.click(screen.getByRole("link", { name: kind === "query" ? "Other editor" : "Sidebar Desk" }));
  };

  fireEvent.click(screen.getByRole("button", { name: "Auto arrange" }));
  await navigate();
  const dialog = await screen.findByRole("alertdialog");
  expect(router.state.location).toEqual(origin);
  const stay = within(dialog).getByRole("button", { name: "Continue editing" });
  expect(stay).toHaveFocus();
  fireEvent.click(stay);
  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(screen.getByRole("button", { name: "Discard changes" })).toBeEnabled();

  await navigate();
  fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Discard changes" }));
  await waitFor(() => expect(router.state.location.pathname + router.state.location.search).toBe(destination));
  expect(desk.save).not.toHaveBeenCalled();
});

it.each([false, true])("recovers a stale draft after 409 (keep draft: %s)", async (keepDraft) => {
  const latest = { ...definition, revision: 4, nodes: definition.nodes.map((node) => ({
    ...node, position: { x: 17, y: 32 },
  })) };
  desk.definition.mockReset().mockResolvedValue(latest);
  desk.save.mockRejectedValueOnce(new ApiError("Internal conflict detail", 409));
  renderEditor();
  fireEvent.click(screen.getByRole("button", { name: "Auto arrange" }));
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  const recovery = await screen.findByRole("button", {
    name: keepDraft ? "Keep my draft based on the latest version" : "Load latest version (discard draft)",
  });
  expect(save).toBeDisabled();
  fireEvent.click(recovery);
  expect(desk.definition).toHaveBeenCalledExactlyOnceWith("user/example");
  if (keepDraft) {
    await waitFor(() => expect(desk.save).toHaveBeenCalledTimes(2));
    expect(desk.save.mock.calls.map(([doc]) => doc.revision)).toEqual([1, 4]);
    expect(desk.save.mock.calls[1][0].nodes).toEqual(desk.save.mock.calls[0][0].nodes);
    expect(await screen.findByText("Workflow saved.")).toBeVisible();
  } else {
    await screen.findByText(/Revision 4/);
    expect(save).toBeDisabled();
    expect(desk.save).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: "Auto arrange" })).toBeEnabled();
  }
});

it.each([false, true])("recovers a migrated draft when pre-validation returns 409 (keep draft: %s)", async (keepDraft) => {
  const migrated = { ...definition, migrated_from: "audit.yaml" };
  const latest = { ...migrated, revision: 4 };
  desk.validate.mockRejectedValueOnce(new ApiError("This definition changed. Reopen it before saving.", 409));
  desk.definition.mockReset().mockResolvedValue(latest);
  desk.save.mockImplementation(async (draft: DeskDefinition) => ({ ...draft, revision: draft.revision + 1 }));
  renderEditor(migrated);
  fireEvent.click(screen.getByRole("button", { name: "Auto arrange" }));

  const recovery = await screen.findByRole("button", {
    name: keepDraft ? "Keep my draft based on the latest version" : "Load latest version (discard draft)",
  });
  expect(desk.validate.mock.calls[0][0].revision).toBe(1);
  expect(screen.getByRole("button", { name: "Save workflow" })).toBeDisabled();
  expect(screen.queryByText("Check the workflow configuration and connections.")).not.toBeInTheDocument();
  expect(desk.save).not.toHaveBeenCalled();
  expect(recovery).toBeEnabled();
  fireEvent.click(recovery);
  expect(desk.definition).toHaveBeenCalledExactlyOnceWith("user/example");

  if (keepDraft) {
    expect(await screen.findByText("Workflow saved.")).toBeVisible();
    expect(desk.save).toHaveBeenCalledExactlyOnceWith({ ...desk.validate.mock.calls[0][0], revision: 4 });
  } else {
    expect(await screen.findByText(/Revision 4/)).toBeVisible();
    expect(desk.save).not.toHaveBeenCalled();
  }
});

it("keeps the draft protected if the rebased submission also conflicts", async () => {
  desk.definition.mockReset().mockResolvedValueOnce({ ...definition, revision: 4 })
    .mockResolvedValueOnce({ ...definition, revision: 7 });
  desk.save.mockRejectedValueOnce(new ApiError("First conflict", 409))
    .mockRejectedValueOnce(new ApiError("Another writer saved first", 409));
  renderEditor();
  fireEvent.click(screen.getByRole("button", { name: "Auto arrange" }));
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  const keep = { name: "Keep my draft based on the latest version" };
  fireEvent.click(await screen.findByRole("button", keep));
  await waitFor(() => expect(desk.save).toHaveBeenCalledTimes(2));
  expect(save).toBeDisabled();
  await waitFor(() => expect(screen.getByRole("button", keep)).toBeEnabled());

  fireEvent.click(screen.getByRole("button", keep));
  expect(await screen.findByText("Workflow saved.")).toBeVisible();
  expect(desk.save.mock.calls.map(([doc]) => doc.revision)).toEqual([1, 4, 7]);
  expect(desk.save.mock.calls[2][0].nodes).toEqual(desk.save.mock.calls[0][0].nodes);
});

it("returns keyboard focus after removing a connection and after keeping a workflow", async () => {
  const user = userEvent.setup();
  renderEditor();
  fireEvent.click(screen.getByText("Connections", { selector: "summary" }));
  const remove = screen.getByRole("button", { name: "Remove Collect data to Report" });
  remove.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByText("Connections", { selector: "summary" })).toHaveFocus();

  fireEvent.click(screen.getByRole("button", { name: "Discard changes" }));
  const removeWorkflow = screen.getByRole("button", { name: "Delete workflow" });
  fireEvent.click(removeWorkflow);
  const keep = screen.getByRole("button", { name: "Keep workflow" });
  expect(keep).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(removeWorkflow).toHaveFocus();
});

it("translates a built-in role and its fixed mode while preserving the mode value", async () => {
  await i18n.changeLanguage("ar");
  renderEditor();
  const name = "مناظرة الصعود والهبوط";
  fireEvent.click(screen.getByRole("button", { name: i18n.t("desk.addRole", { role: name }) }));
  const mode = screen.getByRole("option", { name: "صعودي" });
  expect(mode).toHaveValue("bull");
});

it("ignores a delete completion after leaving the editor", async () => {
  const pending = Promise.withResolvers<void>();
  desk.remove.mockReturnValueOnce(pending.promise);
  const { router } = renderEditor();
  fireEvent.click(screen.getByRole("button", { name: "Delete workflow" }));
  const confirmation = screen.getByRole("region", { name: "Delete workflow" });
  fireEvent.click(within(confirmation).getByRole("button", { name: "Delete workflow" }));
  fireEvent.click(screen.getByRole("link", { name: "Other editor" }));
  await act(async () => pending.resolve());
  expect(router.state.location.search).toBe("?id=user%2Fother");
});

it("adds cross-rebuttal to a new independent debate by dropping it on the card", async () => {
  renderEditor();
  fireEvent.click(screen.getByRole("button", { name: "Add Bull–Bear Debate" }));
  const toggle = screen.getByRole("checkbox", { name: "Cross-rebuttal for Bull–Bear Debate" });
  expect(toggle).not.toBeChecked();
  fireEvent.drop(screen.getByRole("button", { name: "Bull–Bear Debate" }), {
    dataTransfer: { getData: (key: string) => key === REBUTTAL_DRAG_TYPE ? "2" : "" },
  });
  expect(toggle).toBeChecked();
  expect(screen.getByLabelText("Debate rounds")).toHaveValue("2");
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  expect(desk.save.mock.calls[0][0].nodes.find((node: { kind: string }) => node.kind === "debate").parameters.rounds).toBe(2);
});

it("lets either seat opt a saved pair out of cross-rebuttal", async () => {
  renderEditor({ ...stagedDefinition, playbook: {
    stages: [["first", "second"], ["third"]], blind_pairs: [["first", "second"]],
  } });
  const first = screen.getByLabelText("Cross-rebuttal for first");
  expect(first).toBeChecked();
  fireEvent.click(screen.getByLabelText("Cross-rebuttal for second"));
  expect(first).not.toBeChecked();
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  expect(desk.save.mock.calls[0][0].playbook.pair_rounds).toEqual({ first: 1 });
});

it("preserves the decision marker and edits the goal when dragging a generated seat", async () => {
  renderEditor({
    ...definition,
    variables: [{ name: "goal", value_type: "string", default: "First task" }],
    nodes: [...definition.nodes, ...["one", "two"].map((node_id) => ({
      node_id, kind: "role" as const, role_ref: { role_id: "builtin/macro_analysis", revision: 1 },
    }))],
    edges: ["one", "two"].flatMap((id) => [{ source: "collect", target: id }, { source: id, target: "report" }]),
    playbook: { report_sections: [{ title: "Vote", role: "decision" }], required: { one: true, two: true } },
  });
  fireEvent.change(screen.getByLabelText("Research question"), { target: { value: "Revised task" } });
  fireEvent.change(screen.getByDisplayValue("Vote"), { target: { value: "Committee vote" } });
  const connector = screen.getByRole("region", { name: "Stage 1" }).nextElementSibling!;
  fireEvent.drop(connector, { dataTransfer: { getData: (type: string) => type === STEP_DRAG_TYPE ? "two" : "" } });
  expect(screen.getByRole("region", { name: "Stage 2" })).toBeVisible();
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  expect(await screen.findByText("Workflow saved.")).toBeVisible();
  expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({
    variables: [{ name: "goal", value_type: "string", default: "Revised task" }],
    playbook: { report_sections: [{ title: "Committee vote", role: "decision" }], required: { one: true, two: true },
      stages: [["one"], ["two"]] },
  }));
});


it("saves execution overrides and upstream files while preserving a migrated tool allowlist", async () => {
  vi.useFakeTimers();
  try {
    renderEditor({ ...definition,
      nodes: [...definition.nodes,
        { node_id: "macro", kind: "role", role_ref: { role_id: "builtin/macro_analysis", revision: 1 } },
        { node_id: "review", kind: "role", role_ref: { role_id: "builtin/macro_analysis", revision: 1 }, tool_allowlist: ["read_file"], evidence_handoffs: [{ source: "macro", kinds: ["calculation"] }] },
      ],
      edges: [{ source: "collect", target: "macro" }, { source: "macro", target: "review" }, { source: "review", target: "report" }],
    });
    fireEvent.click(screen.getByRole("button", { name: "Macro Analyst (review)" }));
    const properties = within(screen.getByRole("region", { name: "Step properties" }));
    fireEvent.click(properties.getByText("Execution settings"));
    fireEvent.change(properties.getByLabelText("Model"), { target: { value: "test-model" } });
    fireEvent.change(properties.getByLabelText("Maximum iterations"), { target: { value: "15" } });
    fireEvent.change(properties.getByLabelText("Timeout (seconds)"), { target: { value: "90" } });
    fireEvent.change(properties.getByLabelText("Retry limit"), { target: { value: "0" } });
    fireEvent.click(properties.getByText("Files from earlier steps"));
    fireEvent.click(properties.getByRole("button", { name: "Add file" }));
    expect(properties.getByLabelText("Source step")).toHaveValue("macro");
    fireEvent.change(properties.getByLabelText("Source path"), { target: { value: "metrics.json" } });
    fireEvent.change(properties.getByLabelText("Destination path"), { target: { value: "inputs/metrics.json" } });
    fireEvent.click(properties.getByLabelText("Require computation receipt"));
    await act(async () => vi.advanceTimersByTimeAsync(250));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Save workflow" })));
    expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({ nodes: expect.arrayContaining([
      expect.objectContaining({ node_id: "review", tool_allowlist: ["read_file"], evidence_handoffs: [{ source: "macro", kinds: ["calculation"] }],
        execution: { model_name: "test-model", max_iterations: 15, timeout_seconds: 90, max_retries: 0 },
        handoffs: [{ source: "macro", path: "metrics.json", copy_to: "inputs/metrics.json", execution: true }],
      }),
    ]) }));
  } finally { vi.useRealTimers(); }
});

it("keeps incomplete handoff paths and invalid execution limits from being saved", async () => {
  vi.useFakeTimers();
  try {
    renderEditor({ ...definition,
      nodes: [...definition.nodes,
        { node_id: "macro", kind: "role", role_ref: { role_id: "builtin/macro_analysis", revision: 1 }, execution: { max_iterations: 0 } },
      ],
      edges: [{ source: "collect", target: "macro" }, { source: "macro", target: "report" }],
    });
    fireEvent.click(screen.getByRole("button", { name: "Macro Analyst" }));
    fireEvent.click(screen.getByText("Execution settings"));
    fireEvent.change(screen.getByLabelText("Maximum iterations"), { target: { value: "-2" } });
    await act(async () => vi.advanceTimersByTimeAsync(250));
    expect(screen.getByRole("button", { name: "Save workflow" })).toBeDisabled();
    expect(screen.getByText(/Check execution settings and file paths/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Add file" })).toBeDisabled();
  } finally { vi.useRealTimers(); }
});

it("edits report execution and receipt-backed handoffs from its upstream step", async () => {
  vi.useFakeTimers();
  try {
    renderEditor({ ...definition,
      nodes: [...definition.nodes,
        { node_id: "macro", kind: "role", role_ref: { role_id: "builtin/macro_analysis", revision: 1 } },
      ],
      edges: [{ source: "collect", target: "macro" }, { source: "macro", target: "report" }],
    });
    fireEvent.click(screen.getByRole("button", { name: "Report" }));
    const properties = within(screen.getByRole("region", { name: "Step properties" }));
    fireEvent.click(properties.getByText("Execution settings"));
    fireEvent.change(properties.getByLabelText("Model"), { target: { value: "report-model" } });
    fireEvent.click(properties.getByText("Files from earlier steps"));
    fireEvent.click(properties.getByRole("button", { name: "Add file" }));
    fireEvent.change(properties.getByLabelText("Source path"), { target: { value: "metrics.json" } });
    fireEvent.change(properties.getByLabelText("Destination path"), { target: { value: "../metrics.json" } });
    await act(async () => vi.advanceTimersByTimeAsync(250));
    expect(screen.getByRole("button", { name: "Save workflow" })).toBeDisabled();
    fireEvent.change(properties.getByLabelText("Destination path"), { target: { value: "metrics.json" } });
    await act(async () => vi.advanceTimersByTimeAsync(250));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Save workflow" })));
    expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({ nodes: expect.arrayContaining([
      expect.objectContaining({ node_id: "report", execution: { model_name: "report-model" },
        handoffs: [{ source: "macro", path: "metrics.json", copy_to: "metrics.json", execution: false }],
      }),
    ]) }));
  } finally { vi.useRealTimers(); }
});

it("saves a selected author and a protected adaptive role without changing connections", async () => {
  const user = userEvent.setup();
  const edges = [{ source: "collect", target: "macro" }, { source: "macro", target: "report" }];
  renderEditor({
    ...definition, edges,
    nodes: [...definition.nodes, {
      node_id: "macro", kind: "role", role_ref: { role_id: "builtin/macro_analysis", revision: 1 },
    }],
  });
  await user.selectOptions(screen.getByLabelText("Final report author"), "macro");
  await user.click(screen.getByLabelText(/Allow agents to invite/));
  await user.click(screen.getByRole("button", { name: "Macro Analyst" }));
  await user.click(screen.getByLabelText(/Lock this role/));
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  await user.click(save);
  expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({
    edges, playbook: { adaptive: true, locked: ["macro"], deliver_by: "macro" },
  }));
});

it("keeps research separate from a terminal writer and clears that choice on author change", async () => {
  const user = userEvent.setup();
  renderEditor({
    ...definition,
    edges: [{ source: "collect", target: "a" }, { source: "a", target: "b" }, { source: "b", target: "report" }],
    nodes: [...definition.nodes, ...["a", "b"].map((node_id) => ({
      node_id, kind: "role" as const, role_ref: { role_id: "builtin/macro_analysis", revision: 1 },
    }))],
  });
  const author = screen.getByLabelText("Final report author");
  await user.selectOptions(author, "b");
  await user.click(screen.getByLabelText(/Author only writes/));
  await user.selectOptions(author, "a");
  expect(screen.getByLabelText(/Author only writes/)).toBeDisabled();
  expect(screen.getByLabelText(/Author only writes/)).not.toBeChecked();
  await user.selectOptions(author, "b");
  await user.click(screen.getByLabelText(/Author only writes/));
  await user.click(screen.getByLabelText(/Use only the facts/));
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  await user.click(save);
  expect(desk.save).toHaveBeenCalledWith(expect.objectContaining({
    playbook: { deliver_by: "b", synthesis_only: true, supplied_only: true },
  }));
});
