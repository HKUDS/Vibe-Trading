import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { ResearchLab } from "../ResearchLab";

const mock = vi.hoisted(() => ({getResearchLabCatalog:vi.fn(),startResearchLabJob:vi.fn(),getResearchLabJob:vi.fn(),downloadResearchLabAccounts:vi.fn(),downloadResearchLabReport:vi.fn(),downloadResearchLabOosEquity:vi.fn(),downloadResearchLabFoldSummary:vi.fn()}));
vi.mock("@/lib/api",()=>({api:mock}));
const catalog={runs:[{id:"baseline",codes:["AAPL.US"],start_date:"2026-01-01",end_date:"2026-06-01",has_prices:true,has_trace:false,parameters:{fast:10,slow:40}},
  {id:"research-run",codes:[],has_prices:false,has_trace:true,parameters:{}}],
  cases:[{id:"research.window_boundary.v1",prompt:"Keep this task prompt unchanged.",scenario:"backtest_validation",checks:[]}]};

beforeEach(()=>{
  Object.values(mock).forEach(fn=>fn.mockReset());history.replaceState(null,"","/");
  mock.getResearchLabCatalog.mockResolvedValue(catalog);
  mock.startResearchLabJob.mockResolvedValue({id:"job1",action:"factor_audit",status:"completed",result:{kind:"factor_audit",count:1,finding_count:0,rows:[{id:"gtja191_149",minimum_bars:253,policy:"conditional_sample",valid:true}]}});
});

afterEach(()=>{vi.restoreAllMocks();vi.unstubAllGlobals();});

it("submits real cost scenarios from a saved baseline",async()=>{
  render(<ResearchLab/>,{wrapper:MemoryRouter});
  await screen.findByRole("option",{name:/AAPL.US/});
  fireEvent.change(screen.getByLabelText("Trading fee multipliers"),{target:{value:"1, 3"}});
  fireEvent.change(screen.getByLabelText("Extra slippage (bp)"),{target:{value:"0, 10"}});
  fireEvent.click(screen.getByRole("button",{name:"Run study"}));
  await waitFor(()=>expect(mock.startResearchLabJob).toHaveBeenCalledWith("cost_sensitivity",{run_dir:"baseline",scenarios:[
    {name:"1× / 0 bp",fee_multiplier:1,extra_slippage_bps:0},{name:"1× / 10 bp",fee_multiplier:1,extra_slippage_bps:10},
    {name:"3× / 0 bp",fee_multiplier:3,extra_slippage_bps:0},{name:"3× / 10 bp",fee_multiplier:3,extra_slippage_bps:10}]}));
});

it("exposes training objective and windows with bounded constructor choices",async()=>{
  render(<ResearchLab/>,{wrapper:MemoryRouter});await screen.findByRole("option",{name:/AAPL.US/});
  fireEvent.click(screen.getByRole("tab",{name:"Out-of-sample testing"}));
  fireEvent.change(screen.getByLabelText("fast · Parameter choices"),{target:{value:"10,20"}});
  fireEvent.change(screen.getByLabelText("Training objective"),{target:{value:"total_return"}});
  fireEvent.change(screen.getByLabelText("Training window"),{target:{value:"expanding"}});
  fireEvent.click(screen.getByRole("button",{name:"Run study"}));
  await waitFor(()=>expect(mock.startResearchLabJob).toHaveBeenCalledWith("walk_forward",expect.objectContaining({objective:"total_return",training:"expanding",holdout_bars:20,
    candidates:[{name:"candidate-1",parameters:{fast:10,slow:40}},{name:"candidate-2",parameters:{fast:20,slow:40}}]})));
});

