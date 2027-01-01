import { MemoryRouter, Routes, Route, useLocation } from "react-router";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { PaperTrading } from "../PaperTrading";
import { paperApi, personalApi, combineShadows } from "@/lib/api";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));
vi.mock("@/components/projects/LinkResearch", () => ({
  LinkResearch: ({ evidence, origin }: { evidence: unknown; origin?: unknown }) =>
    <output data-testid="paper-link" data-origin={JSON.stringify(origin)}>{JSON.stringify(evidence)}</output>,
}));
vi.mock("@/lib/api", () => ({
  api: { reviewPortfolio: vi.fn().mockResolvedValue({preflight:{status:"compatible"}}) },
  combineShadows: vi.fn(),
  personalApi: { list: vi.fn(), execute: vi.fn() },
  paperApi: { list: vi.fn(), get: vi.fn(), write: vi.fn(), preview: vi.fn() },
}));
const account = {
  id: "paper-1",
  label: "Example",
  base_currency: "USD",
  mode: "manual" as const,
  cursor_utc: "",
  hidden: 0,
  legacy_market: null,
  cash: { USD: "1000" },
  report: { total_return: null, max_drawdown: null },
  nav: [],
  positions: [],
  fills: [],
  orders: [],
  events: [],
  versions: [],
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(paperApi.list).mockResolvedValue([account]);
  vi.mocked(paperApi.get).mockResolvedValue(account);
});

it("keeps a small cash balance distinct from zero", async () => {
  vi.mocked(paperApi.get).mockResolvedValue({ ...account, cash: { USD: "0.00000001" } });
  renderPage();
  expect(await screen.findByText("0.00000001")).toBeVisible();
});

it("labels the fill price in the instrument currency rather than the account currency", async () => {
  vi.mocked(paperApi.get).mockResolvedValue({ ...account, fills: [
    { id: "trade", session_date: "2026-01-06", symbol: "0700.HK", side: "buy", qty: 100, price: "512", fee: "2", currency: "HKD" },
  ] });
  renderPage();
  expect(await screen.findByText("512 HKD")).toBeVisible();
});

function Draft() {
  const location = useLocation();
  return <p>{location.state.paperDraft}</p>;
}
function LocationProbe() {
  return <output data-testid="paper-query">{useLocation().search}</output>;
}
function renderPage(path = "/paper-trading") {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/paper-trading" element={<><LocationProbe /><PaperTrading /></>} />
        <Route path="/" element={<Draft />} />
      </Routes>
    </MemoryRouter>,
  );
}
test("selects an account without writing and hands settlement to the agent", async () => {
  renderPage();
  await screen.findByText(account.id);
  expect(screen.queryByRole("button", { name: "paper.create" })).toBeNull();
  expect(screen.queryByRole("button", { name: "paper.settle" })).toBeNull();
  fireEvent.click(screen.getAllByRole("link", { name: /paper.askAgent/ })[1]);
  expect(
    await screen.findByText("paper.updatePrompt · id=paper-1"),
  ).toBeInTheDocument();
  expect(paperApi.write).not.toHaveBeenCalled();
});
test("empty accounts hand creation to a draft, never a write", async () => {
  vi.mocked(paperApi.list).mockResolvedValue([]);
  renderPage();
  fireEvent.click(screen.getByRole("link", { name: /paper.askAgent/ }));
  expect(await screen.findByText("paper.accountDraft")).toBeInTheDocument();
  expect(paperApi.write).not.toHaveBeenCalled();
});
const version = {
  source_id: "journal",
  version: "v1",
  run_id: "frozen",
  market: "us",
  through: "2026-01-05",
  quarters: [],
  model: {
    leaves: [],
    hold: 4,
    stop: 0.03,
    weight: 0.1,
    benchmark: "SPY.US",
    train_end: "2025-05-01",
  },
};

