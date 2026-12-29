import { render, screen, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import type { ProjectIdea } from "@/lib/api";
import { PanelResult, PanelEditor } from "../PanelTools";
import type { DocumentRow } from "../researchInputs";
import { Inputs } from "../../portfolio/Inputs";

const idea = { idea_id: "idea_a", kind: "strategy", instruments: ["AAPL.US"] } as ProjectIdea;
function result(schema: string, data: object) {
  const current = { revision: "r", idea_id: "idea_a", schema, document: { result: data } } as DocumentRow;
  render(<MemoryRouter><PanelResult current={current} idea={idea} history={[]} begin={vi.fn()} select={vi.fn()} /></MemoryRouter>);
}

it("keeps a feed's provider map separate from revision pins", () => {
  result("panel-feed/v1", { sources: { price: "yahoo" }, panel: "note_b_r1" });
  expect(screen.queryByText("yahoo")).toBeNull();
});

it("returns to the original question cell and the issuer-specific source", () => {
  result("evidence-workflow/v1", {
    rule: { grid: "grid_r1" },
    rows: [{ symbol: "MSFT.US", slot: 1, idea: "idea_b", revision: "b_r1", prior: "b_r1",
      checks: [{ question: "Revenue", key: "cell_a", quote: ["Reported"], status: "verified" }] }],
  });
  expect(screen.getByRole("link", { name: /MSFT.US/ })).toHaveAttribute("href", "/?idea=idea_b&revision=b_r1");
  expect(screen.getByRole("link", { name: /Revenue/ })).toHaveAttribute("href", "/?idea=idea_a&revision=grid_r1&cell=cell_a");
});

it("distinguishes consecutive trading sessions from fiscal quarters", async () => {
  await i18n.changeLanguage("en");
  render(<Inputs name="sequence" value={{ rule: { consecutive: 2, below: 400 } }} change={vi.fn()} />);
  expect(screen.getByLabelText("Consecutive sessions")).toHaveValue(2);
  expect(screen.getByLabelText("Close below")).toHaveValue(400);
  expect(i18n.t("casebook.consecutive")).toBe("Consecutive quarters");
});

it("only offers panels with SPY for a historical replay missing the US calendar", async () => {
  await i18n.changeLanguage("en");
  const change = vi.fn();
  const history = [
    { revision: "trial", schema: "panel-trial/v1", document: {result: {panel:"original"}} },
    { revision: "original", schema: "history-panel/v1", document: {result: {symbols:["AAPL.US"]}} },
    { revision: "calendar", schema: "history-panel/v1", document: {result: {symbols:["SPY.US"],start:"2025-01-02",end:"2025-03-31"}} },
  ] as DocumentRow[];
  const form = {mode:"replay",trial:"trial"};
  render(<PanelEditor history={history} idea={idea} form={form} change={change} fail={vi.fn()} mode="panelPaper" />);
  const select = screen.getByLabelText(/Select a panel with raw SPY.US/);
  expect(select.querySelectorAll("option")).toHaveLength(2);
  fireEvent.change(select,{target:{value:"calendar"}});
  expect(change).toHaveBeenCalledWith({...form,probe_panel:"calendar"});
});

it("keeps replay dates distinct from model training dates", async () => {
  await i18n.changeLanguage("en");
  render(<Inputs name="panelPaper" value={{ through: "2025-03-31", mode: "replay", trial: "original" }} change={vi.fn()} />);
  expect(screen.getByLabelText("Replay through")).toHaveValue("2025-03-31");
  expect(screen.getByText("Historical replay")).toBeInTheDocument();
});
