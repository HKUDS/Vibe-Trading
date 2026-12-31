import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import type { ProjectIdea } from "@/lib/api";
import { InquiryEditor, InquiryResult } from "../Inquiry";
import type { DocumentRow, Data } from "../researchInputs";

const idea = {idea_id:"idea_1",project_id:"prj_1",kind:"hypothesis",title:"Margins hold",instruments:["DEMO"]} as ProjectIdea;
const source = {revision:"note_fact_r1",schema:"financial-facts/v1",idea_id:"idea_1",created_at:"2025-02-28",
  document:{subject:"DEMO",facts:[{metric:"gross_margin",scope:"annual",period_end:"2024-12-31",verification_status:"verified"}]}} as DocumentRow;

beforeAll(async () => { await i18n.changeLanguage("en"); });
it("opens an observed anomaly before a valuation case exists", () => {
  const begin = vi.fn();
  render(<MemoryRouter><InquiryResult current={source} history={[source]} idea={idea} begin={begin} select={vi.fn()} /></MemoryRouter>);
  fireEvent.click(screen.getByText(/2024-12-31/));
  expect(begin).toHaveBeenCalledWith("inquiry",expect.objectContaining({case_ref:"",baseline:expect.objectContaining({instrument:"DEMO",facts:[source.revision]}),anomaly:expect.objectContaining({revision:source.revision,metric:"gross_margin"})}));
});
it("edits an unpriced claim and pins the existing fact version", () => {
  const change = vi.fn();
  const form: Data = {action:"plan",case_ref:"",baseline:{instrument:"DEMO",as_of:"2025-02-28T12:00:00Z",claim:"Margins hold",alternative:"Mix improves",facts:[],window:[]},expectations:[],dependencies:[]};
  render(<MemoryRouter><InquiryEditor form={form} history={[source]} idea={idea} change={change} /></MemoryRouter>);
  fireEvent.change(screen.getByDisplayValue("Margins hold"),{target:{value:"Pricing holds"}});
  expect(change).toHaveBeenLastCalledWith(expect.objectContaining({baseline:expect.objectContaining({claim:"Pricing holds"})}));
  fireEvent.click(screen.getByRole("checkbox", {name: /Reconstruct/}));
  expect(change).toHaveBeenLastCalledWith(expect.objectContaining({baseline:expect.objectContaining({reconstruction:true})}));
  fireEvent.click(screen.getByRole("checkbox", {name: /note_fact_r1/}));
  expect(change).toHaveBeenLastCalledWith(expect.objectContaining({baseline:expect.objectContaining({facts:[source.revision]})}));
});
