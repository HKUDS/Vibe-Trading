import { MemoryRouter } from "react-router";
import { paperApi, type Comparison } from "@/lib/api";
import { ShadowBranch } from "../ShadowBranch";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { it, vi, expect, beforeEach } from "vitest";
import { api } from "@/lib/api";
import i18n from "@/i18n";
import { PortfolioReview } from "../PortfolioReview";
import { Inputs } from "../Inputs";
import { Ledger, Results } from "../ReviewLedger";

vi.mock("@/lib/api", () => ({
  paperApi: { list: vi.fn(async () => []) },
  api: {
    reviewPortfolio: vi.fn(),
    listProjects: vi.fn(async () => ({ projects: [] })),
  },
}));
const initial = {
  snapshot_id: "sample",
  execution: {},
  disclosures: [{ holdings: [{ pct_of_net_assets: 8 }] }],
  plan: { targets: { A: 0.6, B: 0.4 }, shocks: { A: -0.1, B: 0 } },
};
const response = {
  snapshot_id: "sample",
  book: { coverage: 0.25, lookthrough: [{ id: "US:DEMO", weight: 0.07 }] },
  execution: { first: { stage: "fill" } },
  parents: [{ order: "leg1", origin: "execution", symbol: "DEMO.US", quantity: 10 }],
  allocation: {
    plans: [
      {
        plan: "target",
        stress: -5.5,
        feasible: false,
        violations: ["no_sell"],
      },
      { plan: "cash_only", stress: -6, feasible: true },
    ],
  },
};
const review = vi.mocked(api.reviewPortfolio);
beforeEach(async () => {
  vi.clearAllMocks();
  review.mockReset();
  await i18n.changeLanguage("en");
  review.mockResolvedValueOnce({ input: initial }).mockResolvedValue(response);
});
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
async function demo() {
  render(<MemoryRouter><PortfolioReview snapshot={null} /></MemoryRouter>);
  click("Try sample data");
  await screen.findByText("7%");
}
it("shows the stress and feasibility of each plan and sends the selected sleeves", async () => {
  await demo();
  click("Stress & costs");
  expect(screen.getByText("-5.5").closest("tr")).toHaveTextContent("No sales");
  expect(screen.getByText("-6").closest("tr")).toHaveTextContent("Cash only");
  click(/8% \/ 6%/);
  await waitFor(() =>
    expect(review).toHaveBeenCalledWith(
      expect.objectContaining({
        budget: expect.objectContaining({ caps: { "US:DEMO": 0.1 } }),
      }),
    ),
  );
});
it("takes the pinned order to depth replay and returns to the original", async () => {
  await demo();
  click("Execution gaps");
  click(/Depth replay · leg1/);
  review.mockResolvedValueOnce({
    ...response,
    tape: { engine: "nautilus_trader", identical: true },
  });
  click("Calculate");
  await screen.findByText("nautilus_trader");
  expect(review).toHaveBeenLastCalledWith(
    expect.objectContaining({
      tape: expect.objectContaining({ order: "leg1" }),
    }),
  );
  click(/← Execution gaps/);
  await screen.findByText(/Depth replay · leg1/);
});
it("rejects a response from another snapshot", async () => {
  review
    .mockReset()
    .mockResolvedValueOnce({ input: initial })
    .mockResolvedValueOnce({ ...response, snapshot_id: "other" });
  render(<PortfolioReview snapshot={null} />);
  click("Try sample data");
  expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("casebook.missing_or_changed"));
  expect(screen.queryByText("7%")).toBeNull();
});
it.each(["ar", "de", "en", "es", "fa", "id", "ja", "ko", "pt-BR", "tr", "zh-CN"])(
  "renders translated attribution, evidence and model controls for %s",
  async (lang) => {
    await i18n.changeLanguage(lang);
    await waitFor(() => expect(i18n.hasResourceBundle(lang, "translation")).toBe(true));
    const dict = i18n.getResourceBundle(lang, "translation");
    expect(dict.portfolioReview.relative).toBeTruthy();
    expect(dict.casebook.sheetImport).toBeTruthy();
    render(
      <Results
        tab="relative"
        report={{
          relative: {
            allocation: 0.008, selection: 0.01, interaction: 0.002,
            peer_view: {benchmark_gap: -0.035, classifications: [{symbol: "AA.US", sector: "SIC 35", source: "filing receipt"}]},
            realized_view: {factors: [{factor: "IWM minus SPY", variance_share: 0.45}]},
          },
        }}
        apply={vi.fn()}
        stageBudget={vi.fn()}
        relative={vi.fn()}
      />,
    );
    expect(screen.getAllByText(dict.portfolioReview.interaction)[0]).toBeVisible();
    expect(screen.getByText(dict.casebook.peerGroups)).toBeVisible();
    expect(screen.getByText(dict.casebook.realizedFactors)).toBeVisible();
    expect(screen.getByText("filing receipt")).toBeVisible();
    expect(screen.getByText("IWM minus SPY")).toBeVisible();
  },
);