test("strategy handoff pins the selected source, version and run without opening an account", async () => {
  vi.mocked(personalApi.list).mockResolvedValue([version]);
  renderPage();
  fireEvent.click(screen.getByRole("button", { name: "paper.personal" }));
  fireEvent.click(await screen.findByRole("link", { name: /paper.track/ }));
  expect(
    await screen.findByText(/paper.track · .*journal.*v1.*frozen/),
  ).toBeInTheDocument();
  expect(personalApi.execute).not.toHaveBeenCalled();
  expect(paperApi.write).not.toHaveBeenCalled();
});
test("a forward comparison cannot detach its source or show unearned historical returns", async () => {
  vi.mocked(personalApi.list).mockResolvedValue([version]);
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account,
    mode: "strategy",
    comparison: {
      opening_basis: "portfolio_snapshot",
      segments: [{version: "v1", portfolio_captured_at: "2026-01-05T22:30:00Z", opening_journal_version: "savedjournal123"}],
      source_id: "journal",
      version: "v1",
      anchor: "2026-01-05",
      real_through: "2026-01-05",
      paper_through: null,
      through: null,
      curve: [],
      reason: null,
      stopped: false,
      difference_pp: null,
    },
  });
  renderPage();
  await screen.findByRole("option", { name: "Example · USD" });
  fireEvent.change(screen.getByLabelText("paper.accounts"), {
    target: { value: account.id },
  });
  expect(await screen.findByText(/paper.waiting/)).toBeInTheDocument();
  expect(screen.getByText(/paper.openingChecked/)).toHaveTextContent("paper.activityJournal");
  const captured = "2026-01-05T22:30:00Z";
  const timestamp = screen.getByTitle(captured);
  expect(timestamp).toHaveAttribute("datetime", captured);
  expect(timestamp).toHaveTextContent(new Date(captured).toLocaleString("en", { timeZoneName: "short" }));
  expect(screen.getByText("savedjourn")).toHaveAttribute("title", "savedjournal123");
  expect(
    screen.queryByRole("button", { name: "paper.detach" }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText(/paper.gap/)).not.toBeInTheDocument();
  expect(personalApi.execute).not.toHaveBeenCalled();
});

