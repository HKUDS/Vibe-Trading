import "@/tests/isolateAnalysisState";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { AlphaZoo } from "../AlphaZoo";
const mock = vi.hoisted(() => ({ strategy: vi.fn(), job: vi.fn(), submit: vi.fn(), list: vi.fn(), detail: vi.fn(), readiness: vi.fn(), setFormError: vi.fn() }));
vi.mock("@/hooks/useAlphaJob", () => ({ useAlphaJob: mock.job }));
vi.mock("@/hooks/useChartLifecycle", () => ({ useChartLifecycle: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: { createAlphaStrategy: mock.strategy, getAlphaReadiness: mock.readiness, listAlphas: mock.list, getAlpha: mock.detail } }));
const READINESS = { universes: { csi300: { ready: false, reason: "tushare_token_missing", metadata_tag: "equity_cn" }, sp500: { ready: true, reason: "public_data", metadata_tag: "equity_us" }, nifty100: { ready: true, reason: "public_data", metadata_tag: "equity_in" }, hsi: { ready: true, reason: "public_data", metadata_tag: "equity_hk" }, "btc-usdt": { ready: false, reason: "single_asset", metadata_tag: "crypto" } }, zoo_counts: { alpha101: 101 } };
const SINGLE_ASSET = "BTC-USDT (Crypto) is one asset; cross-sectional IC needs a stock universe. Choose one of the stock universes.";
const COMPARE_DRAFT = "alpha-compare:alpha101_001, alpha101_002";
beforeEach(() => {
  vi.clearAllMocks();
  mock.readiness.mockResolvedValue(READINESS);
  mock.list.mockResolvedValue({ status: "ok", alphas: [], total: 0, returned: 0, truncated: false });
  mock.job.mockReturnValue({ status: "idle", jobId: null, progress: null, result: null, formError: null, busy: false, submit: mock.submit, reconnect: vi.fn(), setFormError: mock.setFormError });
});
const page = () => render(<MemoryRouter initialEntries={["/alpha-zoo/bench?zoo=alpha101&alpha_id=alpha101_001&universe=sp500"]}><AlphaZoo /></MemoryRouter>);
it("describes and submits only the selected factor", async () => {
  page();
  expect(screen.getByRole("heading", { name: "Evaluate this factor" })).toBeInTheDocument();
  expect(screen.getByText("Selected factor: alpha101_001. Only this factor will be evaluated.")).toBeInTheDocument();
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.submit).toHaveBeenCalledWith({ zoo: "alpha101", alpha_id: "alpha101_001", universe: "sp500", period: "2020-2025", top: 5 });
});
it("explains how to recover when all selected factors were skipped", async () => {
  mock.job.mockReturnValue({ ...mock.job(), status: "done", result: { alive: 0, reversed: 0, dead: 0, skipped: 1, n_alphas_tested: 0, top5_by_ir: [], dead_examples: [], by_theme: {} } });
  page();
  expect(screen.getByRole("alert")).toHaveTextContent("No factors could be evaluated. Try a longer history");
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
});

const renderAt = (path: string) => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/alpha-zoo" element={<AlphaZoo />} />
      <Route path="/runs/:runId" element={<p>Saved portfolio</p>} />
      <Route path="/alpha-zoo/bench" element={<AlphaZoo />} />
      <Route path="/alpha-zoo/compare" element={<AlphaZoo />} />
      <Route path="/alpha-zoo/:alphaId" element={<AlphaZoo />} />
    </Routes>
  </MemoryRouter>,
);

const optionValues = (select: HTMLElement) => [...select.querySelectorAll("option")].map((option) => option.value);

it("offers NIFTY 100 alongside existing benchmarks and submits the selected universe", async () => {
  renderAt("/alpha-zoo/bench");
  const universe = screen.getByLabelText("Universe");
  expect(universe).toHaveValue("csi300");
  expect(await screen.findByRole("option", { name: "BTC-USDT (Crypto)" })).toBeDisabled();
  expect(optionValues(universe)).toEqual(["csi300", "sp500", "nifty100", "hsi", "btc-usdt"]);
  fireEvent.change(universe, { target: { value: "nifty100" } });
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
  expect(screen.getByRole("option", { name: "NIFTY 100 (India)" })).toHaveValue("nifty100");
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.submit).toHaveBeenCalledWith({ zoo: "alpha101", universe: "nifty100", period: "2020-2025", top: 5 });
});