it("does not silently replay the first of several evaluation tasks", async () => {
  mock.getResearchLabCatalog.mockResolvedValueOnce({ ...catalog, cases: [
    ...catalog.cases, { ...catalog.cases[0], id: "other", prompt: "Second task" },
  ] });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  await screen.findByRole("option", { name: /AAPL.US/ });
  fireEvent.click(screen.getByRole("tab", { name: "Task replay" }));
  const task = screen.getByLabelText("Evaluation task");
  expect(task).toBeInvalid();
  fireEvent.click(screen.getByRole("button", { name: "Run study" }));
  expect(mock.startResearchLabJob).not.toHaveBeenCalled();
  fireEvent.change(task, { target: { value: "other" } });
  expect(screen.getByText("Second task")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Run study" }));
  await waitFor(() => expect(mock.startResearchLabJob).toHaveBeenCalledWith("replay", { run_dir: "research-run", case_ids: ["other"] }));
});

it("replays actual trace runs and keeps the selected task prompt",async()=>{
  render(<ResearchLab/>,{wrapper:MemoryRouter});await screen.findByRole("option",{name:/AAPL.US/});
  fireEvent.click(screen.getByRole("tab",{name:"Task replay"}));
  expect(screen.getByText("Keep this task prompt unchanged.")).toBeInTheDocument();
  expect(screen.getByLabelText("Saved run")).toHaveValue("research-run");
  fireEvent.click(screen.getByRole("button",{name:"Run study"}));
  await waitFor(()=>expect(mock.startResearchLabJob).toHaveBeenCalledWith("replay",{run_dir:"research-run",case_ids:["research.window_boundary.v1"]}));
});

it("recovers the job's action and report after reload",async()=>{
  history.replaceState(null,"","/?job=saved");
  mock.getResearchLabJob.mockResolvedValue({id:"saved",action:"factor_audit",status:"completed",result:{kind:"factor_audit",count:1,finding_count:0,rows:[{id:"gtja191_149",minimum_bars:253,policy:"conditional_sample",valid:true}]}});
  render(<ResearchLab/>,{wrapper:MemoryRouter});
  expect(await screen.findByText("gtja191_149")).toBeInTheDocument();
  expect(screen.getByRole("tab",{name:"Factor contracts"})).toHaveAttribute("aria-selected","true");
});

it("refuses coercing booleans into fee multipliers",async()=>{
  render(<ResearchLab/>,{wrapper:MemoryRouter});await screen.findByRole("option",{name:/AAPL.US/});
  fireEvent.change(screen.getByLabelText("Trading fee multipliers"),{target:{value:"true"}});
  fireEvent.click(screen.getByRole("button",{name:"Run study"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("Enter finite numeric choices.");
  expect(mock.startResearchLabJob).not.toHaveBeenCalled();
});


it("restores the replay's original run and case alongside its report", async()=>{
  history.replaceState(null,"","/?job=replay");
  mock.getResearchLabJob.mockResolvedValue({id:"replay",action:"replay",status:"completed",request:{run_dir:"research-run",case_ids:["research.window_boundary.v1"]},
    result:{kind:"replay",evaluation_status:"passed",summary:{evaluation_coverage:1},reports:[]}});
  render(<ResearchLab/>,{wrapper:MemoryRouter});
  await screen.findByText("Saved run: research-run");
  expect(screen.getByLabelText("Saved run")).toHaveValue("research-run");
  expect(screen.getByLabelText("Evaluation task")).toHaveValue("research.window_boundary.v1");
});


it("localizes an empty parameter choice", async()=>{
  render(<ResearchLab/>,{wrapper:MemoryRouter}); await screen.findByRole("option",{name:/AAPL.US/});
  fireEvent.change(screen.getByLabelText("Trading fee multipliers"),{target:{value:"1,,2"}});
  fireEvent.click(screen.getByRole("button",{name:"Run study"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("Enter a value for every choice.");
  expect(mock.startResearchLabJob).not.toHaveBeenCalled();
});

it("downloads restored walk-forward CSV exports and hides them for other reports", async()=>{
  history.replaceState(null,"","/?job=walk-forward");
  mock.getResearchLabJob.mockResolvedValue({id:"walk-forward",action:"walk_forward",status:"completed",request:{},report_sha256:"b".repeat(64),
    evidence_check:{status:"verified",checked_files:92},
    result:{kind:"walk_forward",oos_total_return:0.1,holdout:null,folds:[]}});
  const csv=new Blob(["return,equity\n0.01,101\n"],{type:"text/csv"});
  const foldsCsv=new Blob(["phase,fold\nvalidation,1\n"],{type:"text/csv"});
  mock.downloadResearchLabOosEquity.mockResolvedValue(csv);
  mock.downloadResearchLabFoldSummary.mockResolvedValue(foldsCsv);
  const createObjectURL=vi.fn(()=>"blob:research-export");
  vi.stubGlobal("URL",class extends URL{static createObjectURL=createObjectURL;static revokeObjectURL=vi.fn();});
  const click=vi.spyOn(HTMLAnchorElement.prototype,"click").mockImplementation(()=>{});
  render(<ResearchLab/>,{wrapper:MemoryRouter});

  fireEvent.click(await screen.findByRole("button",{name:"OOS CSV"}));
  await waitFor(()=>expect(mock.downloadResearchLabOosEquity).toHaveBeenCalledWith("walk-forward","b".repeat(64)));
  expect(screen.getByText("Files checked 92")).toBeInTheDocument();
  expect(createObjectURL).toHaveBeenCalledWith(csv);
  fireEvent.click(screen.getByRole("button",{name:"Folds CSV"}));
  await waitFor(()=>expect(mock.downloadResearchLabFoldSummary).toHaveBeenCalledWith("walk-forward","b".repeat(64)));
  expect(createObjectURL).toHaveBeenCalledWith(foldsCsv);
  const report = new Blob(["original"]);
  mock.downloadResearchLabReport.mockResolvedValue(report);
  fireEvent.click(screen.getByRole("button", { name: "Download JSON" }));
  await waitFor(() => expect(createObjectURL).toHaveBeenCalledWith(report));
  expect(mock.downloadResearchLabReport).toHaveBeenCalledWith("walk-forward", "b".repeat(64));
  expect(click).toHaveBeenCalledTimes(3);

  fireEvent.click(screen.getByRole("tab",{name:"Factor contracts"}));
  expect(screen.queryByRole("button",{name:"OOS CSV"})).not.toBeInTheDocument();
  expect(screen.queryByRole("button",{name:"Folds CSV"})).not.toBeInTheDocument();
});

it("does not restore a different report under the same job ID", async () => {
  history.replaceState(null, "", "/?job=saved&report_sha256=original");
  mock.getResearchLabJob.mockResolvedValue({ id: "saved", action: "factor_audit", status: "completed", report_sha256: "replacement" });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect(await screen.findByText("Evidence unavailable or changed")).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Factor contracts" })).toHaveAttribute("aria-selected", "false");
});

it("passes the project source digest to the experiment and refuses a replacement", async () => {
  const digest = "c".repeat(64);
  mock.getResearchLabCatalog.mockResolvedValue({
    ...catalog, runs: [{ ...catalog.runs[0], source_card_sha256: digest }],
  });
  history.replaceState(null, "", "/?run=baseline&report_sha256=" + digest);
  const first = render(<ResearchLab />, { wrapper: MemoryRouter });
  await screen.findByRole("option", { name: /AAPL.US/ });
  fireEvent.click(screen.getByRole("button", { name: "Run study" }));
  await waitFor(() => expect(mock.startResearchLabJob).toHaveBeenCalledWith(
    "cost_sensitivity", expect.objectContaining({ run_dir: "baseline", source_card_sha256: digest }),
  ));
  first.unmount();
  history.replaceState(null, "", "/?run=baseline&report_sha256=" + "d".repeat(64));
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect(await screen.findByText("Evidence unavailable or changed")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Run study" })).toBeDisabled();
});

it("keeps the archive readable but withholds CSV exports when a trial changed", async () => {
  history.replaceState(null, "", "/?job=walk-forward");
  mock.getResearchLabJob.mockResolvedValue({ id: "walk-forward", action: "walk_forward", status: "completed",
    evidence_check: { status: "unavailable", checked_files: 0 },
    result: { kind: "walk_forward", oos_total_return: 0.1, holdout: null, folds: [] } });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect(await screen.findByRole("alert")).toHaveTextContent("Evidence unavailable or changed");
  expect(screen.getByRole("button", { name: "Download JSON" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "OOS CSV" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Folds CSV" })).toBeNull();
});

it("keeps the frozen study distinct from a changed parent backtest", async () => {
  history.replaceState(null, "", "/?job=walk-forward");
  mock.getResearchLabJob.mockResolvedValue({ id: "walk-forward", action: "walk_forward", status: "completed",
    request: { run_dir: "baseline" },
    source_check: { status: "unavailable", checked_files: 0 },
    evidence_check: { status: "verified", checked_files: 92 },
    result: { kind: "walk_forward", oos_total_return: 0.1, holdout: null, folds: [] } });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect((await screen.findByRole("alert")).parentElement).toHaveTextContent("Saved run · Evidence unavailable or changed");
  expect(screen.getByText(/Files checked 92/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Download JSON" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Run study" })).toBeDisabled();
  expect(screen.queryByRole("button", { name: "OOS CSV" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Folds CSV" })).toBeNull();
});

it("keeps a changed replay readable without treating it as reusable evidence", async () => {
  history.replaceState(null, "", "/?job=replay");
  mock.getResearchLabJob.mockResolvedValue({
    id: "replay", action: "replay", status: "completed", request: { run_dir: "research-run" },
    input_hashes: { replay_sha256: "a".repeat(64) },
    source_check: { status: "unavailable", checked_files: 0 },
    result: { kind: "replay", evaluation_status: "passed", summary: { evaluation_coverage: 1 }, reports: [] },
  });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect((await screen.findByRole("alert")).parentElement).toHaveTextContent("Replay inputs · Evidence unavailable or changed");
  expect(screen.getByRole("button", { name: "Download JSON" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Run study" })).toBeDisabled();
});

it("shows changed factor inputs separately from the saved findings", async () => {
  history.replaceState(null, "", "/?job=audit");
  mock.getResearchLabJob.mockResolvedValue({
    id: "audit", action: "factor_audit", status: "completed", request: { alpha_ids: ["alpha101_001"] },
    input_hashes: { audit_sha256: "a".repeat(64) },
    source_check: { status: "unavailable", checked_files: 0 },
    evidence_check: { status: "report_only", checked_files: 0 },
    result: { kind: "factor_audit", count: 1, finding_count: 0,
      rows: [{id: "alpha101_001", minimum_bars: 20, policy: "full_window", valid: true}] },
  });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect((await screen.findByRole("alert")).parentElement).toHaveTextContent("Factor audit inputs · Evidence unavailable or changed");
  expect(screen.getByRole("link", {name: "alpha101_001"})).toBeVisible();
  expect(screen.getByRole("button", {name: "Download JSON"})).toBeEnabled();
});

it("restores measured source cash alongside an explicit capacity scenario", async () => {
  history.replaceState(null, "", "/research-lab?job=capacity");
  mock.getResearchLabCatalog.mockResolvedValue({ ...catalog, runs: [{ ...catalog.runs[0], daily_cash: true }] });
  mock.getResearchLabJob.mockResolvedValue({
    id: "capacity", status: "completed", action: "cost_sensitivity",
    request: { run_dir: "baseline", scenarios: [
      { name: "baseline", fee_multiplier: 1, extra_slippage_bps: 0 },
      { name: "scaled", fee_multiplier: 1, extra_slippage_bps: 0, initial_cash: 1000000 },
    ] },
    result: { kind: "cost_sensitivity", break_even_brackets: [], rows: [
      { name: "baseline", initial_cash: 100000, replay: { identical: true, changed: [] } },
      { name: "scaled", initial_cash: 1000000, capacity: { status: "limited",
        first: { day: "2025-02-03", symbol: "AAPL.US", reason: "volume_limit", requested: 120, filled: 99 } } },
    ] },
  });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect(await screen.findByText("Frozen replay matched")).toBeTruthy();
  expect(screen.getByText(/Requested 120.*Filled 99.*Unfilled 21/)).toBeTruthy();
  expect(screen.getByLabelText(/Initial cash levels/)).toHaveValue("100000, 1000000");
});

it("prepares pinned Paper terms without advancing the account until submission", async () => {
  const us = { ...catalog.runs[0], daily_cash: true, source_card_sha256: "a".repeat(64) };
  const hk = { ...us, id: "other", codes: ["00700.HK"], source_card_sha256: "b".repeat(64) };
  mock.getResearchLabCatalog.mockResolvedValue({ ...catalog, runs: [us, hk] });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  fireEvent.change(await screen.findByLabelText("Reporting currency"), { target: { value: "USD" } });
  const accounts = screen.getByLabelText("Additional accounts (fixed)") as HTMLSelectElement;
  accounts.options[0].selected = true;
  fireEvent.change(accounts);
  const terms = { allocations: [.5, .5], fx_spread_bps: 5, settlement_sessions: { us: { "2026-01-01": 1 }, hk: { "2026-01-01": 2 } } };
  fireEvent.change(screen.getByLabelText(/Shared cash, allocations/), { target: { value: JSON.stringify(terms) } });
  fireEvent.click(screen.getByText("Prepare shared Paper account"));
  expect(mock.startResearchLabJob).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Run study" }));
  await waitFor(() => expect(mock.startResearchLabJob).toHaveBeenCalledWith("execution", {
    paper_id: expect.stringMatching(/^paper-/), through: us.end_date, run_dir: us.id,
    source_card_sha256: us.source_card_sha256, fetch_fx: true,
    reporting: { base: "USD", rates: {}, shared_cash: terms, accounts: [{ run_id: hk.id, report_sha256: hk.source_card_sha256 }] },
  }));
});

it("rejects numeric nested trade times before JavaScript can round the queue order", async () => {
  render(<ResearchLab />, { wrapper: MemoryRouter });
  await screen.findByRole("option", { name: /AAPL.US/ });
  fireEvent.click(screen.getByRole("tab", { name: "Execution replay" }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: '{"observations":[],"passive":{"trades":[{"at":1715126401489262273}]}}' } });
  fireEvent.click(screen.getByRole("button", { name: "Run study" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("nanosecond");
  expect(mock.startResearchLabJob).not.toHaveBeenCalled();
});

it.each(["verified", "unavailable"])("checks the second account export against %s sources", async (status) => {
  history.replaceState(null, "", "/research-lab?job=accounts");
  const digest = "a".repeat(64);
  mock.getResearchLabJob.mockResolvedValue({
    id: "accounts", action: "cost_sensitivity", status: "completed", request: {}, report_sha256: digest,
    source_check: { status, checked_files: 8 }, evidence_check: { status: "verified", checked_files: 9 },
    result: { kind: "cost_sensitivity", break_even_brackets: [], rows: ["first", "second"].map(name => ({
      name, fee_multiplier: 1, extra_slippage_bps: 0, consolidated: { base: "USD", total_return: 0.2 },
    })) },
  });
  mock.downloadResearchLabAccounts.mockRejectedValue(new Error("Source changed since opening"));
  render(<ResearchLab />, { wrapper: MemoryRouter });
  await screen.findByText("second");
  const button = screen.queryByRole("button", { name: "Consolidated CSV · second" });
  if (status === "unavailable") {
    expect(button).toBeNull();
    return;
  }
  fireEvent.click(button!);
  expect(mock.downloadResearchLabAccounts).toHaveBeenCalledWith("accounts", digest, 2);
  expect(await screen.findByText("Source changed since opening")).toBeVisible();
});

it.each(["shared_paper", "cost_sensitivity"])("separates sale proceeds and undated dividends in %s", async kind => {
  history.replaceState(null, "", "/research-lab?job=funding");
  const totals = { base: "USD", mode: "shared_cash", settled_cash: 100, unsettled: 35, fx_cost: 1,
    pending_sales_base: 20, dividend_receivable_base: 15, undated_dividend_count: 2, undated_dividend_base: 5,
    quote_date: "2026-01-05", units_per_usd: { USD: "1", HKD: "7.8" }, total_return: 0.05 };
  mock.getResearchLabJob.mockResolvedValue({
    id: "funding", status: "completed", request: {}, action: kind === "shared_paper" ? "execution" : kind,
    result: kind === "shared_paper" ? { ...totals, kind, pending: [], positions: {}, closing: 135, paper_id: "test" }
      : { kind, break_even_brackets: [], rows: [{ name: "first", consolidated: totals, fee_multiplier: 1, extra_slippage_bps: 0 }] },
  });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect((await screen.findByText("Unsettled sale proceeds")).nextElementSibling).toHaveTextContent(/USD.*20.00/);
  expect(screen.getByText("Still due at close").nextElementSibling).toHaveTextContent(/USD.*15.00/);
  expect(screen.getByText(/Dividends without a payment date/)).toHaveTextContent(/\(2\).*USD.*5.00/);
  expect(screen.getByText("HKD 7.8").parentElement).toHaveTextContent(/2026-01-05.*Units per USD/);
});

it("separates missing broker evidence from matching simulator runs", async () => {
  history.replaceState(null, "", "/research-lab?job=broker");
  const journal = { fills: [], orders: [], balance: "100", position: 0,
    comparison: [{ day: "2024-02-01", submitted: 1, minute_requested: 1, daily_fill: 1, minute_fill: 1,
      daily_price: "100", minute_price: "100.05", price_difference: { fill_change: "0.05" } }] };
  mock.getResearchLabJob.mockResolvedValue({
    id: "broker", status: "completed", request: {}, action: "execution",
    result: { kind: "execution", feed: "depth", engine: "nautilus_trader", version: "1",
      identical: false, simulation_identical: true, differences: [], batch: journal, incremental: journal,
      broker_check: { status: "partial", checked: ["fills"], unchecked: ["fills.fee"], differences: {} } },
  });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect(await screen.findByText(/Matched fields only/)).toBeVisible();
  expect(screen.getByText(/Unchecked.*fills.fee/)).toBeVisible();
  expect(screen.queryByText(/Record matched/)).toBeNull();
  expect(screen.getAllByText("Δ 0.05 USD")[0].closest("tr")).toHaveClass("text-destructive");
});

it("shows the shared account equity and each holding for both minute replays", async () => {
  history.replaceState(null, "", "/research-lab?job=basket");
  const journal = { fills: [{ symbol: "0700.HK", at: "1733153400000000000", currency: "HKD", quantity: 100, price: "333.20", fee: "42.87" }],
    pending_sales: [{ at: "1733153400000000000", amount: "370.40", currency: "HKD" }],
    receivables: [{ symbol: "BBB", amount: "22.30", currency: "USD", ex_date: "2024-11-25", pay_date: "2024-12-16" }],
    orders: [], balance: "1.00", positions: { AAA: 0, BBB: 199 }, equity: "996.00" };
  mock.getResearchLabJob.mockResolvedValue({
    id: "basket", status: "completed", request: {}, action: "execution",
    result: { kind: "execution", feed: "bar_open", engine: "paper", version: "minute_basket_v1",
      identical: true, differences: [], batch: journal, incremental: journal },
  });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect(await screen.findAllByText(/AAA × 0 · BBB × 199/)).toHaveLength(2);
  expect(screen.getAllByText(/370.40 HKD.*2024-12-02/)).toHaveLength(2);
  expect(screen.getAllByText("333.20 HKD")).toHaveLength(2);
  expect(screen.getAllByText("42.87 HKD")).toHaveLength(2);
  expect(screen.getAllByText(/22.30 USD.*2024-12-16/)).toHaveLength(2);
  expect(screen.getAllByText(/996\.00 USD/)).toHaveLength(2);
});

it("keeps large tapes available and pages both fill lists together", async () => {
  history.replaceState(null, "", "/research-lab?job=large");
  const fills = Array.from({ length: 26 }, (_, i) => ({
    symbol: "XYZ", at: "1733153400000000000", currency: "USD", quantity: 1, price: String(100 + i), fee: "0.01",
  }));
  const journal = { fills, orders: [], balance: "1.00", position: 26 };
  const request = { bars: Array(3000).fill({ at: "1733153400000000000", open: { XYZ: 20 } }) };
  mock.getResearchLabJob.mockResolvedValue({
    id: "large", status: "completed", action: "execution", request,
    result: { kind: "execution", feed: "bar_open", engine: "paper", version: "1",
      identical: true, differences: [], batch: journal, incremental: journal },
  });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect(await screen.findAllByText("100 USD")).toHaveLength(2);
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByText("125 USD")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(screen.getAllByText("125 USD")).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: /Expand.*JSON/ }));
  expect(JSON.parse((screen.getByRole("textbox") as HTMLTextAreaElement).value)).toEqual(request);
});

it("ignores a saved study that arrives after switching tabs", async () => {
  history.replaceState(null, "", "/?job=saved");
  let finish!: (value: unknown) => void;
  mock.getResearchLabJob.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  render(<ResearchLab />, { wrapper: MemoryRouter });
  await waitFor(() => expect(mock.getResearchLabJob).toHaveBeenCalledWith("saved"));
  const tab = screen.getByRole("tab", { name: "Out-of-sample testing" });
  fireEvent.click(tab);
  await act(async () => finish({ id: "saved", action: "factor_audit", status: "completed" }));
  expect(tab).toHaveAttribute("aria-selected", "true");
});

it("waits for a slow status read before polling the study again", async () => {
  history.replaceState(null, "", "/?job=saved");
  const running = { id: "saved", action: "factor_audit", status: "running" };
  let finish!: (value: unknown) => void;
  mock.getResearchLabJob.mockResolvedValueOnce(running)
    .mockReturnValueOnce(new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce({ ...running, status: "completed" });
  vi.useFakeTimers();
  try {
    await act(async () => { render(<ResearchLab />, { wrapper: MemoryRouter }); });
    await act(async () => vi.advanceTimersByTimeAsync(4000));
    expect(mock.getResearchLabJob).toHaveBeenCalledTimes(2);
    await act(async () => finish(running));
    await act(async () => vi.advanceTimersByTimeAsync(1000));
    expect(mock.getResearchLabJob).toHaveBeenCalledTimes(3);
  } finally {
    vi.useRealTimers();
  }
});

it.each([true, false])("only links a verified source matching both run and pin (%s)", async (valid) => {
  history.replaceState(null, "", "/?job=capital");
  const pin = "a".repeat(64);
  mock.getResearchLabCatalog.mockResolvedValue({ ...catalog, runs: [{ ...catalog.runs[0], source_card_sha256: pin }] });
  mock.getResearchLabJob.mockResolvedValue({
    id:"capital", action:"cost_sensitivity", status:"completed",
    request:{ run_dir:"/isolated/runs/baseline", scenarios:[{ name:"small",initial_cash:100000 }] },
    source_check:{status:"verified"}, input_hashes:{source_card_sha256:valid ? pin : "b".repeat(64)},
    result:{kind:"cost_sensitivity",rows:[{name:"small",initial_cash:100000,final_value:99050.49}],break_even_brackets:[]},
  });
  render(<MemoryRouter><ResearchLab /></MemoryRouter>);
  await screen.findByText(/99,050.49/);
  const link = screen.queryByRole("link", {name:/baseline/});
  if (valid) expect(link).toHaveAttribute("href", "/runs/baseline?report_sha256="+pin);
  else expect(link).toBeNull();
});

it("opens the verified child card instead of the differently archived parent", async () => {
  history.replaceState(null, "", "/?job=capital");
  const pin = "d".repeat(64);
  mock.getResearchLabCatalog.mockResolvedValue(catalog);
  mock.getResearchLabJob.mockResolvedValue({
    id:"capital", action:"cost_sensitivity", status:"completed",
    request:{run_dir:"/isolated/runs/baseline/ema_full"},
    source_check:{status:"verified", variant:{run:"baseline",name:"ema_full",sha256:pin,version:"cardVersion"}},
    input_hashes:{source_card_sha256:pin},
    result:{kind:"cost_sensitivity",rows:[],break_even_brackets:[]},
  });
  render(<MemoryRouter><ResearchLab /></MemoryRouter>);
  expect(await screen.findByRole("link",{name:/baseline .*ema_full/})).toHaveAttribute("href",
    "/runs/baseline?report_sha256="+pin+"&variant=ema_full&version=cardVersion");
});

it("uses checked history observations while retaining the original archived report", async () => {
  history.replaceState(null, "", "/research-lab?job=history");
  mock.getResearchLabJob.mockResolvedValue({
    id: "history", action: "walk_forward", status: "completed",
    evidence_check: { status: "verified", checked_files: 90 },
    history_observations: { later_start: { "target_positions.csv": {
      samples: 10, different_samples: 1, max_delta: 1,
      first_change: { day: "2025-04-07", symbol: "AAPL.US", full: 1, changed: 0 },
      last_change: { day: "2025-04-07" },
    }}},
    result: { kind: "walk_forward", oos_total_return: .1, folds: [], holdout: null,
      history_audit: { later_start: { "target_positions.csv": {samples:10,max_delta:1} } } },
  });
  render(<ResearchLab />, { wrapper: MemoryRouter });
  expect(await screen.findByText(/2025-04-07.*AAPL.US/, {selector:"strong"})).toBeVisible();
  expect(screen.getByText(/n = 10/)).toHaveTextContent("Periods with differences 1");
  expect(screen.getByRole("button",{name:"Download JSON"})).toBeEnabled();
});