test("combines only selected shadow accounts in the requested reporting currency", async () => {
  vi.mocked(paperApi.list).mockResolvedValue([
    { ...account, shadow: 1 },
    {
      ...account,
      id: "second",
      label: "Other",
      base_currency: "HKD",
      shadow: 1,
    },
  ]);
  vi.mocked(combineShadows).mockResolvedValue({
    currency: "USD",
    anchor: null,
    through: null,
    curve: [],
    difference_pp: null,
    reason: "waiting_for_common_marks",
    accounts: [{account_id: "second", currency: "HKD", anchor: "2026-01-05", through: null,
      reason: "cashflow_break", stopped: true}],
  });
  renderPage();
  fireEvent.click((await screen.findAllByText("paper.combine"))[0]);
  fireEvent.click(screen.getByRole("checkbox", { name: /Example/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /Other/ }));
  fireEvent.click(screen.getByRole("button", { name: "paper.combine" }));
  expect(await screen.findByText("paper.waiting")).toBeInTheDocument();
  expect(screen.getByText("portfolio.comparison.flowBreak")).toBeInTheDocument();
  expect(screen.getByText(/paper.trackingEnded/)).toBeInTheDocument();
  expect(combineShadows).toHaveBeenCalledWith(["paper-1", "second"], "USD");
  vi.mocked(combineShadows).mockResolvedValueOnce({
    currency: "USD", anchor: "2025-12-31", through: null, curve: [], difference_pp: null,
    reason: "journal_conflicting_mark", conflict: {market: "us", symbol: "SPY.US", date: "2026-01-02"},
  });
  fireEvent.click(screen.getByRole("button", { name: "paper.combine" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "portfolio.attribution.conflictingMark US · SPY.US · 2026-01-02",
  );
  const amounts = {
    equity_gap: { opening_gap: 0, fees_saved: 1, unmatched_cash: -10, price_effect: null, matched_sides: 0,
      position_change: 2, dividend_effect: 0, fractional_cash: 0, fx_effect: 2, unexplained: 0, gap: -5 },
    real: { opening: 200, transfers: 4, local_pnl: 10, fx_effect: -24, closing: 190 },
    paper: { opening: 200, transfers: 4, local_pnl: 3, fx_effect: -22, closing: 185 },
  };
  vi.mocked(combineShadows).mockResolvedValue({
    currency: "USD", anchor: "2026-01-05", through: "2026-01-07", reason: "missing_fx",
    difference_pp: -2.5, real_nav: 190, paper_nav: 185,
    curve: [{ date: "2026-01-07", fx_date: "2026-01-05", real: -0.07, paper: -0.095 }],
    accounts: [{ account_id: "second", currency: "HKD", anchor: "2026-01-02", through: "2026-01-09",
      reason: "nonpositive_base", stopped: false, reporting: amounts,
      native: { ...amounts, equity_gap: { ...amounts.equity_gap, gap: -50 } } }],
    attribution: { ...amounts, opening_fx_date: "2026-01-03", by_currency: { HKD: amounts } },
  });
  fireEvent.click(screen.getByRole("button", { name: "paper.combine" }));
  expect(await screen.findByText("paper.missingFx")).toBeInTheDocument();
  expect(screen.getByText("2026-01-03 → 2026-01-05")).toBeInTheDocument();
  fireEvent.click(screen.getByText("HKD → USD"));
  expect(screen.getAllByText("-5.00 USD")).toHaveLength(3);
  expect(screen.getByText("paper.nonpositiveBase")).toBeInTheDocument();
  expect(screen.getByText("2026-01-02 → 2026-01-09")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Other", {selector:"bdi"}));
  fireEvent.click(screen.getByText("HKD", {selector:"summary"}));
  expect(screen.getByText("-50.00 HKD")).toBeVisible();
  expect(screen.getAllByText("paper.gapFx")[1].nextElementSibling).toHaveTextContent("+2.00 USD");
  expect(screen.getAllByText("paper.noPriceMatch")).toHaveLength(4);
  expect(screen.getAllByText("paper.fxEffect")[1].closest("tr")).toHaveTextContent("-24-22");
  fireEvent.click(screen.getByRole("checkbox", { name: /Other/ }));
  expect(screen.queryByText("paper.fxEffect")).not.toBeInTheDocument();
});

it("shows the worker diagnosis without requesting another settlement", async () => {
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account,
    daily: {
      status: "incident",
      checked: "2026-12-10T21:30:00Z",
      day: "2026-12-10",
      diagnosis: "Verify the saved version.",
    },
  });
  renderPage();
  expect(await screen.findByText("Verify the saved version.")).toBeTruthy();
  expect(screen.queryByText(/paper.advance/)).toBeNull();
  expect(paperApi.write).not.toHaveBeenCalled();
});

it("opens the account linked by the Agent without writing or selecting the first row", async () => {
  const target = { ...account, id: "b".repeat(32), label: "Forward" };
  vi.mocked(paperApi.list).mockResolvedValue([account, target]);
  vi.mocked(paperApi.get).mockResolvedValue(target);
  renderPage(`/paper-trading?account=${target.id}`);
  expect(await screen.findByText(target.id)).toBeTruthy();
  expect(paperApi.get).not.toHaveBeenCalledWith(account.id);
  expect(paperApi.write).not.toHaveBeenCalled();
});

test("replays a five-minute snapshot without creating an account and audits the exact receipt", async () => {
  const receipt = { status: "ok", tool: "paper_trade", fills: [] };
  vi.mocked(paperApi.write).mockResolvedValueOnce(receipt).mockResolvedValueOnce({ status: "ok" });
  renderPage();
  await screen.findByText(account.id);
  fireEvent.click(screen.getByText("paper.snapshot"));
  fireEvent.change(screen.getByLabelText("paper.matchInterval"), { target: { value: "5m" } });
  fireEvent.change(screen.getByLabelText("paper.date"), { target: { value: "2026-12-04" } });
  fireEvent.click(screen.getAllByRole("button", {name:"paper.previewOnly"})[1]);
  fireEvent.click(await screen.findByRole("button", {name:"paper.audit"}));
  const state = { cash: 100000, positions: [] };
  expect(paperApi.write).toHaveBeenNthCalledWith(1, {action:"simulate",simulation:{
    interval:"5m",market:"cn_a",account_state:state,orders:[],from_date:"2026-12-04",to_date:"2026-12-04",fill_model:"volume_share"
  }});
  expect(paperApi.write).toHaveBeenNthCalledWith(2, {action:"reconcile",account_state:state,result:receipt});
});

test("a failed audit retry removes the old verdict but keeps the simulation", async () => {
  vi.mocked(paperApi.write)
    .mockResolvedValueOnce({ status: "preview" })
    .mockResolvedValueOnce({ status: "matched" })
    .mockRejectedValueOnce(new Error("audit unavailable"))
    .mockResolvedValueOnce({ status: "checked" });
  renderPage();
  await screen.findByText(account.id);
  fireEvent.click(screen.getByText("paper.snapshot"));
  fireEvent.change(screen.getByLabelText("paper.date"), { target: { value: "2026-12-04" } });
  fireEvent.click(screen.getAllByRole("button", {name:"paper.previewOnly"})[1]);
  const audit = await screen.findByRole("button", {name:"paper.audit"});
  fireEvent.click(audit);
  await screen.findByText(/"matched"/);
  fireEvent.click(audit);
  expect(await screen.findByText("audit unavailable")).toBeVisible();
  expect(screen.queryByText(/"matched"/)).toBeNull();
  expect(screen.getByText(/"preview"/)).toBeVisible();
  fireEvent.click(audit);
  expect(await screen.findByText(/"checked"/)).toBeVisible();
  expect(screen.queryByText("audit unavailable")).toBeNull();
});

test("snapshot creation is explicit and scoped to a new account", async () => {
  vi.mocked(paperApi.write).mockResolvedValueOnce({id:"fresh"});
  renderPage();
  await screen.findByText(account.id);
  fireEvent.click(screen.getByText("paper.snapshot"));
  fireEvent.click(screen.getByRole("button",{name:"paper.newAccount"}));
  fireEvent.change(screen.getByLabelText("paper.label"), {target:{value:"Test"}});
  expect(paperApi.write).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button",{name:"paper.create"}));
  await screen.findByText(/paper.saved/);
  expect(paperApi.write).toHaveBeenCalledWith({action:"create",base_currency:"CNY",label:"Test",
    interval:"1D",automatic:false,snapshot:{cash:"100000",positions:[]},request_id:expect.any(String)});
});

test("holdout links the generated report only for the selected journal version", async () => {
  vi.mocked(personalApi.list).mockResolvedValue([version, { ...version, version: "v2" }]);
  vi.mocked(personalApi.execute).mockResolvedValue({
    version: "v1", run_id: "personal-test", report_sha256: "abc",
    metrics: { total_return: 0.04, max_drawdown: -0.03, total_trades: 5, gross_turnover: 1, fees: 2 },
  });
  renderPage();
  fireEvent.click(screen.getByRole("button", { name: "paper.personal" }));
  fireEvent.click(await screen.findByRole("button", { name: "paper.journalBacktest" }));
  expect(await screen.findByRole("link", { name: /reports.fullReport/ })).toHaveAttribute(
    "href", "/runs/personal-test?report_sha256=abc",
  );
  expect(personalApi.execute).toHaveBeenCalledWith({
    action: "backtest", version: "v1", source_id: "journal", robustness: true,
  });
  fireEvent.change(screen.getByRole("combobox", { name: /paper.personal/ }), { target: { value: "v2" } });
  expect(screen.queryByText(/reports.fullReport/)).toBeNull();
  expect(screen.queryByText("journal / v1")).toBeNull();
  expect(screen.getByText("journal / v2")).toBeInTheDocument();
  expect(paperApi.write).not.toHaveBeenCalled();
});

test("a pinned handoff verifies before offering manual Paper creation", async () => {
  const pin = "a".repeat(64);
  vi.mocked(paperApi.preview).mockResolvedValue({
    version: "v1", symbols: ["AAPL.US"],
    differences: { market: "us", backtest_slippage: 0.001, whole_shares: true },
  });
  vi.mocked(paperApi.write).mockResolvedValue({ id: account.id });
  renderPage("/paper-trading?run=trial&report_sha256=" + pin);
  expect(await screen.findByText("AAPL.US")).toBeInTheDocument();
  expect(paperApi.preview).toHaveBeenCalledWith("trial", pin);
  expect(paperApi.write).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("paper.label"), { target: { value: "Trial" } });
  fireEvent.change(screen.getByLabelText(/paper.cash · USD/), { target: { value: "1250" } });
  fireEvent.click(screen.getByRole("button", { name: /paper.create ·/ }));
  expect(paperApi.write).toHaveBeenCalledWith({
    action: "create", strategy_ref: "trial", report_sha256: pin, automatic: false,
    label: "Trial", cash: "1250", base_currency: "USD", start: "next_session", request_id: expect.any(String),
  });
  expect(await screen.findByText("paper.accounts · " + account.id)).toBeInTheDocument();
});

