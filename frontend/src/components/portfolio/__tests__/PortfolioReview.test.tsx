import { MemoryRouter } from "react-router";
import { paperApi, type Comparison } from "@/lib/api";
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
it("labels selected equity and drawdown hits in the chart scope", async () => {
  await i18n.changeLanguage("zh-CN");
  await vi.waitFor(() => expect(i18n.hasResourceBundle("zh-CN", "translation")).toBe(true));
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

it("uses feature units for prediction contributions", async () => {
  await i18n.changeLanguage("zh-CN");
  await vi.waitFor(() => expect(i18n.hasResourceBundle("zh-CN", "translation")).toBe(true));
  render(<Ledger scope="feature" rows={[{ scale: 22, contribution: 0.4 }]} columns="scale contribution" />);
  expect(screen.getByText("特征标准差")).toBeInTheDocument();
  expect(screen.getByText("0.4")).toBeInTheDocument();
});

it("keeps Form 4 quantities and rolling targets out of currency and order columns", async () => {
  await i18n.changeLanguage("zh-CN");
  await vi.waitFor(() => expect(i18n.hasResourceBundle("zh-CN", "translation")).toBe(true));
  render(<>
    <Ledger scope="ownership" rows={[{ sells: 96735, buys: 0 }]} columns="buys sells" />
    <Ledger scope="rolling" rows={[{ status: "failed", target: .3, allowed: .05, reason: "missing_training_data" }]}
      columns="target allowed status reason" />
    <Ledger scope="relations" rows={[{ active: null, issue: "unknown_validity" }]} columns="active issue" />
  </>);
  for (const text of ["买入股数", "卖出股数", "96,735", "重训失败", "到期标签不足", "30%", "5%", "有效期未知"])
    expect(screen.getByText(text)).toBeVisible();
});

it("keeps lot selection ordered, including when names are entered in Chinese", async () => {
  await i18n.changeLanguage("zh-CN");
  await vi.waitFor(() => expect(i18n.hasResourceBundle("zh-CN", "translation")).toBe(true));
  const update = vi.fn();
  render(<Inputs name="lot_priority" value={[]} change={update} />);
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "L2， L1" } });
  expect(update).toHaveBeenCalledWith(["L2", "L1"]);
});

it("uses session and abnormal return labels only for event studies", async () => {
  await i18n.changeLanguage("zh-CN");
  await vi.waitFor(() => expect(i18n.hasResourceBundle("zh-CN", "translation")).toBe(true));
  render(<Ledger scope="reaction" columns="partial car" rows={[{partial:true,car:-0.02758}]} />);
  expect(screen.getByText("盘中披露或收到")).toBeVisible();
  expect(screen.getByText(/-2.758?%/)).toBeVisible();
});

it("labels execution stages and field differences independently of disclosures and rebalances", async () => {
  await i18n.changeLanguage("zh-CN");
  await vi.waitFor(() => expect(i18n.hasResourceBundle("zh-CN", "translation")).toBe(true));
  render(<Ledger scope="execution" columns="key stage status differences"
    rows={[{ key: "v1", stage: "fill", status: "filled", differences: ["quantity"] }]} />);
  for (const label of ["事件标识", "阶段", "成交", "全部成交", "差异字段", "数量"])
    expect(screen.getByText(label)).toBeVisible();
  await i18n.changeLanguage("en");
});

it("describes the first changed ledger field in a model comparison", async () => {
  await i18n.changeLanguage("zh-CN");
  await vi.waitFor(() => expect(i18n.hasResourceBundle("zh-CN", "translation")).toBe(true));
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
