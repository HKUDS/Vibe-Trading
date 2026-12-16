import { fireEvent, render, screen } from "@testing-library/react";
import i18n from "@/i18n";
import { shadowFigure } from "@/lib/shadowComparison";
import { AccountComparison } from "../AccountComparison";

const read = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ request: read }));

it("expands only a confirmed account and preserves the sign of net currency weights", async () => {
  await i18n.changeLanguage("en");
  read.mockResolvedValue({ paper_status: "ok", accounts: [
    { label: "Alpha", environment: "live", status: "ok", currency: "USD", nav: 100, cash: 0, exposure: 1,
      risk: { gross: 1.4, long: 1.2, short: .2, hhi: .7551, largest: "700.HK", largest_weight: 1.2,
        currency_net: { HKD: 1.2, USD: -.2 } } },
    { label: "Legacy", environment: "paper", status: "ok", currency: "HKD", nav: 1000, cash: 300, exposure: .7, risk: null },
  ] });
  render(<AccountComparison snapshotId="same-day" />);
  const button = await screen.findByRole("button", { name: /Alpha.*140%/ });
  expect(screen.getAllByRole("button")).toHaveLength(1);
  fireEvent.click(button);
  expect(screen.getByText("USD · -20%")).toBeInTheDocument();
  expect(screen.getByText("700.HK · 120%")).toBeInTheDocument();
  expect(screen.getByText("0.7551")).toBeInTheDocument();
  fireEvent.click(button);
  expect(screen.queryByText("USD · -20%")).not.toBeInTheDocument();
});