test("changed evidence cannot fall back to an unpinned strategy", async () => {
  vi.mocked(paperApi.preview).mockRejectedValue(new Error("Changed"));
  renderPage("/paper-trading?run=trial&report_sha256=" + "b".repeat(64));
  expect(await screen.findByText("projects.changedEvidence")).toBeInTheDocument();
  expect(screen.queryByText(/paper.fromRun/)).toBeNull();
  expect(paperApi.write).not.toHaveBeenCalled();
});

test("explains why the last captured day has no return or balance", async () => {
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account,
    nav: [{ date: "2026-12-08", gap: "invalid", nav_base: null, cash_base: null,
      provisional: 0, hindsight: 0, isolation_level: "builtin" }],
    report: { ...account.report, gap: { date: "2026-12-08", reason: "invalid" } },
  });
  renderPage();
  expect(await screen.findByText("2026-12-08 · portfolio.comparison.invalidClose")).toBeInTheDocument();
  expect(screen.getByText("paper.nav").nextElementSibling).toHaveTextContent("—");
});

const equityOption = vi.hoisted(() => vi.fn());
vi.mock("@/lib/echarts", () => ({
  echarts: { init: () => ({ setOption: equityOption, dispose: vi.fn(), resize: vi.fn() }) },
}));

test("a pending transfer date breaks the chart without plotting zero or an estimated close", async () => {
  const point = { cash_base: "100", provisional: 0, hindsight: 0, isolation_level: "builtin" };
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account,
    nav: [
      { ...point, date: "2026-12-07", nav_base: "100" },
      { ...point, date: "2026-12-08", nav_base: "125", provisional: 1, gap: "pending" },
      { ...point, date: "2026-12-09", nav_base: "200",
        dividend_receivable: { total: 10, rate_date: null, legs: [{ currency: "USD", amount: 10, value: 10, rate: 1 }] } },
    ],
    report: { ...account.report, gap: { date: "2026-12-08", reason: "pending" } },
  });
  renderPage();
  expect(await screen.findByText("2026-12-08 · portfolio.comparison.pending")).toBeInTheDocument();
  expect(screen.getByText(/paper.dividendOutstanding/)).toHaveTextContent(/USD.*10.00/);
  await waitFor(() => expect(equityOption).toHaveBeenCalled());
  expect(equityOption.mock.calls[0]?.[0].series[0]).toMatchObject({
    data: [100, null, 200], connectNulls: false,
  });
});