it("submits a zero-initial candidate with fund exposure without editing the original targets", async () => {
  await demo();
  click("Stress & costs");
  click(/7% \+ 4%/);
  await waitFor(() =>
    expect(review).toHaveBeenCalledWith(
      expect.objectContaining({
        candidates: [
          expect.objectContaining({
            symbol: "NEW.US",
            cap: 0.1,
            lot: 1,
            price: 10,
          }),
        ],
        plan: expect.objectContaining({
          targets: expect.objectContaining({ "US:NEW": 0.07 }),
        }),
      }),
    ),
  );
  expect(initial.plan.targets).toEqual({ A: 0.6, B: 0.4 });
});

it("distinguishes amounts, contracts and order states from timestamps and model thresholds", async () => {
  await i18n.changeLanguage("zh-CN");
  render(
    <>
      <Ledger
        scope="futures"
        rows={[
          {
            quantity: 1,
            margin: 10000,
            spread: 50,
            trades: [{ action: "open" }],
          },
        ]}
        columns="quantity margin spread trades"
      />
      <Ledger
        scope="income"
        rows={[{ received: 60, through: "2026-12-28", before_pay_date: true }]}
        columns="received through before_pay_date"
      />
      <Ledger scope="transfers" rows={[{ received: 12, status: "partial" }]} columns="received status" />
      <Ledger scope="package" rows={[{ status: "filled" }]} columns="status" />
      <Ledger rows={[{ plan: "alternative" }]} columns="plan" />
    </>,
  );
  for (const expected of [
    "手数",
    "占用保证金",
    "换月点差（点）",
    "50",
    "到账金额",
    "日历截止日",
    "早于支付日到账，需核对",
    "到账数量",
    "部分到账",
    "全部腿已成交",
    "可行替代方案",
  ])
    expect(screen.getByText(expected)).toBeInTheDocument();
  expect(screen.getByText(/开仓/)).toBeInTheDocument();
  expect(screen.queryByText(/5,000%|部分成交|接收时间/)).toBeNull();
});

it("uses the simulation revision for an archived Paper watch without changing paper research", async () => {
  await i18n.changeLanguage("zh-CN");
  render(<Inputs name="watch" value={{ paper: "note_abc_r1" }} change={() => {}} />);
  expect(screen.getByLabelText("模拟账户版本")).toHaveValue("note_abc_r1");
  expect(screen.queryByText("论文复现")).toBeNull();
  expect(i18n.t("casebook.paper")).toBe("论文复现");
});

it("rounds aggregate stress once and uses the original loss as the denominator", () => {
  render(
    <Ledger
      scope="plan"
      columns="stress delta loss_reduction_ratio"
      rows={[{ stress: -784.919 }, { stress: -16.25, delta: 1.41, loss_reduction_ratio: 1.41 / 17.66 }]}
    />,
  );
  for (const value of ["-784.92", "1.41", "7.98%"]) expect(screen.getByText(value)).toBeInTheDocument();
});

it("labels selected equity and drawdown hits in the chart scope", async () => {
  await i18n.changeLanguage("zh-CN");
  render(
    <Ledger
      scope="annotation"
      columns="status point hits adjustment"
      rows={[{ status: "suggest", point: { equity: 93 }, hits: ["2026-09-04"], adjustment: "raw" }]}
    />,
  );
  for (const text of ["建议标注", "触发日期", "未复权日线", "账户净值 93"])
    expect(screen.getByText(text)).toBeInTheDocument();
});