it("compares matched shadow closes without treating a cash-flow break as zero", async () => {
  const row = { environment: "shadow", status: "ok", currency: "USD", nav: 1000, cash: 200, exposure: 0.8 };
  read.mockResolvedValue({ paper_status: "ok", accounts: [
    { ...row, label: "Current", paper_id: "a", comparison: { opening_basis: "journal", anchor: "2026-01-02", through: "2026-01-05",
      executions: { same_units: 9, different_sides: 3, different_units: 4, real_only: 1, paper_only: 0 },
      latest_gap: { executions: { same_units: 0, different_sides: 1, different_units: 0, real_only: 0, paper_only: 0 },
        execution_coverage: { real: { gross: 100, matched: 0, ratio: 0 }, paper: { gross: 0, matched: 0, ratio: null }, buy_effect: null, sell_effect: null },
        dividends: { earned: 0, journal: 0, paid: 2, outstanding: 0 },
        opening_gap: 31, change: -4, gap: 27, position_change: -5, fees_saved: 1,
        unmatched_cash: 0, dividend_effect: 0, fractional_cash: 0, price_effect: null, matched_sides: 0, unexplained: 0 },
      real: .043, paper: .07, difference_pp: 2.7, attribution: { gap: 27, fees_saved: 8, unexplained: 1, price_effect: 0, currency: "USD", matched_sides: 9,
        execution_coverage: { real: { gross: 400, matched: 100, ratio: .25 }, paper: { gross: 200, matched: 100, ratio: .5 }, buy_effect: 7, sell_effect: -7 },
        dividends: { earned: 2, journal: 0, paid: 2, outstanding: 0 },
        unmatched_cash: -10, closing_positions: 25, dividend_effect: 2, fractional_cash: 1 } } },
    { ...row, label: "Mismatch", paper_id: "d", comparison: { anchor: "2026-01-02", reason: "ledger_evidence_break",
      evidence_break: { date: "2026-01-07", check: "transfer" }, through: null } },
    { ...row, label: "Decision", paper_id: "e", comparison: { anchor: "2026-01-02", reason: "ledger_evidence_break",
      evidence_break: { date: "2026-01-08", check: "decision" }, through: null } },
    { ...row, label: "Incomplete", paper_id: "c", comparison: { anchor: "2026-01-02", reason: "ledger_evidence_break", through: null } },
    { ...row, label: "Late", paper_id: "b", comparison: { anchor: "2026-01-02", reason: "cashflow_break", through: null } },
  ] });
  render(<AccountComparison />);
  expect(await screen.findByText(i18n.t("portfolio.comparison.flowBreak"))).toBeInTheDocument();
  expect(screen.getByText(i18n.t("paper.openingJournal"), { exact: false })).toBeVisible();
  expect(screen.getAllByText(i18n.t("paper.openingUnknown"), { exact: false })).toHaveLength(4);
  expect(screen.getByText(i18n.t("portfolio.comparison.ledgerBreak"))).toBeVisible();
  expect(screen.getByText(i18n.t("portfolio.comparison.transferCheck", { date: "2026-01-07" }))).toBeVisible();
  expect(screen.getByText(i18n.t("portfolio.comparison.decisionCheck", { date: "2026-01-08" }))).toBeVisible();
  expect(screen.getByText(i18n.t("portfolio.comparison.different_sides")).nextElementSibling).toHaveTextContent("3");
  expect(screen.getByText(i18n.t("paper.priceEffect", { groups: 9 })).nextElementSibling).toHaveTextContent(/^0\.00 USD$/);
  expect(screen.getByText("+27.00 USD")).toBeVisible();
  expect(screen.getByText(i18n.t("paper.unmatchedCash")).nextElementSibling).toHaveTextContent("-10.00 USD");
  expect(screen.getByText(i18n.t("paper.dividendEffect")).nextElementSibling).toHaveTextContent("+2.00 USD");
  expect(screen.getByText("4.3%")).toBeInTheDocument();
  expect(screen.getByText("2.7")).toBeInTheDocument();
  expect(screen.getAllByText(i18n.t("paper.gap"))).toHaveLength(1);
  fireEvent.click(screen.getByText(i18n.t("paper.executionCoverage")));
  expect(screen.getByText("100.00 / 400.00 USD · 25%")).toBeVisible();
  expect(screen.getByText("100.00 / 200.00 USD · 50%")).toBeVisible();
  expect(screen.getByText("+7.00 USD")).toBeVisible();
  expect(screen.getByText("-7.00 USD")).toBeVisible();
  fireEvent.click(screen.getByText(i18n.t("paper.dividendDetails")));
  expect(screen.getByText(i18n.t("paper.dividendEarned")).nextElementSibling).toHaveTextContent("+2.00 USD");
  const picker = screen.getByLabelText(i18n.t("paper.sessionGap"));
  fireEvent.change(picker, { target: { value: "2026-01-05" } });
  expect(screen.getByText("-4.00 USD")).toBeVisible();
  expect(screen.getByText("0.00 / 100.00 USD · 0%")).toBeVisible();
  expect(screen.queryByText("-7.00 USD")).toBeNull();
  expect(screen.getByText(i18n.t("paper.dividendEarned")).nextElementSibling).toHaveTextContent("0.00 USD");
  expect(screen.getByText(i18n.t("paper.dividendPaid")).nextElementSibling).toHaveTextContent("+2.00 USD");
  expect(screen.getByText(i18n.t("paper.openingGap")).nextElementSibling).toHaveTextContent("+31.00 USD");
  expect(screen.getByText(i18n.t("paper.sessionPositions")).nextElementSibling).toHaveTextContent("-5.00 USD");
  expect(screen.getByText(i18n.t("portfolio.comparison.different_sides")).nextElementSibling).toHaveTextContent("1");
  expect(screen.getByText(i18n.t("paper.noPriceMatch"))).toBeVisible();
  fireEvent.change(picker, { target: { value: "" } });
  expect(screen.getByText(i18n.t("paper.closingPositions")).nextElementSibling).toHaveTextContent("+25.00 USD");
});