test("an invalid latest journal cannot supply a tracking balance or hide a valid version", async () => {
  vi.mocked(personalApi.list).mockResolvedValue([
    { ...version, version: "bad", error: "journal_evidence_unavailable", run_id: null, model: null },
    version,
  ]);
  renderPage();
  fireEvent.click(screen.getByRole("button", { name: "paper.personal" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("paper.journalUnavailable");
  expect(screen.getByRole("alert")).toHaveTextContent("journal / bad");
  expect(screen.getByRole("option", { name: /portfolio.attribution.recordLabel/ })).toHaveValue("v1");
  expect(screen.queryByRole("option", { name: /bad|paper.journalExtend/ })).toBeNull();
  expect(screen.queryByRole("link", { name: /paper.track/ })).toBeNull();
  expect(screen.getByRole("button", { name: "paper.journalBacktest" })).toBeInTheDocument();
  expect(personalApi.execute).not.toHaveBeenCalled();
});

test("links only the active Paper binding even when another version appears last", async () => {
  const active = { binding_id: "a".repeat(32), sha256: "b".repeat(64), stored_at_utc: "" };
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account, mode: "strategy", binding_id: active.binding_id,
    versions: [active, { ...active, binding_id: "c".repeat(32), sha256: "d".repeat(64) }],
  });
  renderPage();
  expect(JSON.parse((await screen.findByTestId("paper-link")).textContent!)).toEqual({
    paper_account_id: account.id, binding_id: active.binding_id, version: active.sha256,
  });
});

test("cannot link a Paper strategy with missing version evidence", async () => {
  vi.mocked(paperApi.get).mockResolvedValue({ ...account, mode: "strategy", binding_id: "unknown" });
  renderPage();
  await screen.findByText(account.id);
  expect(screen.queryByTestId("paper-link")).toBeNull();
});

test("personal review shows disconnected real periods beside a continuous Paper return", async () => {
  vi.mocked(personalApi.list).mockResolvedValue([version]);
  vi.mocked(personalApi.execute).mockResolvedValue({
    version: "v1",
    windows: [{
      test_start: "2025-07-08", test_end: "2025-07-11", real_return: null, paper_return: .02,
      real_periods: [
        { start: "2025-07-08", end: "2025-07-08", sessions: 1, funded: false },
        { start: "2025-07-09", end: "2025-07-11", sessions: 3, funded: true, twr: .05, max_drawdown: -.03 },
      ],
    }],
  });
  renderPage("/paper-trading?personal");
  fireEvent.click(await screen.findByRole("button", { name: "paper.review" }));
  expect((await screen.findByText("portfolio.attribution.gap")).closest("tr")).toHaveTextContent("2025-07-08");
  expect(screen.getByText("2025-07-09 – 2025-07-11").closest("tr")).toHaveTextContent("5%-3%");
  expect(screen.getByRole("heading", { name: /paper.title.*2%/ })).toBeInTheDocument();
  expect(screen.getAllByRole("table")).toHaveLength(1);
});

test("forward comparison keeps both return periods after a withdrawal without a full-window spread", async () => {
  const periods = [
    { start: "2026-01-06", end: "2026-01-06", sessions: 1, funded: false },
    { start: "2026-01-07", end: "2026-01-07", sessions: 1, funded: true, twr: 0.02, max_drawdown: 0 },
  ] as const;
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account, mode: "strategy",
    comparison: {
      source_id: "journal", version: "v1", anchor: "2026-01-05",
      real_through: "2026-01-07", paper_through: "2026-01-07", through: "2026-01-07",
      curve: periods.map(p => ({ date: p.start, real: null, paper: null })),
      reason: null, stopped: false, difference_pp: null,
      real_periods: [...periods], paper_periods: [...periods],
    },
  });
  renderPage();
  await screen.findByRole("option", { name: "Example · USD" });
  fireEvent.change(screen.getByLabelText("paper.accounts"), { target: { value: account.id } });
  expect(await screen.findAllByText("portfolio.attribution.gap")).toHaveLength(2);
  expect(screen.getAllByText("2%")).toHaveLength(2);
  expect(screen.queryByText(/paper.gap/)).not.toBeInTheDocument();
});