it("accepts only the selected local Paper book and pins the server fingerprint", async () => {
  const id = "paper-" + "b".repeat(64);
  vi.mocked(paperApi.list).mockResolvedValueOnce([
    { id: "p", label: "Mine", base_currency: "USD" },
  ] as Awaited<ReturnType<typeof paperApi.list>>);
  review.mockReset().mockResolvedValue({ ...response, paper_account: "p", snapshot_id: id });
  render(
    <MemoryRouter>
      <PortfolioReview snapshot={null} />
    </MemoryRouter>,
  );
  click("Try sample data");
  const pick = await screen.findByLabelText("Review a Paper account");
  await screen.findByText(/Paper · Mine/);
  fireEvent.change(pick, { target: { value: "p" } });
  expect(await screen.findByText(new RegExp(id))).toBeInTheDocument();
  expect(screen.getByText("Paper ↗")).toHaveAttribute("href", "/paper-trading?account=p");
  expect(review).toHaveBeenLastCalledWith({ paper_account: "p" });
});

it("changes exactly one Shadow rule against the pinned journal", async () => {
  const pin = { version: "v", journal_version: "hash", through: "2026-01-08" };
  review.mockReset().mockResolvedValue({
    shadow: {
      status: "replayed",
      first_gap_reduced: true,
      rows: [{ path: "scenario", date: "2026-01-08", cash: 101 }],
    },
  });
  render(
    <ShadowBranch
      account="shadow"
      comparison={
        { ...pin, first_divergence: { date: "2026-01-02", stage: "selection", decision: "r" } } as Comparison
      }
    />,
  );
  expect(screen.getByText(/2026-01-02/)).toHaveTextContent("Selection");
  fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "1" } });
  click("Replay one rule");
  expect(await screen.findByText("101")).toBeInTheDocument();
  expect(review).toHaveBeenCalledWith({
    shadow: { ...pin, account_id: "shadow", parameter: "hold", value: 1 },
  });
});

it("uses feature units for prediction contributions", async () => {
  await i18n.changeLanguage("zh-CN");
  render(<Ledger scope="feature" rows={[{ scale: 22, contribution: 0.4 }]} columns="scale contribution" />);
  expect(screen.getByText("特征标准差")).toBeInTheDocument();
  expect(screen.getByText("0.4")).toBeInTheDocument();
});

it("selects the currency of a delivery contract without implying dollar margin", async () => {
  await i18n.changeLanguage("zh-CN");
  const change = vi.fn();
  render(<Inputs name="futures" value={{ currency: "USD", continuous: "RB" }} change={change} />);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "CNY" } });
  expect(change).toHaveBeenCalledWith({ currency: "CNY", continuous: "RB" });
  expect(screen.getByLabelText("品种代码")).toHaveValue("RB");
});

it("keeps Form 4 quantities and rolling targets out of currency and order columns", async () => {
  await i18n.changeLanguage("zh-CN");
  render(<>
    <Ledger scope="ownership" rows={[{ sells: 96735, buys: 0 }]} columns="buys sells" />
    <Ledger scope="rolling" rows={[{ status: "failed", target: .3, allowed: .05, reason: "missing_training_data" }]}
      columns="target allowed status reason" />
    <Ledger scope="relations" rows={[{ active: null, issue: "unknown_validity" }]} columns="active issue" />
  </>);
  for (const text of ["买入股数", "卖出股数", "96,735", "重训失败", "到期标签不足", "30%", "5%", "有效期未知"])
    expect(screen.getByText(text)).toBeVisible();
});

it("switches an ETF from a single sector to dated weighted evidence without duplicating it", async () => {
  await i18n.changeLanguage("en");
  const update = vi.fn();
  const value = { weights: { "US:AAA": .5, CASH: .5 }, sectors: { "US:AAA": "Tech" } };
  const view = render(<Inputs name="active_risk" value={value} change={update} />);
  click(/US:AAA · Sector weights/);
  const next = update.mock.calls[0][0];
  expect(next.sectors).toEqual({});
  expect(next.sector_weights["US:AAA"]).toMatchObject({ cash: 0, unknown: 0, kind: "equity_etf" });
  view.rerender(<Inputs name="active_risk" value={next} change={update} />);
  expect(screen.getByLabelText("Cash inside instrument")).toBeVisible();
  expect(screen.queryByText(/CASH · Sector weights/)).toBeNull();
  click("+ Sector weights");
  expect(update.mock.calls[1][0].sector_weights["US:AAA"].weights).toEqual({ "": null });
});