it("inspects balances without connecting gaps or counting transfers as returns", async () => {
  await i18n.changeLanguage("en");
  read.mockResolvedValue({ paper_status: "ok", accounts: [{
    label: "Cash", environment: "shadow", currency: "HKD", nav: 125, status: "ok",
    history: [{ at: "2026-01-02", nav: 100, cash: 78, cash_by_currency: { USD: 10 } }, { at: "2026-01-03", nav: null },
      { at: "2026-01-04", nav: 125, flow: 25 }],
  }] });
  render(<AccountComparison />);
  fireEvent.click(await screen.findByRole("button", { name: /Cash.*Asset history/ }));
  const slider = screen.getByRole("slider");
  expect(slider.getAttribute("aria-valuetext")).toMatch(/125.*Net transfers.*25/);
  expect(document.querySelector("path[vector-effect]")?.getAttribute("d")).not.toContain("L");
  fireEvent.change(slider, { target: { value: "1" } });
  expect(slider).toHaveAttribute("aria-valuetext", "2026-01-03 · —");
  fireEvent.change(slider, { target: { value: "0" } });
  expect(slider.getAttribute("aria-valuetext")).toMatch(/2026-01-02.*HKD.*100.*Cash.*HKD.*78.*USD.*10/);
});

it("keeps sub-basis-point comparisons distinct from zero and missing marks", () => {
  expect(shadowFigure(-0.00002456, "return", "en")).toBe("-0.00246%");
  expect(shadowFigure(-0.002456, "pp", "de")).toBe("-0,00246");
  expect(shadowFigure(-0, "return", "en")).toBe("0%");
  expect(shadowFigure(null, "pp", "en")).toBe("—");
});


it("labels injected balances even with a live connector profile", async () => {
  await i18n.changeLanguage("en");
  read.mockResolvedValue({ paper_status: "ok", accounts: [
    { label: "Preview", read_origin: "injected", environment: "live", status: "ok", currency: "USD", nav: 100 },
  ] });
  render(<AccountComparison />);
  expect(await screen.findByText("Test data")).toBeVisible();
  expect(screen.queryByText(i18n.t("portfolio.env.live"))).toBeNull();
});

it("separates cash at close from broker restrictions", async () => {
  await i18n.changeLanguage("en");
  read.mockResolvedValue({ paper_status: "ok", accounts: [
    { label: "Trial", environment: "paper", currency: "HKD", nav: 1560, cash: 1560,
      cash_breakdown: { basis: "ledger", rate_date: "2026-01-05", legs: [
        { currency: "USD", amount: 100, rate: 7.8, value: 780, reserved_fx: 20 },
        { currency: "HKD", amount: 780, rate: 1, value: 780, reserved_fx: 0 }] } },
    { label: "Broker", environment: "live", currency: "USD", cash: 100,
      cash_breakdown: { basis: "reported", legs: [{ currency: "USD", amount: 100, rate: 1, value: 100 }],
        disclosures: [{ reporting_currency: "USD", currency: "HKD", available_cash: -500, frozen_cash: 0 }] } },
  ] });
  render(<AccountComparison />);
  fireEvent.click(await screen.findByRole("button", { name: /Trial.*Cash/ }));
  expect(screen.getByText(/USD.*100.*7.8.*HKD.*780/)).toBeVisible();
  expect(screen.getByText(/Reserved for FX/)).toHaveTextContent(/USD.*20/);
  fireEvent.click(screen.getByRole("button", { name: /Broker.*Cash/ }));
  expect(screen.queryByText(/Reserved for FX/)).toBeNull();
  expect(screen.getByText("Available")).toHaveTextContent(/-HKD.*500/);
  expect(screen.getByText("Withdrawable")).toHaveTextContent("—");
});

it("charts holdings separately from NAV when cash is unknown", async () => {
  await i18n.changeLanguage("en");
  read.mockResolvedValue({ paper_status: "ok", accounts: [
    { label: "Toss", environment: "live", status: "ok", currency: "USD", valuation_basis: "holdings_only",
      invested: 6785, nav: null, cash: null, exposure: null, risk: null,
      history: [{ at: "2026-01-02", nav: null, invested: 0 }, { at: "2026-01-05", nav: null, invested: 6785 }] },
  ] });
  render(<AccountComparison />);
  const button = await screen.findByRole("button", { name: /Toss.*Value.*6,785/ });
  expect(button.closest("tr")?.cells[2]).toHaveTextContent("—");
  fireEvent.click(button);
  expect(screen.getByRole("slider")).toBeVisible();
});