test("keeps a single verified close visible without carrying it into the latest NAV", async () => {
  const pending = { cash_base: null, nav_base: null, provisional: 1, hindsight: 0, isolation_level: null, gap: "pending" as const };
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account,
    nav: [
      { ...pending, date: "2026-12-07" },
      { date: "2026-12-08", nav_base: "101", cash_base: "101", provisional: 0, hindsight: 0, isolation_level: "builtin" },
      { ...pending, date: "2026-12-09" },
    ],
    report: { ...account.report, gap: { date: "2026-12-07", reason: "pending" } },
  });
  renderPage();
  expect(await screen.findByText("2026-12-08 · 101 USD")).toBeVisible();
  expect(screen.getByText("paper.nav").nextElementSibling).toHaveTextContent("—");
  await waitFor(() => expect(equityOption).toHaveBeenCalled());
  const option = equityOption.mock.calls[0][0];
  expect(option.series[0]).toMatchObject({ data: [null, 101, null], showAllSymbol: true, connectNulls: false });
  expect(option.tooltip.valueFormatter(null)).toBe("—");
  expect(option.tooltip.valueFormatter(101)).toBe("101 USD");
});

test("a failed refresh retires the previously loaded account and its action links", async () => {
  renderPage();
  await screen.findByText(account.id);
  vi.mocked(paperApi.get).mockRejectedValueOnce(new Error("Refresh unavailable"));
  fireEvent(document, new Event("visibilitychange"));
  expect(await screen.findByText("Refresh unavailable")).toBeVisible();
  expect(screen.queryByText(account.id)).toBeNull();
  expect(screen.queryByText("paper.nav")).toBeNull();
  expect(paperApi.write).not.toHaveBeenCalled();
});