it("prefills NIFTY 100 links and retains the selected factor in the request", async () => {
  renderAt("/alpha-zoo/bench?zoo=alpha101&alpha_id=alpha101_001&universe=nifty100");
  expect(screen.getByLabelText("Universe")).toHaveValue("nifty100");
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.submit).toHaveBeenCalledWith({ zoo: "alpha101", alpha_id: "alpha101_001", universe: "nifty100", period: "2020-2025", top: 5 });
});

it("submits NIFTY 100 comparisons without changing existing comparison defaults", async () => {
  renderAt("/alpha-zoo/compare?ids=alpha101_001,alpha101_002");
  expect(screen.getByLabelText("Universe")).toHaveValue("csi300");
  await screen.findByRole("option", { name: "NIFTY 100 (India)" });
  fireEvent.change(screen.getByLabelText("Universe"), { target: { value: "nifty100" } });
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
  fireEvent.click(screen.getByRole("button", { name: "Compare" }));
  expect(mock.submit).toHaveBeenCalledWith({ alpha_ids: ["alpha101_001", "alpha101_002"], universe: "nifty100", period: "2020-2025", sort: "ir" });
});

it.each([
  [["equity_in"], "nifty100"],
  [["equity_hk"], "hsi"],
  [["equity_us"], "sp500"],
  [["equity_cn"], "csi300"],
  [["equity_us", "equity_in"], "sp500"],
  [["equity_cn", "equity_in"], "csi300"],
])("uses the appropriate browse shortcut for %j", async (universes, expected) => {
  mock.list.mockResolvedValue({ status: "ok", alphas: [{ id: "alpha101_001", zoo: "alpha101", theme: ["reversal"], universe: universes }], total: 1, returned: 1, truncated: false });
  renderAt("/alpha-zoo");
  fireEvent.click(await screen.findByRole("checkbox", { name: "Select alpha101_001 for compare" }));
  const link = screen.getByRole("link", { name: /Evaluate selected/ });
  expect(link).toHaveAttribute("href", `/alpha-zoo/bench?alpha_id=alpha101_001&zoo=alpha101&universe=${expected}`);
});

it.each([
  [["equity_in"], "nifty100"],
  [["equity_hk"], "hsi"],
  [["equity_us"], "sp500"],
  [["equity_cn"], "csi300"],
])("maps detail metadata %j to its benchmark panel", async (universes, expected) => {
  mock.detail.mockResolvedValue({ status: "ok", alpha: { id: "alpha101_001", zoo: "alpha101", meta: { universe: universes } }, source_code: "# synthetic detail fixture" });
  renderAt("/alpha-zoo/alpha101_001");
  fireEvent.click(await screen.findByRole("button", { name: "Evaluate this factor" }));
  expect(await screen.findByLabelText("Universe")).toHaveValue(expected);
  expect(screen.getByText("Selected factor: alpha101_001. Only this factor will be evaluated.")).toBeInTheDocument();
});

it("maps detail metadata through readiness, so a new benchmark needs no frontend table", async () => {
  mock.readiness.mockResolvedValue({ universes: { ...READINESS.universes, kr_panel: { ready: true, reason: "public_data", metadata_tag: "equity_kr" } }, zoo_counts: { alpha101: 101 } });
  mock.detail.mockResolvedValue({ status: "ok", alpha: { id: "alpha101_001", zoo: "alpha101", meta: { universe: ["equity_kr", "equity_hk"] } }, source_code: "# synthetic detail fixture" });
  renderAt("/alpha-zoo/alpha101_001");
  fireEvent.click(await screen.findByRole("button", { name: "Evaluate this factor" }));
  expect(await screen.findByLabelText("Universe")).toHaveValue("kr_panel");
});

it("uses the translated NIFTY 100 label in completed benchmark results", async () => {
  mock.job.mockReturnValue({ ...mock.job(), status: "done", request: { universe: "nifty100", period: "2024-2025" }, result: { alive: 1, reversed: 0, dead: 0, n_alphas_tested: 1, top5_by_ir: [], dead_examples: [], by_theme: {} } });
  renderAt("/alpha-zoo/bench?universe=nifty100");
  expect(screen.getByText(/NIFTY 100 \(India\).*2024-2025/)).toBeInTheDocument();
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
});