it("uses the filtered subtotal even when marked positions have a different value", async () => {
  await i18n.changeLanguage("en");
  read.mockResolvedValue({ paper_status: "ok", accounts: [
    { label: "Stocks", environment: "live", status: "ok", currency: "USD", valuation_basis: "cash_excluded",
      invested: 900, included_value: 800, nav: null, cash: null, exposure: null, risk: null,
      history: [{ at: "2026-01-02", nav: null, included_value: 700 }, { at: "2026-01-05", nav: null, included_value: 800 }] },
  ] });
  render(<AccountComparison />);
  const button = await screen.findByRole("button", { name: /Stocks.*excluding cash.*800/ });
  expect(button.closest("tr")?.cells[2]).toHaveTextContent("—");
  fireEvent.click(button);
  expect(screen.getByRole("slider")).toBeVisible();
  expect(screen.queryByText(/900\.00/)).toBeNull();
});

it("shows opposite positions across brokers without hiding offsetting exposure", async () => {
  await i18n.changeLanguage("en");
  read.mockResolvedValue({ paper_status: "ok", accounts: [
    { label: "East", environment: "live", currency: "USD", nav: 100, status: "ok" },
    { label: "West", environment: "live", currency: "USD", nav: 100, status: "ok" },
  ], broker_risk: {
    status: "ok", account_count: 2, environment: "live", gross: .7, long: .5, short: .2, net: .3,
    hhi: 1, currency_net: { HKD: .3 },
    positions: [{ symbol: "0700.HK", currency: "HKD", accounts: 2, gross: .7, long: .5, short: .2, net: .3 }],
  } });
  render(<AccountComparison />);
  fireEvent.click(await screen.findByText(/Broker exposure across accounts/));
  expect(screen.getByText("0700.HK · HKD")).toBeVisible();
  expect(screen.getByText("HKD 30%")).toBeVisible();
  expect(screen.getAllByText("50% / 20%")).toHaveLength(2);
});

it("dates pending captures and identifies invalid closes without carrying prior cash forward", async () => {
  await i18n.changeLanguage("en");
  read.mockResolvedValue({ paper_status: "ok", accounts: [{
    label: "Local", paper_id: "test", environment: "paper", currency: "USD", status: "pending",
    as_of: "2026-12-08", nav: null, history: [
      { at: "2026-12-04", nav: 100 }, { at: "2026-12-07", nav: null, invalid: true },
      { at: "2026-12-08", nav: null },
    ],
  }] });
  render(<AccountComparison />);
  expect((await screen.findByText("No confirmed close")).parentElement).toHaveTextContent("2026-12-08");
  fireEvent.click(screen.getByRole("button", { name: /Local.*Asset history/ }));
  const slider = screen.getByRole("slider");
  expect(slider).toHaveAttribute("aria-valuetext", "2026-12-08 · —");
  fireEvent.change(slider, { target: { value: "1" } });
  expect(slider).toHaveAttribute("aria-valuetext", "2026-12-07 · Check the closing balance");
});

it("shows posted Shadow transfers even before the first chartable close", async () => {
  await i18n.changeLanguage("en");
  const pending = { environment: "shadow", status: "pending", currency: "USD", nav: null,
    cash: null, exposure: null, risk: null, as_of: "2026-12-08" };
  read.mockResolvedValue({ paper_status: "ok", accounts: [
    { ...pending, label: "First", paper_id: "one", history: [{ at: "2026-12-08", nav: null, flow: -40 }] },
    { ...pending, label: "Later", paper_id: "two", history: [
      { at: "2026-12-07", nav: 100 }, { at: "2026-12-08", nav: null, flow: 25 },
    ] },
  ] });
  render(<AccountComparison />);
  const first = await screen.findByRole("row", { name: /First/ });
  expect(first).toHaveTextContent(/2026-12-08.*Net transfers.*-USD.*40/);
  expect(screen.queryByRole("button", { name: /First.*Asset history/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Later.*Asset history/ }));
  expect(screen.getByRole("slider").getAttribute("aria-valuetext")).toMatch(/2026-12-08 · — · Net transfers.*25/);
});

