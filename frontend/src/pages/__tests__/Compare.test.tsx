import { MemoryRouter } from "react-router";
vi.mock("@/hooks/useChartLifecycle", () => ({ useChartLifecycle: vi.fn() }));
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Compare } from "../Compare";
import type { RunData } from "@/lib/api";

const apiMock = vi.hoisted(() => ({
  listRuns: vi.fn(),
  getRun: vi.fn(),
}));
const toastMock = vi.hoisted(() => ({ error: vi.fn() }));

vi.mock("@/lib/api", () => ({ api: apiMock }));
vi.mock("sonner", () => ({ toast: toastMock }));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const runs = [
  { run_id: "right", prompt: "Right", status: "success" },
  { run_id: "old", prompt: "Old", status: "success" },
  { run_id: "new", prompt: "New", status: "success" },
];

describe("Compare page", () => {
  beforeEach(() => {
    apiMock.listRuns.mockReset();
    apiMock.getRun.mockReset();
    toastMock.error.mockReset();
    apiMock.listRuns.mockResolvedValue(runs);
  });

  it("preserves a pinned report outside the latest list, even on swap", async () => {
    apiMock.listRuns.mockResolvedValueOnce([runs[0], { ...runs[1], total_return: 0 }]);
    apiMock.getRun.mockResolvedValue({ metrics: { sharpe: 1 } });
    render(<MemoryRouter initialEntries={["/compare?baseline=pinned&version=v1&report_sha256=verified"]}><Compare /></MemoryRouter>);
    const selectors = screen.getAllByRole("combobox");
    expect(selectors[0]).toHaveValue("pinned");
    await waitFor(() => expect(selectors[1]).toHaveValue("old"));
    fireEvent.click(screen.getByRole("button", { name: /swap/i }));
    await waitFor(() => expect(selectors[1]).toHaveValue("pinned"));
    expect(apiMock.getRun.mock.calls.filter(([id]) => id === "pinned")).toEqual(
      Array(2).fill(["pinned", { version: "v1", report_sha256: "verified" }]),
    );
    expect(apiMock.getRun).toHaveBeenCalledWith("old", undefined);
  });

  it("defaults to measured runs including zero while leaving incomplete reports selectable", async () => {
    apiMock.listRuns.mockResolvedValueOnce([
      { ...runs[0], status: "failed", sharpe: 3 }, runs[1],
      { ...runs[2], total_return: 0 }, { ...runs[0], run_id: "other", status: "completed", sharpe: 1 },
    ]);
    apiMock.getRun.mockResolvedValue({ status: "success" });
    render(<Compare />, { wrapper: MemoryRouter });
    await waitFor(() => expect(screen.getAllByRole("combobox").map(select => (select as HTMLSelectElement).value))
      .toEqual(["other", "new"]));
    expect(screen.getAllByRole("option", { name: /Old/ })).toHaveLength(2);
  });

  it("keeps curve-only results visible without asking for another selection", async () => {
    apiMock.getRun.mockResolvedValue({ equity_curve: [{ time: "2026-01-02", equity: 100 }] });
    render(<Compare />, { wrapper: MemoryRouter });
    expect(await screen.findByText(/Only available results/)).toBeVisible();
    expect(screen.queryByText(/Select two runs/)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("distinguishes a blank report from measured zero", async () => {
    apiMock.getRun.mockImplementation(async (id: string) => ({ metrics: { sharpe: id === "right" ? 0 : " " } }));
    render(<Compare />, { wrapper: MemoryRouter });
    expect(await screen.findByText(/no comparison data/)).toBeVisible();
    expect(screen.getByText("0.000")).toBeVisible();
  });

  it.each([0, 1])("keeps side %s's newest result when an older request resolves later", async (side) => {
    const previousId = side === 0 ? "old" : "right";
    const oldRequest = deferred<RunData>();
    const newRequest = deferred<RunData>();
    apiMock.getRun.mockImplementation((runId: string) => {
      if (runId === previousId) return oldRequest.promise;
      if (runId === "new") return newRequest.promise;
      return Promise.resolve({ status: "success", run_id: runId });
    });

    render(<Compare />, { wrapper: MemoryRouter });
    const selectors = await screen.findAllByRole("combobox");
    await waitFor(() => expect(selectors[side]).toHaveValue(previousId));
    fireEvent.change(selectors[side], { target: { value: "new" } });

    await act(async () => {
      newRequest.resolve({ status: "success", run_id: "new", metrics: { total_return: 0.3 } });
      await newRequest.promise;
    });
    expect(await screen.findByText("30.00%")).toBeInTheDocument();

    await act(async () => {
      oldRequest.resolve({ status: "success", run_id: previousId, metrics: { total_return: 0.1 } });
      await oldRequest.promise;
    });

    expect(screen.getByText("30.00%")).toBeInTheDocument();
    expect(screen.queryByText("10.00%")).not.toBeInTheDocument();
  });

  it.each([0, 1])("ignores side %s's older error and keeps loading its current selection", async (side) => {
    const previousId = side === 0 ? "old" : "right";
    const oldRequest = deferred<RunData>();
    const newRequest = deferred<RunData>();
    apiMock.getRun.mockImplementation((runId: string) => {
      if (runId === previousId) return oldRequest.promise;
      if (runId === "new") return newRequest.promise;
      return Promise.resolve({ status: "success", run_id: runId });
    });

    const { container } = render(<Compare />, { wrapper: MemoryRouter });
    const selectors = await screen.findAllByRole("combobox");
    await waitFor(() => expect(selectors[side]).toHaveValue(previousId));
    fireEvent.change(selectors[side], { target: { value: "new" } });

    await act(async () => {
      oldRequest.reject(new Error("old request failed"));
      await oldRequest.promise.catch(() => undefined);
    });

    expect(toastMock.error).not.toHaveBeenCalled();
    expect(container.querySelector(".animate-pulse")).toBeInTheDocument();
    expect(screen.queryByText("Select two runs to compare their metrics.")).not.toBeInTheDocument();

    await act(async () => {
      newRequest.resolve({ status: "success", run_id: "new", metrics: { total_return: 0.2 } });
      await newRequest.promise;
    });
    expect(await screen.findByText("20.00%")).toBeInTheDocument();
  });

  it.each([0, 1])("clears side %s without invalidating the other side's pending request", async (side) => {
    const clearedId = side === 0 ? "old" : "right";
    const remainingId = side === 0 ? "right" : "old";
    const clearedRequest = deferred<RunData>();
    const remainingRequest = deferred<RunData>();
    apiMock.getRun.mockImplementation((runId: string) =>
      runId === clearedId ? clearedRequest.promise : remainingRequest.promise,
    );

    render(<Compare />, { wrapper: MemoryRouter });
    const selectors = await screen.findAllByRole("combobox");
    await waitFor(() => expect(selectors[side]).toHaveValue(clearedId));
    fireEvent.change(selectors[side], { target: { value: "" } });

    await act(async () => {
      remainingRequest.resolve({ status: "success", run_id: remainingId, metrics: { total_return: 0.2 } });
      await remainingRequest.promise;
    });
    expect(await screen.findByText("20.00%")).toBeInTheDocument();

    await act(async () => {
      clearedRequest.resolve({ status: "success", run_id: clearedId, metrics: { total_return: 0.4 } });
      await clearedRequest.promise;
    });
    expect(screen.queryByText("40.00%")).not.toBeInTheDocument();
    expect(screen.getByText("20.00%")).toBeInTheDocument();
    expect(selectors[side]).toHaveValue("");
    expect(toastMock.error).not.toHaveBeenCalled();
  });

  it.each([
    [-0.3, "-20.00%", "Worse:"],
    [0, "+10.00%", "Better:"],
    [-0.1, "0.00%", null],
  ])("compares signed drawdown of %s against -0.1", async (rightDrawdown, delta, verdict) => {
    apiMock.getRun.mockImplementation((runId: string) => Promise.resolve({
      status: "success",
      run_id: runId,
      metrics: { max_drawdown: runId === "right" ? rightDrawdown : -0.1 },
    }));

    render(<Compare />, { wrapper: MemoryRouter });

    expect(await screen.findByText(delta)).toBeInTheDocument();
    if (verdict) {
      expect(screen.getByText(verdict)).toHaveClass("sr-only");
    } else {
      expect(screen.queryByText(/^(Better|Worse):$/)).not.toBeInTheDocument();
    }
  });

  it.each([
    {
      name: "explicit null alias",
      leftMetrics: { total_return: 0.1, annual_return: null },
      rightMetrics: { total_return: 0.1, annual_return: 0.04 },
      value: "—",
      delta: "—",
      verdict: null,
    },
    {
      name: "explicit null canonical key",
      leftMetrics: { total_return: 0.1, annualized_return: null },
      rightMetrics: { total_return: 0.1, annualized_return: 0.04 },
      value: "—",
      delta: "—",
      verdict: null,
    },
    {
      name: "missing key",
      leftMetrics: { total_return: 0.1 },
      rightMetrics: { total_return: 0.1, annual_return: 0.04 },
      value: "—",
      delta: "—",
      verdict: null,
    },
    {
      name: "numeric zero alias",
      leftMetrics: { total_return: 0.1, annual_return: 0 },
      rightMetrics: { total_return: 0.1, annual_return: 0.04 },
      value: "0.00%",
      delta: "+4.00%",
      verdict: "Better:",
    },
  ])("treats an annualized return of $name correctly", async ({ leftMetrics, rightMetrics, value, delta, verdict }) => {
    apiMock.getRun.mockImplementation((runId: string) => Promise.resolve({
      status: "success",
      run_id: runId,
      metrics: runId === "right" ? rightMetrics : leftMetrics,
    }));

    render(<Compare />, { wrapper: MemoryRouter });
    const row = (await screen.findByText("Annualized Return")).closest("tr");
    expect(row).not.toBeNull();

    const cells = Array.from(row!.querySelectorAll("td")).map((cell) => cell.textContent);
    expect(cells[0]).toBe("Annualized Return");
    expect(cells[1]).toBe(value);
    expect(cells[2]).toBe("4.00%");
    if (verdict) {
      expect(cells[3]).toContain(delta);
      expect(cells[3]).toContain(verdict);
    } else {
      expect(cells[3]).toBe(delta);
      expect(row!.querySelector(".sr-only")).toBeNull();
      expect(row!.textContent).not.toContain("0.00%");
      expect(row!.textContent).not.toContain("+4.00%");
    }
  });

  it.each([null, 0])("distinguishes unavailable Sortino from measured zero (%s)", async (sortino) => {
    apiMock.getRun.mockImplementation((id: string) => Promise.resolve({
      status: "success", run_id: id, metrics: { total_return: 0.1, sortino: id === "right" ? 1 : sortino },
    }));
    render(<Compare />, { wrapper: MemoryRouter });
    const row = (await screen.findByText("Sortino Ratio")).closest("tr")!;
    expect(row.cells[1].textContent).toBe(sortino === null ? "—" : "0.000");
    expect(row.cells[3].textContent).toContain(sortino === null ? "—" : "Better:");
    if (sortino === null) expect(row.querySelector(".sr-only")).toBeNull();
  });

  it("localizes the title and gives metric deltas non-color verdicts", async () => {
    apiMock.getRun.mockImplementation((runId: string) => Promise.resolve({
      status: "success",
      run_id: runId,
      metrics: runId === "right"
        ? { total_return: 0.2, volatility: 0.2 }
        : { total_return: 0.1, volatility: 0.1 },
    }));

    render(<Compare />, { wrapper: MemoryRouter });

    expect(screen.getByRole("heading", { level: 1, name: "Strategy Comparison" })).toHaveClass("text-2xl", "font-semibold");
    expect(await screen.findByText("Better:")).toHaveClass("sr-only");
    expect(screen.getByText("Worse:")).toHaveClass("sr-only");
    expect(screen.getByText("\u2191")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByText("\u2193")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByRole("table").parentElement).toHaveClass("overflow-x-auto");
  });

  it("shows profit factor and P/L ratio as distinct metrics", async () => {
    apiMock.getRun.mockImplementation((runId: string) => Promise.resolve({
      status: "success",
      run_id: runId,
      metrics: runId === "right"
        ? { profit_factor: 3.0, profit_loss_ratio: 2.0 }
        : { profit_factor: 1.5, profit_loss_ratio: 4.0 },
    }));

    render(<Compare />, { wrapper: MemoryRouter });
    const profitFactor = (await screen.findByText("Profit Factor")).closest("tr")!;
    const profitLossRatio = (await screen.findByText("P/L Ratio")).closest("tr")!;
    const pfCells = Array.from(profitFactor.querySelectorAll("td")).map((cell) => cell.textContent);
    const plCells = Array.from(profitLossRatio.querySelectorAll("td")).map((cell) => cell.textContent);

    expect(pfCells.slice(0, 3)).toEqual(["Profit Factor", "1.500", "3.000"]);
    expect(pfCells[3]).toContain("+1.500");
    expect(plCells.slice(0, 3)).toEqual(["P/L Ratio", "4.000", "2.000"]);
    expect(plCells[3]).toContain("-2.000");
  });

  it("does not present an options P/L ratio as profit factor", async () => {
    apiMock.getRun.mockImplementation((runId: string) => Promise.resolve({
      status: "success",
      run_id: runId,
      metrics: { profit_loss_ratio: runId === "right" ? 1.0 : 2.0 },
    }));

    render(<Compare />, { wrapper: MemoryRouter });
    const profitFactor = (await screen.findByText("Profit Factor")).closest("tr")!;
    expect(Array.from(profitFactor.querySelectorAll("td")).map((cell) => cell.textContent)).toEqual([
      "Profit Factor", "\u2014", "\u2014", "\u2014",
    ]);
    const profitLossRatio = (await screen.findByText("P/L Ratio")).closest("tr")!;
    const cells = Array.from(profitLossRatio.querySelectorAll("td")).map((cell) => cell.textContent);
    expect(cells.slice(0, 3)).toEqual(["P/L Ratio", "2.000", "1.000"]);
    expect(cells[3]).toContain("-1.000");
  });

  it("translates metric rows when the UI language changes while Compare is open", async () => {
    const i18n = (await import("@/i18n")).default;
    apiMock.getRun.mockImplementation((runId: string) => Promise.resolve({
      status: "success",
      run_id: runId,
      metrics: { total_return: 0.1, profit_loss_ratio: 2.0 },
    }));
    render(<Compare />, { wrapper: MemoryRouter });
    expect(await screen.findByText("Total Return")).toBeInTheDocument();

    const previous = i18n.language;
    try {
      await act(async () => {
        await i18n.changeLanguage("zh-CN");
      });
      expect(await screen.findByText("总收益率")).toBeInTheDocument();
      expect(screen.getByText("盈亏比")).toBeInTheDocument();
      expect(screen.queryByText("Total Return")).not.toBeInTheDocument();
    } finally {
      await act(async () => {
        await i18n.changeLanguage(previous);
      });
    }
  });
});

it("uses only common closes for interval changes and keeps the full-run metrics", async () => {
  apiMock.listRuns.mockResolvedValue(runs);
  apiMock.getRun.mockImplementation(async (id: string) => ({
    run_id: id, status: "success", metrics: { total_return: 0.41 },
    equity_curve: (id === "right" ? [100, 999, 110, 121] : [100, "", 120, 120]).map((equity, i) => ({
      time: "2026-01-0" + (i + 1), equity, drawdown: 0,
    })),
  }));
  render(<Compare />, { wrapper: MemoryRouter });
  const start = await screen.findByRole("slider", { name: "Start date" });
  expect(screen.getByText(/3 aligned observations/)).toBeVisible();
  expect(screen.getByText("+1.00")).toBeVisible();
  fireEvent.change(start, { target: { value: "1" } });
  expect(start).toHaveAttribute("aria-valuetext", "2026-01-03");
  expect(screen.getByText("+10.00%")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Raw" }));
  expect(screen.getByText("+10.00")).toBeVisible();
  expect(screen.getAllByText("41.00%")).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "Full period" }));
  expect(screen.getByText("+1.00")).toBeVisible();
});