it("lists exactly the universes the readiness endpoint returns, in its order", async () => {
  mock.readiness.mockResolvedValue({ universes: { sp500: { ready: true, reason: "public_data", metadata_tag: "equity_us" }, hk_panel: { ready: true, reason: "public_data", metadata_tag: "equity_hk" } }, zoo_counts: { alpha101: 101 } });
  renderAt("/alpha-zoo/bench?universe=sp500");
  expect(await screen.findByRole("option", { name: "hk_panel" })).toBeEnabled();
  expect(optionValues(screen.getByLabelText("Universe"))).toEqual(["sp500", "hk_panel"]);
  fireEvent.change(screen.getByLabelText("Universe"), { target: { value: "hk_panel" } });
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.submit).toHaveBeenCalledWith({ zoo: "alpha101", universe: "hk_panel", period: "2020-2025", top: 5 });
});

it("shows only the current selection and refuses to submit while readiness is pending", async () => {
  mock.readiness.mockReturnValue(new Promise(() => {}));
  renderAt("/alpha-zoo/bench?universe=btc-usdt");
  expect(optionValues(screen.getByLabelText("Universe"))).toEqual(["btc-usdt"]);
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.setFormError).toHaveBeenCalledWith("Checking data requirements…");
  expect(mock.submit).not.toHaveBeenCalled();
});

it("does not submit a single-asset universe preselected by a bench link", async () => {
  renderAt("/alpha-zoo/bench?universe=btc-usdt");
  expect(await screen.findByRole("option", { name: "BTC-USDT (Crypto)" })).toBeDisabled();
  expect(screen.getByLabelText("Universe")).toHaveValue("btc-usdt");
  expect(screen.queryByRole("link", { name: "Settings" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.setFormError).toHaveBeenCalledWith(SINGLE_ASSET);
  expect(mock.submit).not.toHaveBeenCalled();
});

it("does not submit a single-asset universe restored from a saved compare draft", async () => {
  sessionStorage.setItem(`vibe-analysis-v1:${COMPARE_DRAFT}`, JSON.stringify({ idsText: "alpha101_001, alpha101_002", universe: "btc-usdt", period: "2020-2025", sort: "ir" }));
  renderAt("/alpha-zoo/compare?ids=alpha101_001,alpha101_002");
  expect(await screen.findByRole("option", { name: "BTC-USDT (Crypto)" })).toBeDisabled();
  expect(screen.getByLabelText("Universe")).toHaveValue("btc-usdt");
  fireEvent.click(screen.getByRole("button", { name: "Compare" }));
  expect(mock.setFormError).toHaveBeenCalledWith(SINGLE_ASSET);
  expect(mock.submit).not.toHaveBeenCalled();
});

it("blocks a linked universe the server does not offer", async () => {
  renderAt("/alpha-zoo/bench?universe=unknown");
  const notOffered = "The server does not offer the unknown universe. Choose another one.";
  expect(await screen.findByText(notOffered)).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "unknown" })).toBeDisabled();
  expect(optionValues(screen.getByLabelText("Universe"))).toEqual(["unknown", "csi300", "sp500", "nifty100", "hsi", "btc-usdt"]);
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.setFormError).toHaveBeenCalledWith(notOffered);
  expect(mock.submit).not.toHaveBeenCalled();
});