test("keeps an unavailable link unselected until the intended account is visible", async () => {
  const target = { ...account, id: "hidden-123", hidden: 1, label: "Hidden" };
  vi.mocked(paperApi.list).mockResolvedValueOnce([account]).mockResolvedValueOnce([account, target]);
  vi.mocked(paperApi.get).mockResolvedValue(target);
  renderPage("/paper-trading?account=hidden-123");
  await screen.findByText(/Example · USD/);
  expect(screen.getByLabelText("paper.accounts")).toHaveValue("");
  expect(paperApi.get).not.toHaveBeenCalled();
  fireEvent.click(screen.getByLabelText("paper.showHidden"));
  const code = await screen.findByText(target.id);
  expect(code).not.toBeVisible();
  fireEvent.click(code.closest("details")!.querySelector("summary")!);
  expect(code).toBeVisible();
  expect(paperApi.get).toHaveBeenCalledTimes(1);
  expect(paperApi.get).toHaveBeenCalledWith(target.id);
  fireEvent.click(screen.getByLabelText("paper.showHidden"));
  expect(screen.queryByText(target.id)).toBeNull();
  expect(paperApi.write).not.toHaveBeenCalled();
});

test("a rejected journal identifies the unfunded session and offers no strategy actions", async () => {
  vi.mocked(personalApi.list).mockResolvedValue([{
    ...version, model: null, run_id: null,
    quarters: ["2025Q3", "2025Q4"].map(quarter => ({
      quarter, passed: false, reason: "journal_nonpositive_capital: 2026-01-02",
    })),
  }]);
  renderPage("/paper-trading?personal");
  expect(await screen.findByText(/paper.unfundedActivity/)).toHaveTextContent("2026-01-02");
  expect(screen.queryByText(/journal_nonpositive_capital/)).toBeNull();
  expect(screen.queryByRole("link", { name: /paper.track/ })).toBeNull();
  expect(personalApi.execute).not.toHaveBeenCalled();
});

test.each(["binding=old&version=v1", "binding=current&version=v2", "binding=current&version=v1&version=v2"])("stale or ambiguous project links hide the current strategy (%s)", async query => {
  const active = { binding_id: "current", sha256: "v1", stored_at_utc: "" };
  vi.mocked(paperApi.get).mockResolvedValue({ ...account, mode: "strategy", binding_id: active.binding_id, versions: [active] });
  renderPage("/paper-trading?account=" + account.id + "&" + query);
  expect(await screen.findByRole("alert")).toHaveTextContent("projects.changedEvidence");
  expect(screen.queryByTestId("paper-link")).toBeNull();
  expect(paperApi.write).not.toHaveBeenCalled();
});

test("keeps the project and hypothesis for explicit linking after creation", async () => {
  const pin = "a".repeat(64);
  const active = { binding_id: "current", sha256: "v1", stored_at_utc: "" };
  const result = { ...account, mode: "strategy" as const, binding_id: active.binding_id, versions: [active] };
  vi.mocked(paperApi.get).mockResolvedValue(result);
  vi.mocked(paperApi.write).mockResolvedValue(result);
  vi.mocked(paperApi.preview).mockResolvedValue({
    version: "v1", symbols: ["AAPL.US"], differences: { market: "us", backtest_slippage: 0.001, whole_shares: true },
  });
  renderPage("/paper-trading?run=trial&report_sha256=" + pin + "&project=prj_1&idea=idea_2");
  await screen.findByText("AAPL.US");
  fireEvent.change(screen.getByLabelText("paper.label"), { target: { value: "Trial" } });
  fireEvent.change(screen.getByLabelText(/paper.cash · USD/), { target: { value: "1250" } });
  fireEvent.click(screen.getByRole("button", { name: /paper.create ·/ }));
  await waitFor(() => expect(screen.getByTestId("paper-link")).toHaveAttribute("data-origin",
    JSON.stringify({ project: "prj_1", idea: "idea_2", run: "trial", report: pin })));
  expect(paperApi.write).toHaveBeenCalledTimes(1);
  expect(vi.mocked(paperApi.write).mock.calls[0][0]).not.toHaveProperty("project");
});