it("switches one dated cash plan to multiple securities without cloning receipts", async () => {
  await i18n.changeLanguage("en");
  const update = vi.fn();
  const periods = [{ day: "2026-12-28", receipt: "credit", amount_usd: 1000 }];
  const props = { name: "flows", change: update, listings: ["US:A", "US:B", "CASH"] };
  const view = render(<Inputs {...props} value={[{ listing: "US:A", periods }]} />);
  fireEvent.click(screen.getByLabelText("Share account cash"));
  view.rerender(<Inputs {...props} value={update.mock.calls[0][0]} />);
  expect(screen.getByLabelText("US:A")).toBeChecked();
  expect(screen.queryByLabelText("CASH")).toBeNull();
  fireEvent.click(screen.getByLabelText("US:B"));
  expect(update.mock.calls[1][0]).toEqual([{ listings: ["US:A", "US:B"], periods }]);
});

it("keeps lot selection ordered, including when names are entered in Chinese", async () => {
  await i18n.changeLanguage("zh-CN");
  const update = vi.fn();
  render(<Inputs name="lot_priority" value={[]} change={update} />);
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "L2， L1" } });
  expect(update).toHaveBeenCalledWith(["L2", "L1"]);
});

it("opens a stand-alone close check in prices and shows the server's display precision", async () => {
  await demo();
  const close_check = {symbol:"SPY.US", day:"2026-12-24", currency:"USD", sources:["sina","yfinance"]};
  review.mockResolvedValue({ quotes: { difference: 0, rows: [
    { source:"sina", price:740.23, display_price:740.23 },
    { source:"yfinance", price:740.22998046875, display_price:740.23 },
  ] } });
  fireEvent.change(screen.getByLabelText(i18n.t("casebook.import")), {
    target: { files:[{ text:async () => JSON.stringify({close_check}) }] },
  });
  await waitFor(() => expect(screen.getByRole("button",{ name:"Check prices" })).toHaveAttribute("aria-pressed", "true"));
  click(i18n.t("portfolioReview.run"));
  expect(await screen.findAllByText("740.23")).toHaveLength(2);
  expect(review).toHaveBeenLastCalledWith({close_check});
});

it("previews a model card and recomputes only its read-only request", async () => {
  await demo();
  review.mockClear();
  const close_check = {symbol:"SPY.US", day:"2026-12-24", currency:"USD", sources:["yfinance","sina"]};
  const card = {generated_by_tool:"portfolio_summary", mode:"read_only", request:{review:{close_check}},
    response:{quotes:{rows:[{source:"spoofed quote"}]}}};
  fireEvent.change(screen.getByLabelText(i18n.t("casebook.import")), {
    target:{files:[{text: async () => JSON.stringify(card)}]},
  });
  await waitFor(() => expect(screen.getByRole("button",{ name:"Check prices" })).toHaveAttribute("aria-pressed", "true"));
  expect(screen.queryByText("spoofed quote")).toBeNull();
  expect(review).not.toHaveBeenCalled();
  review.mockResolvedValue({quotes:{rows:[]}});
  click(i18n.t("portfolioReview.run"));
  expect(review).toHaveBeenCalledWith({close_check});
});

it("pins the model export to its Paper account and original snapshot", async () => {
  await demo();
  review.mockClear();
  const snapshot_id = "paper-" + "a".repeat(64);
  const payload = {paper_account:"p", plan:initial.plan};
  const upload = (file:object) => fireEvent.change(screen.getByLabelText(i18n.t("casebook.import")), {
    target:{files:[{text: async () => JSON.stringify(file)}]},
  });
  const _meta = {snapshot_id,paper_account:"p"};
  upload({_meta,review:{...payload, paper_account:"q"}});
  expect(await screen.findByText(/Error: /)).toBeVisible();
  upload({_meta,review:payload});
  await waitFor(() => expect(screen.queryByText(/Error: /)).toBeNull());
  expect(review).not.toHaveBeenCalled();
  review.mockResolvedValue({...response,paper_account:"p",snapshot_id});
  click(i18n.t("portfolioReview.run"));
  expect(review).toHaveBeenCalledWith({...payload,snapshot_id});
});

it("uses session and abnormal return labels only for event studies", async () => {
  await i18n.changeLanguage("zh-CN");
  render(<Ledger scope="reaction" columns="partial car" rows={[{partial:true,car:-0.02758}]} />);
  expect(screen.getByText("盘中披露或收到")).toBeVisible();
  expect(screen.getByText(/-2.758?%/)).toBeVisible();
});