it("separates unpaid dividends from cash and shows only the selected close's frozen rates", async () => {
  await i18n.changeLanguage("en");
  const unpaid = { total: 10, rate_date: "2026-01-05", legs: [
    { currency: "HKD", amount: 78, rate: 1 / 7.8, value: 10 },
  ] };
  read.mockResolvedValue({ paper_status: "ok", accounts: [{
    label: "Trial", environment: "paper", currency: "USD", nav: 110, status: "ok", cash: 100,
    dividend_receivable: unpaid, history: [
      { at: "2026-01-06", nav: 100 }, { at: "2026-01-07", nav: 110, dividend_receivable: unpaid },
    ],
  }] });
  render(<AccountComparison />);
  const label = /Still due at close/;
  fireEvent.click(await screen.findByText(label));
  expect(screen.getByText(/HKD.*78.*×.*USD.*10/)).toBeVisible();
  expect(screen.getByText("2026-01-05")).toBeVisible();
  expect(screen.getByText(/USD.*100.00/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /Trial.*Asset history/ }));
  const slider = screen.getByRole("slider");
  fireEvent.change(slider, { target: { value: "0" } });
  expect(screen.queryByText(label)).toBeNull();
  fireEvent.change(slider, { target: { value: "1" } });
  expect(screen.getByText(label)).toHaveTextContent(/USD.*10.00/);
});

it("separates terminal symbols and avoids implying USD currency exposure", async () => {
  await i18n.changeLanguage("en");
  read.mockResolvedValue({ paper_status: "ok", accounts: [
    { label: "East", environment: "live", currency: "USD", nav: 100, status: "ok" },
    { label: "West", environment: "live", currency: "USD", nav: 100, status: "ok" },
  ], broker_risk: {
    status: "ok", environment: "live", account_count: 2, gross: 1, long: .5, short: .5, net: 0,
    hhi: .5, currency_net: {}, currency_excludes_contracts: true,
    positions: [1, 2].map(n => ({ symbol: "EURUSDm", currency: "USD", accounts: 1,
      contract_scope: "MT5 · account_" + n, long: n === 1 ? .5 : 0, short: n === 2 ? .5 : 0,
      gross: .5, net: n === 1 ? .5 : -.5 })),
  } });
  render(<AccountComparison />);
  fireEvent.click(await screen.findByText(/Broker exposure across accounts/));
  expect(screen.getByText(/Currency totals exclude contracts/)).toBeVisible();
  expect(screen.queryByText(/Net by currency/)).toBeNull();
  expect(screen.getByText("MT5 · account_1")).toBeVisible();
  expect(screen.getByText("MT5 · account_2")).toBeVisible();
  expect(screen.getByText("-50%")).toBeVisible();
});

it("explains an FX gap while keeping the previous balance and Paper close accessible", async () => {
  await i18n.changeLanguage("en");
  read.mockResolvedValue({ paper_status: "ok", accounts: [
    { label: "Broker", environment: "live", currency: "USD", status: "error", failure_kind: "stale_fx",
      as_of: "2026-01-06", nav: null, cash: null, exposure: null,
      history: [{ at: "2026-01-05", nav: 100 }, { at: "2026-01-06", nav: null }] },
    { label: "Local", environment: "paper", currency: "USD", status: "ok", nav: 765, cash: 0, exposure: 1 },
  ] });
  render(<AccountComparison snapshotId="gap" />);
  expect(await screen.findByText(i18n.t("portfolio.history.fxGap"))).toBeInTheDocument();
  expect(screen.getByText("Local").closest("tr")).toHaveTextContent("765");
  expect(screen.getByRole("button", { name: /Broker.*—/ })).toBeInTheDocument();
  expect(screen.queryByText(i18n.t("portfolio.accounts.failed"))).not.toBeInTheDocument();
});
