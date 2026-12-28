import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import type { ProjectIdea } from "@/lib/api";
import i18n from "@/i18n";
import { ExtensionEditor, ExtensionResult } from "../ResearchExtensions";
import { Experiment } from "../Experiment";
import type { DocumentRow } from "../researchInputs";

const idea = {idea_id:"idea_a",kind:"strategy"} as ProjectIdea;
const basket = {revision:"note_basket_r1",schema:"basket-replay/v1",idea_id:idea.idea_id,
  document:{input:{rules:[{revision:"note_a_r1",rank_by:"close"},{revision:"note_b_r1",rank_by:"volume"}]},
    result:{through:"2026-03-31"}}} as DocumentRow;

beforeAll(async () => {await i18n.changeLanguage("en");});
it("opens a cooldown from one sleeve without adding sample decisions", () => {
  const begin = vi.fn(), change = vi.fn();
  const {unmount} = render(<MemoryRouter><ExtensionResult current={basket} history={[basket]} idea={idea}
    begin={begin} select={vi.fn()}/></MemoryRouter>);
  fireEvent.click(screen.getByRole("button",{name:/volume.*note_b_r1/}));
  const [mode, form] = begin.mock.calls[0];
  expect(mode).toBe("pause");
  expect(form).toEqual({basket:basket.revision,rule:"note_b_r1",losses:2,drawdown:.05,cooldown:2,decay:false});
  unmount();
  render(<ExtensionEditor history={[basket]} idea={idea} mode="pause" form={form} change={change} fail={vi.fn()}/>);
  fireEvent.change(screen.getByDisplayValue(/note_b_r1/),{target:{value:"note_a_r1"}});
  expect(change).toHaveBeenCalledWith({...form,rule:"note_a_r1"});
});
it("shows the exact rule and basket that produced a pause", () => {
  const select = vi.fn();
  const current = {...basket,schema:"cooldown/v1",document:{input:{},result:{
    basis:{revision:basket.revision,rule:"note_a_r1",through:"2026-03-31"}}}};
  render(<Experiment current={current} idea={idea.idea_id} begin={vi.fn()} select={select}/>);
  fireEvent.click(screen.getByRole("button",{name:"note_a_r1"}));
  expect(select).toHaveBeenCalledWith("note_a_r1");
  expect(screen.getByRole("button",{name:basket.revision})).toBeInTheDocument();
});

it("passes a combined percentage and an actual signal date without invented fills", () => {
  const begin = vi.fn(), change = vi.fn();
  const doc = {...basket, document:{input:{},result:{rows:[{day:"2025-01-31", target:[{"AAPL.US":.06},{"AAPL.US":.08}]}]}}};
  const {unmount} = render(<MemoryRouter><ExtensionResult current={doc} history={[doc]} idea={idea}
    begin={begin} select={vi.fn()}/></MemoryRouter>);
  fireEvent.click(screen.getByText(i18n.t("casebook.attributionReview")));
  const [mode, form] = begin.mock.calls[0];
  expect(form).toEqual({basket:basket.revision,target:null,source:""});
  unmount();
  render(<ExtensionEditor mode={mode} history={[doc]} idea={idea} form={{...form,symbol:"AAPL.US"}} change={change} fail={vi.fn()}/>);
  expect(screen.getByText("2025-01-31")).toBeInTheDocument();
  fireEvent.change(screen.getByRole("spinbutton"),{target:{value:"5"}});
  expect(change).toHaveBeenCalledWith({...form,symbol:"AAPL.US",target:.05});
});

it("separates the basket dividend receivable from its later cash payment", async () => {
  const api = await import("@/lib/api");
  const spy = vi.spyOn(api, "request").mockResolvedValueOnce({ audit: {
    revision: basket.revision, status: "verified", account: "paper", sessions: 60,
    corporate_cash: { rows_count: 2, paid_usd: 7.47, remaining_receivable_usd: 0,
      sources: [{ revision: "note_a_r1", paid_usd: 7.47, remaining_receivable_usd: 0 }],
      rows: [{day:"2025-05-15", paid_usd:0, receivable_usd:7.47},
        {day:"2025-06-12", paid_usd:7.47, receivable_usd:0}] }
  }});
  try {
    render(<MemoryRouter><ExtensionResult current={basket} history={[basket]} idea={idea}
      begin={vi.fn()} select={vi.fn()}/></MemoryRouter>);
    fireEvent.click(screen.getByRole("button",{name:i18n.t("paper.audit")}));
    expect(await screen.findByText("2025-05-15")).toBeInTheDocument();
    expect(screen.getByText("2025-06-12")).toBeInTheDocument();
    expect(screen.getByText(i18n.t("casebook.basketDividends"))).toBeInTheDocument();
    expect(screen.getAllByText("7.47")).toHaveLength(4);
  } finally {
    spy.mockRestore();
  }
});