it("keeps point-in-time estimates, exits and ambiguous triggers scoped", async () => {
  await i18n.changeLanguage("zh-CN");
  render(<>
    <Ledger scope="pointPanel" columns="estimate exit_return" rows={[{estimate:95,exit_return:-0.002725}]} />
    <Ledger scope="simulation" columns="trigger" rows={[{trigger:"ambiguous_bar"}]} />
  </>);
  expect(screen.getByText("当时一致预期")).toBeVisible();
  expect(screen.getByText("-0.2725%")).toBeVisible();
  expect(screen.getByText("同柱触发顺序未知")).toBeVisible();
});

it("keeps requested and alternative cash schedules separate", async () => {
  const flows = {target_source:"requested_targets",target_weights:{"US:ABC":0.42},rows:[{plan:"staged",nav:12456.22,listings:["US:ABC"]}]};
  const alternative = {flows:{target_source:"initial_alternative_weights",target_weights:{"US:ABC":0.39},rows:[{plan:"staged",nav:12461.28,listings:["US:ABC"]}]}};
  review.mockResolvedValue({...response, flows, alternative});
  await demo();
  click("Stress & costs");
  const requested = screen.getByRole("heading",{name:"Cash plan at requested targets"}).closest("section");
  const feasible = screen.getByRole("heading",{name:"Cash plan at initial feasible alternative weights"}).closest("section");
  expect(requested).toHaveTextContent("42%");
  expect(requested).toHaveTextContent("12,456.22");
  expect(feasible).toHaveTextContent("39%");
  expect(feasible).toHaveTextContent("12,461.28");
});

it("identifies observed account access independently of trading sessions", async () => {
  await i18n.changeLanguage("zh-CN");
  render(<Ledger scope="capabilities" columns="broker environment observed reason" rows={[
    {broker:"local_paper",environment:"paper",observed:[],reason:"unverified"},
  ]}/>);
  expect(screen.getByText("本地模拟账本")).toBeVisible();
  expect(screen.getByText("已观测能力")).toBeVisible();
  expect(screen.getByText("权限未核实")).toBeVisible();
});

it("never treats annotated settlement results as input, and refuses competing business fields", async () => {
  await demo();
  review.mockClear();
  const payload = {options:[{contract:"AAPL261228C00345000",shares:100,contracts:-1}]};
  const file = {review:payload,description:"scenario",assumptions:{units:100},notes:{correction:"date only"},
    "engine_results_2026-12-27":{status:"fake_result"}};
  const upload = (body:object) => fireEvent.change(screen.getByLabelText(i18n.t("casebook.import")), {
    target:{files:[{text:async () => JSON.stringify(body)}]},
  });
  upload({...file,plan:initial.plan});
  expect(await screen.findByText(/Error: /)).toBeVisible();
  upload(file);
  await waitFor(() => expect(screen.queryByText(/Error: /)).toBeNull());
  expect(review).not.toHaveBeenCalled();
  expect(screen.queryByText("fake_result")).toBeNull();
  click(i18n.t("portfolioReview.run"));
  expect(review).toHaveBeenCalledWith(payload);
});

it("labels execution stages and field differences independently of disclosures and rebalances", async () => {
  await i18n.changeLanguage("zh-CN");
  render(<Ledger scope="execution" columns="key stage status differences"
    rows={[{ key: "v1", stage: "fill", status: "filled", differences: ["quantity"] }]} />);
  for (const label of ["事件标识", "阶段", "成交", "全部成交", "差异字段", "数量"])
    expect(screen.getByText(label)).toBeVisible();
  await i18n.changeLanguage("en");
});

it("describes the first changed ledger field in a model comparison", async () => {
  await i18n.changeLanguage("zh-CN");
  render(<Ledger scope="divergence" columns="stage changes actual" rows={[
    { stage:"fee", changes:["fee","cash","nav"],
      actual:{ fills:[["AAPL.US",106,235.42]], gross:-24954.52, inputs:"abc123", limits:"decision" } },
  ]} />);
  expect(screen.getByText("阶段")).toBeVisible();
  expect(screen.getByText(/成交记录 AAPL.US/)).toHaveTextContent("输入指纹 abc123");
  expect(screen.getByText(/扣费前交易现金流/)).toHaveTextContent("风控状态 已形成决策");
  await i18n.changeLanguage("en");
});