it("refuses any universe readiness marks single-asset, not only btc-usdt", async () => {
  mock.readiness.mockResolvedValue({ universes: { ...READINESS.universes, "eth-usdt": { ready: false, reason: "single_asset", metadata_tag: "crypto" } }, zoo_counts: { alpha101: 101 } });
  renderAt("/alpha-zoo/bench?universe=eth-usdt");
  expect(await screen.findByRole("option", { name: "eth-usdt" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.setFormError).toHaveBeenCalledWith("eth-usdt is one asset; cross-sectional IC needs a stock universe. Choose one of the stock universes.");
  expect(mock.submit).not.toHaveBeenCalled();
});

it("leaves the decision to the server when readiness cannot be loaded", async () => {
  mock.readiness.mockRejectedValue(new Error("readiness unavailable"));
  renderAt("/alpha-zoo/bench?universe=sp500");
  await screen.findByText("readiness unavailable");
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.setFormError).not.toHaveBeenCalled();
  expect(mock.submit).toHaveBeenCalledWith({ zoo: "alpha101", universe: "sp500", period: "2020-2025", top: 5 });
});

it("submits explicit cost assumptions and renders the leader's gross and net returns", async () => {
  mock.job.mockReturnValue({
    status: "done", busy: false, submit: mock.submit, setFormError: mock.setFormError,
    result: {
      alive: 1, dead: 0, reversed: 0, skipped: 0, n_alphas_tested: 1,
      top5_by_ir: [], dead_examples: [], by_theme: {},
      meta: { cost_replay: { alpha_id: "alpha101_101", gross_return: 0.08, net_return: 0.06, capped_orders: 4 } },
    },
  });
  renderAt("/alpha-zoo/bench?zoo=alpha101&universe=sp500");
  await screen.findByText("Uses public data. Availability is checked when the task runs.");
  fireEvent.click(screen.getByLabelText("Simulate trading costs"));
  fireEvent.change(screen.getByLabelText("Starting capital (local currency)"), { target: { value: "100000" } });
  fireEvent.change(screen.getByLabelText("Annual borrow rate (%)"), { target: { value: "3" } });
  fireEvent.click(screen.getByRole("button", { name: "Run benchmark" }));
  expect(mock.submit).toHaveBeenCalledWith(expect.objectContaining({ costs: { capital: 100000, borrow_rate: 0.03 } }));
  expect(screen.getByText("8.00%")).toBeInTheDocument();
  expect(screen.getByText("6.00%")).toBeInTheDocument();
});

it("sends the selected portfolio and execution assumptions to the sandbox", async () => {
  mock.list.mockResolvedValue({ status: "ok", alphas: [{ id: "alpha101_012", zoo: "alpha101", theme: [], universe: ["equity_us"] }], total: 1, returned: 1, truncated: false });
  mock.strategy.mockResolvedValue({ run_id: "alpha-123", report_sha256: "a".repeat(64) });
  renderAt("/alpha-zoo");
  fireEvent.click(await screen.findByRole("checkbox", { name: "Select alpha101_012 for compare" }));
  fireEvent.click(screen.getByText("Build a strategy", { exact: false }));
  fireEvent.change(screen.getByLabelText("Symbols"), { target: { value: "AAPL.US, MSFT.US" } });
  fireEvent.change(screen.getByLabelText("Start date"), { target: { value: "2025-01-02" } });
  fireEvent.change(screen.getByLabelText("End date"), { target: { value: "2026-01-02" } });
  fireEvent.click(screen.getByRole("button", { name: "Run backtest" }));
  expect(await screen.findByText("Saved portfolio")).toBeTruthy();
  expect(mock.strategy).toHaveBeenCalledWith(expect.objectContaining({
    alpha_ids: ["alpha101_012"], codes: ["AAPL.US","MSFT.US"], rebalance: "monthly",
    top_n: 1, max_participation: 0.05, slippage_bps: 5, adv_window: 20,
  }));
});

it("distinguishes a failed catalog from no matches and retains selections on clear", async () => {
  mock.list.mockRejectedValueOnce(new Error("/private/path")).mockResolvedValueOnce({
    alphas: [{ id: "alpha101_001", zoo: "alpha101", theme: ["reversal"], universe: ["equity_us"] }], total: 1,
  });
  renderAt("/alpha-zoo");
  expect(await screen.findByRole("alert")).toHaveTextContent("Failed to load alphas");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Select alpha101_001 for compare" }));
  const card = screen.getAllByRole("button", { pressed: false }).find(el => el.textContent?.startsWith("1"));
  expect(card).toBeDefined();
  fireEvent.change(screen.getByPlaceholderText("Filter by id or nickname…"), { target: { value: "unmatched" } });
  expect(card!.textContent).toMatch(/^0/);
  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
  expect(screen.getByRole("checkbox", { name: "Select alpha101_001 for compare" })).toBeChecked();
});