test("shows the funded drawdown for each date and keeps missing values distinct from zero", async () => {
  const point = { cash_base: "100", provisional: 0, hindsight: 0, isolation_level: "builtin" };
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account,
    nav: ["01", "02", "03"].map(day => ({ ...point, date: "2026-12-" + day, nav_base: "100" })),
    drawdowns: { "2026-12-02": 0, "2026-12-03": -0.25 },
  });
  renderPage();
  fireEvent.click(await screen.findByText("paper.history"));
  for (const [day, value] of [["01", "—"], ["02", "0%"], ["03", "-25%"]]) {
    expect(screen.getByText("2026-12-" + day).closest("p")).toHaveTextContent("runDashboard.seriesDrawdown " + value);
  }
});

test("replays account dates locally, pauses on seek and stops at the final observation", async () => {
  const point = { cash_base: "100", provisional: 0, hindsight: 0, isolation_level: "builtin" };
  vi.mocked(paperApi.get).mockResolvedValue({ ...account,
    nav: ["01", "03", "04"].map(day => ({ ...point, date: "2026-12-" + day, nav_base: "100", provisional: day === "03" ? 1 : 0 })),
    drawdowns: { "2026-12-01": 0, "2026-12-04": -0.25 },
  });
  renderPage();
  fireEvent.click(await screen.findByText("paper.history"));
  const slider = screen.getByRole("slider", { name: "paper.date" });
  vi.useFakeTimers();
  try {
    const replay = () => fireEvent.click(screen.getByRole("button", { name: "paper.replay" }));
    const tick = () => act(() => { vi.advanceTimersByTime(600); });
    fireEvent.click(screen.getByRole("button", { name: "paper.replaySpeed" }));
    replay();
    expect(slider).toHaveValue("0");
    tick();
    expect(slider).toHaveAttribute("aria-valuetext", "2026-12-03");
    expect(screen.getByText("— USD")).toBeVisible();
    fireEvent.change(slider, { target: { value: "0" } });
    tick();
    expect(slider).toHaveValue("0");
    replay();
    tick();
    tick();
    expect(slider).toHaveValue("2");
    expect(screen.getByRole("button", { name: "paper.replay" })).toBeVisible();
    expect(paperApi.write).not.toHaveBeenCalled();
    expect(paperApi.get).toHaveBeenCalledTimes(1);
  } finally { vi.useRealTimers(); }
});

test.each([
  ["us", "msft", "MSFT.US", "USD"],
  ["us", "BRK.B", "BRK-B.US", "USD"],
  ["hk", "700", "00700.HK", "HKD"],
  ["cn_a", "600519", "600519.SH", "CNY"],
  ["cn_a", "000001", "000001.SZ", "CNY"],
])("starts daily tracking of %s %s from a holding and remaining cash without JSON", async (market, input, symbol, currency) => {
  vi.mocked(paperApi.write).mockResolvedValueOnce({ id: account.id });
  renderPage("/paper-trading?setup=tracking");
  const fill = (name: RegExp, value: string) =>
    fireEvent.change(screen.getByLabelText(name), { target: { value } });
  fill(/^paper.label/, "My holdings");
  fill(/^paper.market/, market);
  fill(/^paper.remainingCash/, "5000");
  fill(/^paper.symbol/, input);
  fill(/^paper.quantity/, "5");
  fill(/^paper.cost/, "458.76");
  expect(screen.queryByText(/JSON/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "paper.create" }));
  await waitFor(() => expect(paperApi.write).toHaveBeenCalledWith(expect.objectContaining({
    action: "create", automatic: true, base_currency: currency, label: "My holdings",
    snapshot: { cash: "5000", positions: [{ symbol, qty: 5, avg_cost: "458.76" }] },
  })));
});

test("switching accounts persists the new selection without carrying over report pins", async () => {
  const target = { ...account, id: "c".repeat(32), label: "Second" };
  vi.mocked(paperApi.list).mockResolvedValue([account, target]);
  vi.mocked(paperApi.get).mockImplementation(async id => id === target.id ? target : account);
  renderPage("/paper-trading?account=" + account.id);
  await screen.findByText(account.id);
  fireEvent.change(screen.getByLabelText("paper.accounts"), { target: { value: target.id } });
  expect(await screen.findByText(target.id)).toBeInTheDocument();
  expect(screen.getByTestId("paper-query")).toHaveTextContent("?account=" + target.id);
  expect(paperApi.write).not.toHaveBeenCalled();
});