it("walks saved basket fills to the journal without borrowing a broker snapshot", async () => {
  const basket = { idea: "idea_1", revision: "note_a_r1" };
  const basket_evidence = { basket, project: "prj_1", traded_symbols: ["MSFT.US"], panel: "note_b_r1",
    rules: ["note_c_r1", "note_d_r1"], original_orders: 2, original_fills: 2 };
  review.mockReset().mockResolvedValueOnce({ execution: { basket_evidence } }).mockResolvedValueOnce({ journal: { basket_evidence } });
  const old = window.location.href;
  try {
    history.replaceState({}, "", "/portfolio?idea=idea_1&execution=basket&revision=note_a_r1");
    render(<MemoryRouter><PortfolioReview snapshot={{ snapshot_id: "broker", accounts: [] } as never} /></MemoryRouter>);
    click("Calculate");
    fireEvent.click(await screen.findByRole("button", { name: /· MSFT.US/ }));
    expect(review.mock.calls[0][0]).toEqual({ execution: { basket } });
    click("Calculate");
    await waitFor(() => expect(review).toHaveBeenCalledTimes(2));
    expect(review.mock.calls[1][0]).toEqual({ journal: { basket, currency: "USD", symbol: "MSFT.US", source: "project_basket" } });
    for (const pin of ["note_a_r1","note_b_r1","note_c_r1","note_d_r1"])
      expect((await screen.findByRole("link", { name: new RegExp(pin) })).getAttribute("href")).toBe("/projects/prj_1?idea=idea_1&revision=" + pin);
  } finally {
    history.replaceState({}, "", old);
  }
});

it.each(["quote_source", "quote_at", "nav_at"])("allows an unknown fund %s to be entered and cleared as text", (name) => {
  const change = vi.fn();
  const view = render(<Inputs parent="funds" name={name} value={null} change={change} />);
  const text = name === "quote_source" ? "Official close" : "2026-12-24T13:00:00-05:00";
  fireEvent.change(screen.getByRole("textbox"), {target:{value:text}});
  expect(change).toHaveBeenCalledWith(text);
  view.rerender(<Inputs parent="funds" name={name} value={text} change={change} />);
  fireEvent.change(screen.getByRole("textbox"), {target:{value:""}});
  expect(change).toHaveBeenLastCalledWith(null);
});

it("labels FX as included in equity P&L and distinguishes estimated margin", async () => {
  await i18n.changeLanguage("zh-CN");
  render(
    <Ledger
      scope="joint"
      rows={[{ equity: -3306, equity_fx_included: -82, options: 105, margin: 0 }]}
      columns="equity equity_fx_included options margin"
    />,
  );
  for (const expected of ["股票损益（美元）", "其中：股价变动后的汇率影响（美元）", "期权损益（美元）", "期权保证金估算"])
    expect(screen.getByText(expected)).toBeInTheDocument();
});

it("rechecks an annotated read-only Paper input and rejects an account change or unsupported mode", async () => {
  await demo();
  review.mockClear();
  const snapshot_id = "paper-" + "a".repeat(64);
  const payload = { mode: "read_only", paper_account: "p", snapshot_id, candidates: [{ id: "HK:700", symbol: "00700.HK" }] };
  const upload = (file: object) => fireEvent.change(screen.getByLabelText(i18n.t("casebook.import")), {
    target: { files: [{ text: async () => JSON.stringify(file) }] },
  });
  review.mockResolvedValue({ ...response, paper_account: "p", snapshot_id });
  upload({ ...payload, mode: "trade" });
  expect(await screen.findByText(/Error: /)).toBeVisible();
  expect(review).not.toHaveBeenCalled();
  upload(payload);
  await waitFor(() => expect(review).toHaveBeenCalledWith(payload));
  upload({ ...payload, paper_account: "q" });
  expect(await screen.findByText(/Error: /)).toBeVisible();
  expect(review).toHaveBeenCalledTimes(1);
});

it("links only the official historical notice, leaving uncertainty outside the URL", () => {
  const source = "https://nasdaqtrader.com/TraderNews.aspx?id=ECA2023-588";
  render(<Ledger panelSources columns="source" rows={[
    {source:source + " [exact release unknown]"},
    {source:source.replace(".com/", ".com.example/")},
    {source:"https://www.sec.gov.evil.test/Archives/edgar/data/123/000000000000000000/report.htm"},
  ]} />);
  expect(screen.getAllByRole("link")).toHaveLength(1);
  expect(screen.getByRole("link")).toHaveAttribute("href", source);
  expect(screen.getByText(/exact release unknown/)).toBeInTheDocument();
});
