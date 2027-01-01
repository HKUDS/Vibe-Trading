import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import i18n from "@/i18n";
import { RunDetail } from "../RunDetail";
import type { RunData } from "@/lib/api";
import { getBarTimeMode, setBarTimeMode } from "@/lib/barTime";

const apiMock = vi.hoisted(() => ({
  getRun: vi.fn(),
  getRunCode: vi.fn(),
  getRunFactor: vi.fn(),
}));
const viewport = vi.hoisted(() => ({ phone: false }));
vi.mock("@/hooks/usePhoneLayout", () => ({ usePhoneLayout: () => viewport.phone }));

vi.mock("@/lib/api", () => ({ api: apiMock }));
vi.mock("@/components/charts/FactorResearchPanel", () => ({
  FactorResearchPanel: () => <div data-testid="factor-panel" />,
}));
vi.mock("@/components/charts/CandlestickChart", () => ({
  CandlestickChart: () => <div data-testid="candlestick-chart" />,
}));
vi.mock("@/components/charts/EquityChart", () => ({
  EquityChart: () => <div data-testid="equity-chart" />,
}));
vi.mock("@/components/charts/MonthlyReturnsHeatmap", () => ({
  MonthlyReturnsHeatmap: ({ data }: {data: {ret: number}[]}) => <div data-testid="first-month">{data[0].ret}</div>,
}));
vi.mock("@/components/charts/AnnualReturnsChart", () => ({
  AnnualReturnsChart: ({ data }: {data: {ret: number}[]}) => <div data-testid="first-year">{data[0].ret}</div>,
}));
vi.mock("@/components/charts/StrategyResearchDashboard", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/components/charts/StrategyResearchDashboard")>();
  return {
    ...actual,
    StrategyResearchDashboard: ({ run }: { run: RunData }) => <div data-testid="strategy-dashboard">{run.run_id}</div>,
  };
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

function renderRunDetail(path = "/runs/old") {
  const router = createMemoryRouter(
    [{ path: "/runs/:runId", element: <RunDetail /> }],
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

describe("RunDetail page", () => {
  beforeEach(() => {
    viewport.phone = false;
    apiMock.getRun.mockReset();
    apiMock.getRunCode.mockReset();
    apiMock.getRunFactor.mockReset();
  });

  it("puts the phone result before optional context while keeping all metrics and trade columns available", async () => {
    viewport.phone = true;
    apiMock.getRun.mockResolvedValue({
      status: "success", run_id: "old", chart_symbols: [], prompt: "Research with every original observation.",
      metrics: { total_return: 0, max_drawdown: -0.08, sharpe: 1.3, trade_count: 42, win_rate: 0.55 },
      artifacts_equity_csv: [{ timestamp: "2026-01-02", equity: "100" }, { timestamp: "2026-01-05", equity: "100" }],
      artifacts_trades_csv: [{ timestamp: "2026-01-05", code: "AAPL.US", side: "BUY", price: "110.25", qty: "10", fee: "1.25" }],
      run_card: { annualisation: { bars_per_year: 252 } },
    });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail();
    const sample = await screen.findByText(/2 observations.*short samples/);
    expect(sample).toBeVisible();
    const quickMetrics = document.querySelector(".report-primary-metrics")!;
    expect(quickMetrics).toHaveTextContent("0.00%");
    expect(quickMetrics).toHaveTextContent("-8.00%");
    expect(quickMetrics).toHaveTextContent("1.30");
    expect(quickMetrics.querySelectorAll("dt")).toHaveLength(3);
    const options = document.querySelector<HTMLDetailsElement>(".report-detail-options")!;
    expect(options.open).toBe(false);
    const expandPrompt = within(options).getByText("Show full prompt");
    expect(expandPrompt).not.toBeVisible();
    fireEvent.click(options.querySelector("summary")!);
    expect(expandPrompt).toBeVisible();
    expect(within(options).getByText("Research with every original observation.")).toBeVisible();
    expect(within(options).getByText("42")).toBeVisible();
    expect(within(options).getByText("+55.00%")).toBeVisible();
    fireEvent.click(screen.getByRole("tab", { name: "Trades" }));
    const table = screen.getByRole("region", { name: "Trades" });
    expect(table).toHaveAttribute("tabindex", "0");
    expect(table).toHaveTextContent("AAPL.US");
    expect(table).toHaveTextContent("110.25");
    expect(table).toHaveTextContent("1.25");
    expect(screen.getByRole("button", { name: i18n.t("runDetail.goBack") })).toBeVisible();
  });

  it.each([
    { entries: ["/runs/old"], destination: "Report index" },
    { entries: ["/", "/runs/old"], destination: "Prior page" },
  ])("returns from a missing report to $destination", async ({ entries, destination }) => {
    apiMock.getRun.mockRejectedValue(new Error("missing"));
    apiMock.getRunCode.mockResolvedValue({});
    const router = createMemoryRouter([
      { path: "/runs/:runId", element: <RunDetail /> },
      { path: "/reports", element: <p>Report index</p> },
      { path: "/", element: <p>Prior page</p> },
    ], { initialEntries: entries });
    render(<RouterProvider router={router} />);
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("runDetail.goBack") }));
    expect(await screen.findByText(destination)).toBeVisible();
  });

  it("retries a transient error with the original version without disclosing the diagnostic", async () => {
    apiMock.getRun.mockRejectedValueOnce(Object.assign(new Error("/tmp/private"), { status: 503 }))
      .mockResolvedValue({ run_id: "old", status: "success", prompt: "Recovered report" });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail("/runs/old?report_sha256=original&version=v1");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(i18n.t("compare.loadError"));
    expect(alert).not.toHaveTextContent("/tmp/");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Recovered report")).toBeVisible();
    expect(apiMock.getRun).toHaveBeenLastCalledWith("old", expect.objectContaining({ report_sha256: "original", version: "v1" }));
  });

  it.each(["Code", "Factor Research"])("retries only %s after a failed panel read", async tab => {
    apiMock.getRun.mockResolvedValue({ run_id: "old", status: "success", has_factor_artifacts: true });
    apiMock.getRunCode.mockResolvedValue({});
    const read = tab === "Code" ? apiMock.getRunCode : apiMock.getRunFactor;
    read.mockRejectedValueOnce(new Error("private failure")).mockResolvedValue(tab === "Code" ? {} : { exists: false });
    renderRunDetail();
    fireEvent.click(await screen.findByRole("tab", { name: tab }));
    expect(await screen.findByRole("alert")).not.toHaveTextContent("private failure");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText(i18n.t(tab === "Code" ? "runDetail.noCodeFiles" : "factor.noFactorData"))).toBeVisible();
    expect(apiMock.getRun).toHaveBeenCalledOnce();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("passes the project pin to the report and source requests and shows stale evidence", async () => {
    apiMock.getRun.mockRejectedValue(Object.assign(new Error("409"), { status: 409 }));
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail("/runs/old?report_sha256=original");
    expect(await screen.findByText(i18n.t("projects.changedEvidence"))).toBeInTheDocument();
    expect(apiMock.getRun).toHaveBeenCalledWith("old", { chart_payload: "summary", report_sha256: "original" });
    expect(apiMock.getRunCode).toHaveBeenCalledWith("old", "original");
  });

  it("pins child reads and gives short samples no verdict", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "unknown", run_id: "old", chart_symbols: [],
      metrics: {sharpe: 3.61}, artifacts_equity_csv: [{equity: "100"}, {equity: "101"}],
      run_card: {annualisation: {bars_per_year: 252}},
    });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail("/runs/old?variant=alt&version=selected");
    expect(await screen.findByText(/2 observations.*252 periods per year.*short samples/)).toBeVisible();
    expect(screen.queryByText("▲")).toBeNull();
    const scope = {version: "selected", variant: "alt"};
    expect(apiMock.getRun).toHaveBeenCalledWith("old", expect.objectContaining(scope));
    expect(apiMock.getRunCode).toHaveBeenCalledWith("old", undefined, scope);
  });

  it("gives no verdict without equity observations even with complete metrics", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success", run_id: "old", chart_symbols: [],
      metrics: {
        final_value: 112.5, total_return: 0.125, annual_return: 0.125,
        max_drawdown: -0.1, sharpe: 1.25, win_rate: 0.2, trade_count: 5,
      },
      run_card: { annualisation: { bars_per_year: 252 } },
    });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail();
    expect(await screen.findByText("+1.25")).toBeVisible();
    expect(screen.queryByText("▲")).toBeNull();
    expect(screen.queryByText("▼")).toBeNull();
  });

  it("keeps a report with missing lifecycle state distinct from an engine failure", async () => {
    apiMock.getRun.mockResolvedValue({ status: "unknown", run_id: "old", chart_symbols: [] });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail();
    expect(await screen.findByText(i18n.t("deskRun.status.unknown"))).toBeInTheDocument();
    expect(screen.queryByText(i18n.t("deskRun.status.failed"))).not.toBeInTheDocument();
  });

  it("shows first-bar losses in both return charts and the drawdown table", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success", run_id: "old", run_card: {backtest: {initial_cash: 100}},
      artifacts_equity_csv: [{timestamp: "2026-01-02", equity: "90"}, {timestamp: "2026-01-05", equity: "90"}],
    });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail("/runs/old?version=selected");
    fireEvent.click(await screen.findByRole("tab", {name: "Tearsheet"}));
    expect(Number(screen.getByTestId("first-month").textContent)).toBeCloseTo(-0.1);
    expect(Number(screen.getByTestId("first-year").textContent)).toBeCloseTo(-0.1);
    expect(screen.getByText("-10.00%")).toBeVisible();
  });

  it("updates both return charts when switching from viewer to exchange time", async () => {
    const previous = getBarTimeMode();
    vi.stubEnv("TZ", "Asia/Singapore");
    try {
      setBarTimeMode("local");
      apiMock.getRun.mockResolvedValue({
        status: "success", run_id: "old", run_card: {backtest: {initial_cash: 100}},
        artifacts_equity_csv: [
          {timestamp: "2025-12-31T15:30:00-05:00", equity: "90"},
          {timestamp: "2026-01-02T09:30:00-05:00", equity: "108"},
        ],
      });
      apiMock.getRunCode.mockResolvedValue({});
      renderRunDetail("/runs/old?version=selected");
      fireEvent.click(await screen.findByRole("tab", {name: "Tearsheet"}));
      for (const id of ["first-month", "first-year"]) {
        expect(Number(screen.getByTestId(id).textContent)).toBeCloseTo(0.08);
      }
      act(() => setBarTimeMode("exchange"));
      for (const id of ["first-month", "first-year"]) {
        expect(Number(screen.getByTestId(id).textContent)).toBeCloseTo(-0.1);
      }
    } finally {
      vi.unstubAllEnvs();
      act(() => setBarTimeMode(previous));
    }
  });

  it("presents a readable strategy title instead of promoting the run id", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "20260811_110751_32_d951c8",
      prompt: "回测 000001.SZ 在 2024 年的 20/50 日均线交叉策略。",
      chart_symbols: ["000001.SZ"],
      run_card: {
        backtest: { codes: ["000001.SZ"], start_date: "2024-01-01", end_date: "2024-12-31", engine: "daily" },
        data_sources: ["tencent"],
      },
    });
    apiMock.getRunCode.mockResolvedValueOnce({});

    renderRunDetail("/runs/20260811_110751_32_d951c8?view=dashboard");

    // The strategy name is report chrome derived from the prompt, so it follows
    // the UI language, not the prompt's. A Chinese prompt under an English UI
    // must not leak a Chinese title into an otherwise English report.
    expect(
      await screen.findByRole("heading", { name: "000001.SZ · 20/50-day moving-average crossover" })
    ).toBeInTheDocument();
    expect(screen.getByText("RUN 20260811_110751_32_d951c8")).toHaveClass("text-[10px]");
  });

  it("renders the derived strategy name in the active UI language", async () => {
    const i18n = (await import("@/i18n")).default;
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "zh-run",
      prompt: "回测 000001.SZ 在 2024 年的 20/50 日均线交叉策略。",
      chart_symbols: ["000001.SZ"],
    });
    apiMock.getRunCode.mockResolvedValueOnce({});
    const previous = i18n.language;
    await act(async () => {
      await i18n.changeLanguage("zh-CN");
    });
    try {
      renderRunDetail("/runs/zh-run?view=dashboard");
      expect(
        await screen.findByRole("heading", { name: "000001.SZ · 20/50 日均线交叉策略" })
      ).toBeInTheDocument();
    } finally {
      await act(async () => {
        await i18n.changeLanguage(previous);
      });
    }
  });

  it("opens the research dashboard when requested by the terminal report URL", async () => {
    apiMock.getRun.mockResolvedValue({ status: "success", run_id: "terminal-run", prompt: "MA strategy" });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/terminal-run?view=dashboard");

    expect(await screen.findByTestId("strategy-dashboard")).toHaveTextContent("terminal-run");
    expect(screen.getByRole("tab", { name: /dashboard/i })).toHaveAttribute("aria-selected", "true");
  });

  it("does not let an older route load replace the current run or code", async () => {
    const oldRun = deferred<RunData>();
    const oldCode = deferred<Record<string, string>>();
    const newRun = deferred<RunData>();
    const newCode = deferred<Record<string, string>>();

    apiMock.getRun.mockImplementation((runId: string) => runId === "old" ? oldRun.promise : newRun.promise);
    apiMock.getRunCode.mockImplementation((runId: string) => runId === "old" ? oldCode.promise : newCode.promise);

    const router = renderRunDetail();
    await act(async () => { await router.navigate("/runs/new"); });

    await act(async () => {
      newRun.resolve({ status: "success", run_id: "new", prompt: "New run" });
      newCode.resolve({ "new.py": "NEW_CODE" });
      await Promise.all([newRun.promise, newCode.promise]);
    });
    expect(await screen.findByText("New run")).toBeInTheDocument();

    await act(async () => {
      oldRun.resolve({ status: "success", run_id: "old", prompt: "Old run" });
      oldCode.resolve({ "old.py": "OLD_CODE" });
      await Promise.all([oldRun.promise, oldCode.promise]);
    });

    expect(screen.getByText("New run")).toBeInTheDocument();
    expect(screen.queryByText("Old run")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Code" }));
    expect(await screen.findByText("NEW_CODE")).toBeInTheDocument();
    expect(screen.queryByText("OLD_CODE")).not.toBeInTheDocument();
  });

  it("collapses an expanded prompt when navigating to another run", async () => {
    const firstPrompt = "First run prompt\n".repeat(8).trim();
    const secondPrompt = "Second run prompt\n".repeat(8).trim();
    apiMock.getRun.mockImplementation((runId: string) => Promise.resolve({
      status: "success",
      run_id: runId,
      prompt: runId === "first" ? firstPrompt : secondPrompt,
    }));
    apiMock.getRunCode.mockResolvedValue({});

    const router = renderRunDetail("/runs/first");
    const expandButton = await screen.findByRole("button", { name: "Show full prompt" });
    const firstPromptElement = expandButton.previousElementSibling;
    expect(firstPromptElement).toHaveTextContent("First run prompt");
    expect(firstPromptElement).toHaveClass("line-clamp-3");
    expect(expandButton).toHaveAttribute("aria-expanded", "false");

    fireEvent.click(expandButton);
    expect(firstPromptElement).not.toHaveClass("line-clamp-3");
    expect(screen.getByRole("button", { name: "Show less" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );

    await act(async () => {
      await router.navigate("/runs/second");
    });

    const secondExpandButton = await screen.findByRole("button", { name: "Show full prompt" });
    const secondPromptElement = secondExpandButton.previousElementSibling;
    expect(secondPromptElement).toHaveTextContent("Second run prompt");
    expect(secondPromptElement).toHaveClass("line-clamp-3");
    expect(secondExpandButton).toHaveAttribute("aria-expanded", "false");
  });

  it("ignores a chart response that finishes after the route changes", async () => {
    const oldChart = deferred<RunData>();
    apiMock.getRun.mockImplementation((runId: string, params: Record<string, string>) => {
      if (runId === "old" && params.chart_payload === "summary") {
        return Promise.resolve({ status: "success", run_id: "old", prompt: "Old run", chart_symbols: ["OLD"] });
      }
      if (runId === "old" && params.chart_symbol === "OLD") return oldChart.promise;
      return Promise.resolve({ status: "success", run_id: "new", prompt: "New run" });
    });
    apiMock.getRunCode.mockResolvedValue({});

    const router = renderRunDetail();
    expect(await screen.findByText("Old run")).toBeInTheDocument();
    await waitFor(() => {
      expect(apiMock.getRun).toHaveBeenCalledWith("old", { chart_symbol: "OLD" });
    });

    await act(async () => { await router.navigate("/runs/new"); });
    expect(await screen.findByText("New run")).toBeInTheDocument();

    await act(async () => {
      oldChart.resolve({
        status: "success",
        run_id: "old",
        chart_symbols: ["OLD"],
        trade_log: [{ note: "OLD TRADE" }],
      });
      await oldChart.promise;
    });

    expect(screen.getByText("New run")).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "OLD" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Trades" }));
    expect(screen.queryByText("OLD TRADE")).not.toBeInTheDocument();
  });

  it("exposes run status and tab state while keeping the trades table scrollable", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "accessible",
      prompt: "Accessible run",
      trade_log: [{
        time: "2026-07-29",
        code: "AAPL",
        side: "BUY",
        price: "200",
        qty: "2",
        reason: "signal",
      }],
    });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/accessible");

    await screen.findByText("Accessible run");
    expect(screen.getByText("Completed")).toHaveClass("sr-only");
    expect(screen.getByRole("heading", { level: 1, name: "Portfolio · Accessible run" })).toHaveClass("text-xl", "font-semibold");
    expect(screen.getByText("RUN accessible")).toHaveClass("font-mono", "text-[10px]");
    expect(screen.getByRole("tablist")).toBeInTheDocument();

    const chartTab = screen.getByRole("tab", { name: "Chart" });
    const tradesTab = screen.getByRole("tab", { name: "Trades" });
    expect(chartTab).toHaveAttribute("aria-selected", "true");
    expect(chartTab).toHaveClass("font-medium");
    expect(tradesTab).toHaveAttribute("aria-selected", "false");

    fireEvent.click(tradesTab);

    expect(tradesTab).toHaveAttribute("aria-selected", "true");
    expect(tradesTab).toHaveClass("font-medium");
    const table = screen.getByRole("table");
    expect(table.parentElement).toHaveClass("overflow-x-auto", "rounded-xl", "border");
    expect(screen.getByRole("columnheader", { name: "Time" })).toHaveClass("ps-4");
  });

  it("lists every trade newest first and toggles the order from the time header", async () => {
    const allTrades = Array.from({ length: 501 }, (_, i) => ({
      timestamp: new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10),
      code: "3988.HK",
    }));
    // Out of order, and past the 500-row trade_log preview.
    const shuffled = [...allTrades.slice(250), ...allTrades.slice(0, 250)];
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "long-run",
      prompt: "Long run",
      trade_log: shuffled.slice(0, 500),
      artifacts_trades_csv: shuffled,
    });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/long-run");
    await screen.findByText("Long run");
    fireEvent.click(screen.getByRole("tab", { name: "Trades" }));

    const firstRowTime = () => within(screen.getAllByRole("row")[1]).getAllByRole("cell")[0].textContent;
    const timeHeader = screen.getByRole("columnheader", { name: "Time" });
    expect(screen.getByText("501 trades")).toBeInTheDocument();
    expect(timeHeader).toHaveAttribute("aria-sort", "descending");
    expect(firstRowTime()).toBe(allTrades[500].timestamp);

    fireEvent.click(within(timeHeader).getByRole("button"));

    expect(timeHeader).toHaveAttribute("aria-sort", "ascending");
    expect(firstRowTime()).toBe(allTrades[0].timestamp);
  });

  it("combines reason, symbol and side without inventing missing P&L and clears empty results", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success", run_id: "filters", prompt: "Filtered run",
      trade_log: [
        { code: "AA", side: "BUY", reason: "signal", pnl: "5" },
        { code: "BB", side: "SELL", reason: "end_of_backtest", pnl: "" },
      ],
    });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail("/runs/filters");
    await screen.findByText("Filtered run");
    fireEvent.click(screen.getByRole("tab", { name: "Trades" }));
    expect(screen.queryByText("Total P&L")).toBeNull();
    const reason = screen.getByRole("combobox", { name: "Reason" });
    fireEvent.change(reason, { target: { value: "end_of_backtest" } });
    expect(within(screen.getByRole("table")).getByText("End of backtest")).toBeVisible();
    expect(screen.getByRole("button", { name: "Download filtered CSV" })).toBeVisible();
    fireEvent.change(screen.getByRole("combobox", { name: i18n.t("runDetail.symbol") }), { target: { value: "AA" } });
    fireEvent.click(screen.getByRole("button", { name: "Buy" }));
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByRole("button", { name: "Download filtered CSV" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(reason).toHaveValue("");
    expect(screen.getAllByRole("row")).toHaveLength(3);
  });

  it("reconciles simulated fees and exports all matching fills beyond both preview limits", async () => {
    const trades = Array.from({ length: 603 }, (_, i) => ({
      timestamp: new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10),
      code: i % 3 ? "00005.HK" : "00700.HK",
      side: i % 2 ? "SELL" : "BUY",
      price: "25.50",
      qty: String(i + 1),
      fee: i % 2 ? "0.10" : "0.20",
    }));
    apiMock.getRun.mockResolvedValue({
      status: "success", run_id: "personal-demo", prompt: "Personal simulation",
      run_card: { schema_version: "personal-v1", backtest: { market: "hk" } },
      trade_log: trades.slice(0, 500), artifacts_trades_csv: trades,
    });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail("/runs/personal-demo");
    await screen.findByText("Personal simulation");
    fireEvent.click(screen.getByRole("tab", { name: "Trades" }));
    expect(screen.getByText(/Simulated fills.*HKD/)).toBeInTheDocument();
    expect(screen.getByText("Fees · 90.50")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Fee" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: i18n.t("runDetail.sideSell") }));
    expect(screen.getByText("Fees · 30.10")).toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "Symbol" }), { target: { value: "00005.HK" } });
    const matching = trades.filter(row => row.side === "SELL" && row.code === "00005.HK").reverse();
    expect(matching.length).toBeGreaterThan(100);
    const blobs: Blob[] = [];
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL(blob: Blob) { blobs.push(blob); return "blob:trades"; }
      static revokeObjectURL = vi.fn();
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      fireEvent.click(screen.getByRole("button", { name: "Download filtered CSV" }));
      fireEvent.click(screen.getByRole("button", { name: "Download Trades CSV" }));
      expect(click).toHaveBeenCalledTimes(2);
      for (const [index, rows] of [matching, trades].entries()) {
        const csv = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result));
          reader.onerror = () => reject(reader.error);
          reader.readAsText(blobs[index]);
        });
        expect(csv.split("\n")).toEqual(["timestamp,code,side,price,qty,fee", ...rows.map(r => Object.values(r).join(","))]);
      }
    } finally {
      click.mockRestore();
      vi.unstubAllGlobals();
    }
  });

  it("lists trade symbols in code order whichever way the trades are sorted", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "multi",
      prompt: "Multi symbol run",
      artifacts_trades_csv: [
        { timestamp: "2024-01-01", code: "00700.HK", side: "BUY" },
        { timestamp: "2024-01-02", code: "02328.HK", side: "BUY" },
        { timestamp: "2024-01-03", code: "00005.HK", side: "BUY" },
        { timestamp: "2024-01-04", code: "00700.HK", side: "SELL" },
      ],
    });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/multi");
    await screen.findByText("Multi symbol run");
    fireEvent.click(screen.getByRole("tab", { name: "Trades" }));

    const symbolOptions = () => within(screen.getByRole("combobox", { name: "Symbol" }))
      .getAllByRole("option")
      .map((option) => option.textContent);
    const expected = ["All symbols", "00005.HK", "00700.HK", "02328.HK"];
    expect(symbolOptions()).toEqual(expected);

    const timeHeader = screen.getByRole("columnheader", { name: "Time" });
    fireEvent.click(within(timeHeader).getByRole("button"));

    expect(symbolOptions()).toEqual(expected);
  });

  it("pads and scroll-wraps run-card key/value and artifact tables", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "card",
      prompt: "Run card",
      run_card: {
        backtest: { engine: "vectorized" },
        artifacts: [{ path: "artifacts/result.json", size_bytes: 42, sha256: "abc123" }],
      } as NonNullable<RunData["run_card"]>,
    });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/card");

    await screen.findByText("Run card");
    fireEvent.click(screen.getByRole("tab", { name: "Run Card" }));

    const keyCell = await screen.findByText("engine");
    expect(keyCell).toHaveClass("ps-4");
    expect(keyCell.closest("table")?.parentElement).toHaveClass("overflow-x-auto");
    expect(screen.getByRole("columnheader", { name: "Path" })).toHaveClass("ps-4");
    expect(screen.getByText("artifacts/result.json")).toHaveClass("ps-4");
  });

  it("renders structured metrics that the scalar `metrics` block cannot hold", async () => {
    // #1235/#1274: the sleeve a plan rejection dropped is dict-shaped, so it
    // never reaches `metrics`. It must still be readable in the card, not just
    // present in the JSON.
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "structured",
      prompt: "Structured card",
      run_card: {
        metrics: { sharpe: 1.42 },
        structured_metrics: {
          unfilled_plan_rejections_by_symbol: { BIL: { zero_size: 12 } },
          dropped_target_adjustments: [],
          _omitted: ["by_symbol"],
        },
      } as NonNullable<RunData["run_card"]>,
    });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/structured");

    await screen.findByText("Structured card");
    fireEvent.click(screen.getByRole("tab", { name: "Run Card" }));

    expect(
      await screen.findByText("unfilled_plan_rejections_by_symbol"),
    ).toBeInTheDocument();
    expect(screen.getByText('{"BIL":{"zero_size":12}}')).toBeInTheDocument();
    // an empty list must read as "none", not as a blank cell that looks missing
    expect(screen.getByText("[]")).toBeInTheDocument();
    // the record of what the block dropped is surfaced too, as JSON
    expect(screen.getByText('["by_symbol"]')).toBeInTheDocument();
  });

  it("shows the structured-metrics empty state when the card carries none", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "scalar-only",
      prompt: "Scalar only",
      run_card: { metrics: { sharpe: 1.42 } } as NonNullable<RunData["run_card"]>,
    });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/scalar-only");

    await screen.findByText("Scalar only");
    fireEvent.click(screen.getByRole("tab", { name: "Run Card" }));

    expect(await screen.findByText("No structured metrics recorded.")).toBeInTheDocument();
  });

  it("renders execution status, UTC times and complete metric evidence hashes", async () => {
    const argsHash = "a".repeat(64);
    const resultHash = "b".repeat(64);
    const artifactHash = "c".repeat(64);
    const runCard: NonNullable<RunData["run_card"]> = {
      schema_version: "v1",
      tool_traces: [
        { tool: "load_data", started_at: "2026-09-27T01:00:00Z", ended_at: "2026-09-27T01:00:01Z", status: "ok", args_hash: argsHash, result_hash: resultHash },
        { tool: "generate_signals", started_at: "2026-09-27T01:00:02Z", ended_at: "2026-09-27T01:00:03Z", status: "error", args_hash: "d".repeat(64), result_hash: "e".repeat(64) },
        { tool: "backtest", started_at: "2026-09-27T01:00:04Z", ended_at: "2026-09-27T01:00:05Z", status: "cancelled", args_hash: "f".repeat(64), result_hash: "0".repeat(64) },
      ],
      citations: [{ metric: "sharpe", artifact_id: "artifacts/metrics.csv", column: "sharpe", row: 1, sha256: artifactHash }],
    };
    apiMock.getRun.mockResolvedValue({ status: "success", run_id: "trust", prompt: "Evidence run", run_card: runCard });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail("/runs/trust");
    fireEvent.click(await screen.findByRole("tab", { name: "Run Card" }));

    const executions = screen.getByText("Execution records").closest("section")!;
    expect(within(executions).getByText("Load data")).toBeInTheDocument();
    expect(within(executions).getByText("Generate signals")).toBeInTheDocument();
    expect(within(executions).getByText("Backtest")).toBeInTheDocument();
    for (const status of ["Completed", "Failed", "Cancelled"]) {
      expect(within(executions).getByText(status)).toBeInTheDocument();
    }
    expect(within(executions).getByText("2026-09-27T01:00:00Z")).toHaveAttribute("dateTime", "2026-09-27T01:00:00Z");
    expect(within(executions).getByText("2026-09-27T01:00:01Z")).toBeInTheDocument();
    expect(within(executions).getByText(argsHash)).toHaveClass("break-all");
    expect(within(executions).getByText(resultHash)).toBeInTheDocument();

    const evidence = screen.getByText("Metric evidence").closest("section")!;
    expect(within(evidence).getAllByText("sharpe")).toHaveLength(2);
    expect(within(evidence).getByText("artifacts/metrics.csv")).toBeInTheDocument();
    expect(within(evidence).getByText("Data row (1-based, excluding header)")).toBeInTheDocument();
    expect(within(evidence).getByText("1")).toBeInTheDocument();
    expect(within(evidence).getByText(artifactHash)).toHaveClass("break-all");
    expect(within(evidence).getByText(/does not independently verify/)).toBeInTheDocument();
    expect(within(evidence).queryByRole("link")).not.toBeInTheDocument();
  });

  it.each([
    { schema_version: "v0", metrics: { sharpe: 1.42 } },
    { schema_version: "v1", tool_traces: [], citations: [] },
  ])("explicitly reports absent evidence for $schema_version cards", async (runCard) => {
    apiMock.getRun.mockResolvedValue({ status: "success", run_id: "no-evidence", prompt: "No evidence", run_card: runCard });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail("/runs/no-evidence");
    fireEvent.click(await screen.findByRole("tab", { name: "Run Card" }));
    expect(screen.getByText("Execution records were not recorded for this run.")).toBeInTheDocument();
    expect(screen.getByText("Metric evidence was not recorded for this run.")).toBeInTheDocument();
    if (runCard.schema_version === "v0") expect(screen.getByText("1.4200")).toBeInTheDocument();
  });

  it("renders artifact references as inert text", async () => {
    const unsafeReference = "javascript:alert('<img src=x onerror=alert(1)>')";
    apiMock.getRun.mockResolvedValue({
      status: "success", run_id: "inert", prompt: "Inert references",
      run_card: { citations: [{ metric: "return", artifact_id: unsafeReference, column: "return", row: 1, sha256: "a".repeat(64) }] },
    });
    apiMock.getRunCode.mockResolvedValue({});
    renderRunDetail("/runs/inert");
    fireEvent.click(await screen.findByRole("tab", { name: "Run Card" }));
    const evidence = screen.getByText("Metric evidence").closest("section")!;
    expect(within(evidence).getByText(unsafeReference)).toBeInTheDocument();
    expect(evidence.querySelector("a, img")).toBeNull();
  });

  it.each(["", "?report_sha256=original", "?version=v1&report_sha256=original"])(
    "lazy-loads Factor Research under the selected report scope %s", async (query) => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "factor-run",
      prompt: "Factor run",
      has_factor_artifacts: true,
    });
    apiMock.getRunCode.mockResolvedValue({});
    apiMock.getRunFactor.mockResolvedValue({
      exists: true,
      factors: [{
        name: "momentum_20d",
        path: "artifacts/factor_momentum_20d",
        ic_series: [{ date: "2024-01-02", ic: 0.03 }],
        ic_stats: { ic_mean: 0.03, ic_std: 0.02, ir: 1.5, ic_positive_ratio: 0.6, ic_count: 1 },
        group_equity: [{ date: "2024-01-02", Group_1: 1, Group_2: 1.01 }],
        n_groups: 2,
        long_short_spread: 0.01,
        group_final_equity: { Group_1: 1, Group_2: 1.01 },
      }],
      ic_correlation: null,
    });

    renderRunDetail("/runs/factor-run" + query);

    await screen.findByText("Factor run");
    // The factor report is fetched lazily on tab open, never with the main run payload.
    expect(apiMock.getRunFactor).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("tab", { name: "Factor Research" }));

    expect(await screen.findByTestId("factor-panel")).toBeInTheDocument();
    if (query) {
      expect(apiMock.getRunFactor).toHaveBeenCalledWith("factor-run", Object.fromEntries(new URLSearchParams(query)));
    } else {
      expect(apiMock.getRunFactor).toHaveBeenCalledWith("factor-run");
    }
  });

  it("hides the Factor Research tab when the run has no factor artifacts", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "no-factor-run",
      prompt: "No factor run",
      trade_log: [],
    });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/no-factor-run");

    await screen.findByText("No factor run");
    expect(screen.queryByRole("tab", { name: "Factor Research" })).not.toBeInTheDocument();
    expect(apiMock.getRunFactor).not.toHaveBeenCalled();
  });
});

  it("renders the Portfolio Studio tab from risk_xray and rebalance_notes payloads", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "studio-run",
      prompt: "Studio run",
      risk_xray: {
        inputs: { symbols: ["AAPL", "MSFT"], weights: { AAPL: 0.6, MSFT: 0.4 }, aligned_days: 60 },
        concentration: { hhi: 0.52, effective_n: 1.9 },
        volatility: { annualized_vol: 0.22 },
        drawdown: { max_drawdown: -0.11 },
      },
      rebalance_notes: {
        rebalances: [
          { date: "2026-02-02", turnover: 0.35, entries: [{ code: "NVDA", to: 0.6 }], exits: [], top_moves: [] },
        ],
        summary: { target_change_count: 1, turnover_total: 0.35, turnover_mean: 0.35, turnover_max: 0.35, largest_rebalance_date: "2026-02-02", rebalance_executed_fills: 4, rebalance_realized_turnover: 0.2 },
      },
    });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/studio-run");

    await screen.findByText("Studio run");
    fireEvent.click(screen.getByRole("tab", { name: "Portfolio Studio" }));

    expect(await screen.findByText("Risk X-Ray")).toBeInTheDocument();
    expect(screen.getByText("0.520")).toBeInTheDocument();
    expect(screen.getByText("22.0%")).toBeInTheDocument();
    expect(screen.getByText("AAPL")).toBeInTheDocument();
    expect(screen.getByText("NVDA")).toBeInTheDocument();
    expect(screen.getByText("Rebalance Notes")).toBeInTheDocument();
    // the date shows up twice: once in the rebalances table, once in the summary card
    expect(screen.getAllByText("2026-02-02")).toHaveLength(2);
    // 35.0% shows up three times: the table row plus the mean and max summary cards
    expect(screen.getAllByText("35.0%")).toHaveLength(3);
    // execution evidence is shown separately from the requested count (#1275)
    expect(screen.getByText("4")).toBeInTheDocument();
    expect(screen.getByText("20.0%")).toBeInTheDocument();
  });

  it("renders the requested count from legacy rebalance_count for old artifacts", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "legacy-run",
      prompt: "Legacy run",
      rebalance_notes: {
        rebalances: [],
        summary: { rebalance_count: 7, turnover_total: 0.1, turnover_mean: 0.1, turnover_max: 0.1, largest_rebalance_date: "2026-02-02" },
      },
    });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/legacy-run");

    await screen.findByText("Legacy run");
    fireEvent.click(screen.getByRole("tab", { name: "Portfolio Studio" }));
    await screen.findByText("Rebalance Notes");

    // old artifacts carry only rebalance_count; the fallback keeps them readable
    expect(screen.getByText("7")).toBeInTheDocument();
  });

  it("hides the Portfolio Studio tab when the payloads are absent", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "plain-run",
      prompt: "Plain run",
      trade_log: [],
    });
    apiMock.getRunCode.mockResolvedValue({});

    renderRunDetail("/runs/plain-run");

    await screen.findByText("Plain run");
    expect(screen.queryByRole("tab", { name: "Portfolio Studio" })).not.toBeInTheDocument();
  });

  it("neutralizes CSV formula prefixes and quotes CRs across trades, filtered trades, and metrics downloads", async () => {
    apiMock.getRun.mockResolvedValue({
      status: "success",
      run_id: "csv-sec",
      prompt: "CSV security check",
      metrics: {
        final_value: 1000,
        total_return: -0.05,
        annual_return: -0.05,
        max_drawdown: -0.12,
        sharpe: 1.1,
        win_rate: 0.5,
        trade_count: 2,
        "=formula_metric": 42,
        " +spaced_metric": "=HYPERLINK(\"http://evil.test\",\"x\")",
        "\ttab_metric": "\tfoo",
        "\rcr_metric": "\rbar",
        neg_inf: Number.NEGATIVE_INFINITY,
      },
      artifacts_trades_csv: [
        {
          timestamp: "2026-01-02",
          code: "=CMD()",
          side: "BUY",
          plus: "+1+1",
          minus: "-2+3",
          at: "@SUM(A1:A2)",
          ws: "  =1+1",
          tab: "\tleading",
          cr: "\rleading",
          note: "foo\r=1+1",
          quoted: 'a, "b"\nc',
          "=hdr": "SAFE",
        },
        {
          timestamp: "2026-01-03",
          code: "AAPL",
          side: "SELL",
          plus: "ok",
        },
      ],
    });
    apiMock.getRunCode.mockResolvedValue({});

    const blobs: Blob[] = [];
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL(blob: Blob) { blobs.push(blob); return "blob:sec"; }
      static revokeObjectURL = vi.fn();
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    const readUtf8AfterBom = async (blob: Blob): Promise<string> => {
      const bytes = await new Promise<Uint8Array>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer));
        reader.onerror = () => reject(reader.error);
        reader.readAsArrayBuffer(blob);
      });
      // UTF-8 BOM: EF BB BF
      expect(Array.from(bytes.slice(0, 3))).toEqual([0xef, 0xbb, 0xbf]);
      return new TextDecoder("utf-8").decode(bytes.slice(3));
    };

    try {
      renderRunDetail("/runs/csv-sec");
      await screen.findByText("CSV security check");

      fireEvent.click(screen.getByRole("button", { name: i18n.t("runDetail.downloadTradesCsv") }));
      fireEvent.click(screen.getByRole("button", { name: i18n.t("runDetail.downloadMetricsCsv") }));

      // Also exercise the filtered trades CSV download path
      fireEvent.click(screen.getByRole("tab", { name: i18n.t("runDetail.trades") }));
      fireEvent.click(screen.getByRole("button", { name: i18n.t("runDetail.sideBuy") }));
      fireEvent.click(screen.getByRole("button", { name: i18n.t("runDetail.downloadFilteredTrades") }));

      expect(click).toHaveBeenCalledTimes(3);

      const tradesText = await readUtf8AfterBom(blobs[0]);
      expect(tradesText).toBe([
        "timestamp,code,side,plus,minus,at,ws,tab,cr,note,quoted,'=hdr",
        '2026-01-02,\'=CMD(),BUY,\'+1+1,\'-2+3,\'@SUM(A1:A2),\'  =1+1,\'\tleading,"\'\rleading","foo\r=1+1","a, ""b""\nc",SAFE',
        "2026-01-03,AAPL,SELL,ok,,,,,,,,",
      ].join("\n"));

      const metricsText = await readUtf8AfterBom(blobs[1]);
      expect(metricsText).toBe([
        "metric,value",
        "final_value,1000",
        "total_return,-0.05",
        "annual_return,-0.05",
        "max_drawdown,-0.12",
        "sharpe,1.1",
        "win_rate,0.5",
        "trade_count,2",
        "'=formula_metric,42",
        '\' +spaced_metric,"\'=HYPERLINK(""http://evil.test"",""x"")"',
        "'\ttab_metric,'\tfoo",
        "\"'\rcr_metric\",\"'\rbar\"",
        "neg_inf,'-Infinity",
      ].join("\n"));

      const filteredTradesText = await readUtf8AfterBom(blobs[2]);
      expect(filteredTradesText).toBe([
        "timestamp,code,side,plus,minus,at,ws,tab,cr,note,quoted,'=hdr",
        '2026-01-02,\'=CMD(),BUY,\'+1+1,\'-2+3,\'@SUM(A1:A2),\'  =1+1,\'\tleading,"\'\rleading","foo\r=1+1","a, ""b""\nc",SAFE',
      ].join("\n"));
    } finally {
      click.mockRestore();
      vi.unstubAllGlobals();
    }
  });

it.each([[" ", false], ["0", true]] as const)("only totals fully reported trade P&L (%s)", async (pnl, complete) => {
  apiMock.getRun.mockResolvedValue({
    status: "success", run_id: "sample", prompt: "Mixed fills",
    artifacts_trades_csv: [
      { timestamp: "2024-01-01", code: "A", side: "BUY", pnl },
      { timestamp: "2024-01-02", code: "A", side: "SELL", pnl: "0.0012" },
    ],
  });
  apiMock.getRunCode.mockResolvedValue({});
  renderRunDetail("/runs/sample");
  fireEvent.click(await screen.findByRole("tab", { name: "Trades" }));
  expect(screen.queryByText(/Total P&L/i) !== null).toBe(complete);
  expect(screen.getAllByText("+0.0012")).toHaveLength(complete ? 2 : 1);
});
