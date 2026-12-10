import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { DeskEditor } from "../DeskEditor";
import { ROLE_DRAG_TYPE } from "../DeskCanvas";
import type { DeskDefinition, DeskRoleLibrary } from "../types";

const desk = vi.hoisted(() => ({ validate: vi.fn(), save: vi.fn(), remove: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: { desk } }));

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
    name_en: "Bull–bear debate", name_zh: "多空辩论", modes: [{ name: "bull" }],
    output_fields: [{ name: "finding", schema: "finding/v1" }],
  }],
  lenses: ["munger-inversion"], max_debate_rounds: 2,
};

function renderEditor(initial = definition) {
  return render(<DeskEditor initial={initial} library={library} />, { wrapper: MemoryRouter });
}

beforeEach(async () => {
  await i18n.changeLanguage("en");
  desk.validate.mockReset().mockResolvedValue({ valid: true });
  desk.save.mockReset().mockImplementation(async (document: DeskDefinition) => ({ ...document, revision: 2 }));
});

it("adds a role by keyboard and requires a complete dependency path before saving", async () => {
  const user = userEvent.setup();
  renderEditor();
  // jsdom lacks native keyboard activation for HTML summary elements.
  await user.click(screen.getByText("Debate", { selector: "summary" }));
  await user.tab();
  expect(screen.getByRole("button", { name: "Add Bull–bear debate" })).toHaveFocus();
  await user.keyboard("{Enter}");

  expect(screen.getByRole("status")).toHaveTextContent("Connect these steps");
  expect(screen.getByRole("button", { name: "Save workflow" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("From step"), { target: { value: "collect" } });
  fireEvent.change(screen.getByLabelText("To step"), { target: { value: "bull_bear_debate" } });
  screen.getByRole("button", { name: "Add connection" }).focus();
  await user.keyboard("{Enter}");
  expect(screen.getByText("Collect data to Bull–bear debate")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save workflow" })).toBeDisabled();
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
    fireEvent.click(screen.getByRole("button", { name: "Bull–bear debate" }));
    const properties = within(screen.getByRole("region", { name: "Step properties" }));
    fireEvent.change(properties.getByLabelText("Mode"), { target: { value: "bull" } });
    fireEvent.change(properties.getByLabelText("Debate rounds"), { target: { value: "1" } });
    fireEvent.click(properties.getByText("Investor lenses"));
    fireEvent.click(properties.getByLabelText("munger-inversion"));
    fireEvent.change(screen.getByLabelText("From step"), { target: { value: "bull_bear_debate" } });
    fireEvent.change(screen.getByLabelText("To step"), { target: { value: "report" } });
    fireEvent.click(screen.getByText("Data bindings"));
    fireEvent.change(screen.getByLabelText("Output"), { target: { value: "finding" } });
    fireEvent.change(screen.getByLabelText("Input"), { target: { value: "finding" } });
    fireEvent.click(screen.getByRole("button", { name: "Bind ports" }));
    fireEvent.click(screen.getByLabelText("Require Bull–bear debate / finding to Report / finding"));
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

it("drops a card on the canvas, rejects a self-cycle immediately, and deletes the step by keyboard", async () => {
  const user = userEvent.setup();
  const { container } = renderEditor();
  const stage = container.querySelector(".desk-stage")!;
  const drop = new MouseEvent("drop", { bubbles: true, clientX: 180, clientY: 95 });
  Object.defineProperty(drop, "dataTransfer", {
    value: { getData: (key: string) => key === ROLE_DRAG_TYPE ? "builtin/bull_bear_debate" : "" },
  });
  fireEvent(stage, drop);
  expect(screen.getByRole("button", { name: "Bull–bear debate" })).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("From step"), { target: { value: "bull_bear_debate" } });
  fireEvent.change(screen.getByLabelText("To step"), { target: { value: "bull_bear_debate" } });
  fireEvent.click(screen.getByRole("button", { name: "Add connection" }));
  expect(screen.getByRole("alert")).toHaveTextContent("This connection would create a cycle.");

  screen.getByRole("button", { name: "Remove step" }).focus();
  await user.keyboard("{Enter}");
  expect(screen.queryByRole("button", { name: "Bull–bear debate" })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Workflow canvas" })).toHaveFocus();
});

it.each(["ar", "fa"])("mirrors the canvas and control direction in %s", async (language) => {
  await i18n.changeLanguage(language);
  const { container } = renderEditor();
  expect(container.querySelector('.desk-stage')?.closest('[dir]')).toHaveAttribute('dir', 'rtl');
  expect(container.querySelector(".desk-flow g")).toHaveAttribute("transform", expect.stringContaining("scale(-1 1)"));
});
