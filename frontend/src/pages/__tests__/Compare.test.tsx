import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Compare } from "../Compare";
import type { RunData } from "@/lib/api";

const apiMock = vi.hoisted(() => ({
  listRuns: vi.fn(),
  getRun: vi.fn(),
}));
const toastMock = vi.hoisted(() => ({ error: vi.fn() }));
const setOption = vi.hoisted(() => vi.fn());

vi.mock("@/lib/api", () => ({ api: apiMock }));
vi.mock("sonner", () => ({ toast: toastMock }));
vi.mock("@/lib/chart-lifecycle", () => ({
  mountChart: () => ({ chart: { setOption }, dispose: vi.fn() }),
}));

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
    setOption.mockClear();
    apiMock.listRuns.mockResolvedValue(runs);
  });

  it("disambiguates matching option summaries without changing run IDs or unique labels", async () => {
    const prefix = "x".repeat(40);
    apiMock.listRuns.mockResolvedValue([
      { ...runs[0], prompt: prefix + " A" },
      { ...runs[1], prompt: prefix + " B" },
      runs[2],
    ]);
    apiMock.getRun.mockResolvedValue({ status: "success" });
    render(<Compare />);
    const selectors = await screen.findAllByRole<HTMLSelectElement>("combobox");
    await waitFor(() => expect(selectors[0]).toHaveValue("old"));
    for (const select of selectors) {
      expect(Array.from(select.options).slice(1).map(o => [o.value, o.text])).toEqual([
        ["right", `[right] ${prefix}… (success)`],
        ["old", `[old] ${prefix}… (success)`],
        ["new", "New (success)"],
      ]);
    }
  });

  it("matches browser whitespace before shortening prompts and preserves the full title", async () => {
    const prompt = "MA  \t\r\n crossover";
    apiMock.listRuns.mockResolvedValue([
      { ...runs[0], prompt: "MA crossover" },
      { ...runs[1], prompt },
    ]);
    apiMock.getRun.mockResolvedValue({
      status: "success", equity_curve: [{ time: "2026-01-01", equity: 100, drawdown: 0 }],
    });
    render(<Compare />);
    const selectors = await screen.findAllByRole<HTMLSelectElement>("combobox");
    await waitFor(() => expect(setOption).toHaveBeenCalled());
    expect(selectors[0]).toHaveAttribute("title", prompt);
    expect(selectors.map(s => s.selectedOptions[0].text)).toEqual([
      "[old] MA crossover (success)", "[right] MA crossover (success)",
    ]);
    expect(setOption.mock.lastCall![0].legend.data).toEqual(["Baseline", "Compare"]);
  });

  it("reserves literal prompt labels even when two runs also share an ID suffix", async () => {
    apiMock.listRuns.mockResolvedValue([
      { ...runs[0], run_id: "first_2111cf", prompt: "Alpha" },
      { ...runs[1], run_id: "other_2111cf", prompt: "Alpha" },
      { ...runs[2], prompt: "[2111cf] Alpha" },
      { ...runs[2], run_id: "literal", prompt: "[first_2111cf] Alpha" },
    ]);
    apiMock.getRun.mockResolvedValue({ status: "success" });
    render(<Compare />);
    const [select] = await screen.findAllByRole<HTMLSelectElement>("combobox");
    await waitFor(() => expect(select).toHaveValue("other_2111cf"));
    const labels = Array.from(select.options).slice(1).map(o => o.text);
    expect(new Set(labels).size).toBe(4);
    expect(labels.slice(2)).toEqual(["[2111cf] Alpha (success)", "[first_2111cf] Alpha (success)"]);
  });

  it("puts the distinguishing part of timestamped IDs first in narrow selectors", async () => {
    const ids = ["20261222_095845_31_a12003", "20261222_095845_31_a12172"];
    apiMock.listRuns.mockResolvedValue(ids.map(run_id => ({ run_id, prompt: "Alpha", status: "success" })));
    apiMock.getRun.mockResolvedValue({ status: "success" });
    render(<Compare />);
    const [left, right] = await screen.findAllByRole<HTMLSelectElement>("combobox");
    await waitFor(() => expect(left).toHaveValue(ids[1]));
    expect(left.selectedOptions[0].text).toBe("[a12172] Alpha (success)");
    expect(right.selectedOptions[0].text).toBe("[a12003] Alpha (success)");
    fireEvent.click(screen.getByRole("button", { name: "Swap" }));
    expect(left).toHaveValue(ids[0]);
    expect(right).toHaveValue(ids[1]);
  });

  it("keeps legend and series names distinct when only the chart summaries collide", async () => {
    const prefix = "x".repeat(20);
    apiMock.listRuns.mockResolvedValue([
      { ...runs[0], prompt: prefix + " A" },
      { ...runs[1], prompt: prefix + " B" },
      runs[2],
    ]);
    apiMock.getRun.mockResolvedValue({
      status: "success", equity_curve: [{ time: "2026-01-01", equity: 100, drawdown: 0 }],
    });
    render(<Compare />);
    const selectors = await screen.findAllByRole("combobox");
    await waitFor(() => expect(setOption).toHaveBeenCalled());
    const option = () => setOption.mock.lastCall![0];
    expect(option().legend.data).toEqual(["Baseline", "Compare"]);
    expect(option().series.map((s: { name: string }) => s.name)).toEqual(option().legend.data);
    fireEvent.change(selectors[0], { target: { value: "new" } });
    await waitFor(() => expect(option().legend.data).toEqual(["New", prefix + "…"]));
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

    render(<Compare />);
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

    const { container } = render(<Compare />);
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

    render(<Compare />);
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

    render(<Compare />);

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

    render(<Compare />);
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
    render(<Compare />);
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

    render(<Compare />);

    expect(screen.getByRole("heading", { level: 1, name: "Strategy Comparison" })).toHaveClass("text-2xl", "font-semibold");
    expect(await screen.findByText("Better:")).toHaveClass("sr-only");
    expect(screen.getByText("Worse:")).toHaveClass("sr-only");
    expect(screen.getByText("\u2191")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByText("\u2193")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByRole("table").parentElement).toHaveClass("overflow-x-auto");
  });
});
