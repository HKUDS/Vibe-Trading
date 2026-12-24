import * as downloads from "@/lib/download";
import { setBarTimeMode } from "@/lib/barTime";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router";
import { Reports } from "../Reports";

const apiMock = vi.hoisted(() => ({
  reports: vi.fn(), reportFile: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  api: apiMock,
}));

describe("Reports page", () => {
  // Load the real Markdown renderer outside the DOM assertion's retry window.
  beforeAll(async () => { await import("../ReportPreview"); });

  beforeEach(() => {
    // jsdom has the element but no modal methods.
    HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event("close")); };
    apiMock.reports.mockReset();
    apiMock.reportFile.mockReset();
  });

  afterEach(() => {
    Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
    Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
    vi.unstubAllGlobals();
    setBarTimeMode("local");
  });

  it("gives a first-time user an actionable path to create a backtest", async () => {
    apiMock.reports.mockResolvedValue(page([]));
    render(<Reports />, { wrapper: MemoryRouter });
    expect(await screen.findByText("No reports yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Start with the research assistant" })).toHaveAttribute("href", "/");
  });

  const row = {
    source: "backtest", run_id: "old-report", variant: "child", version: "abc", report_sha256: "def",
    status: "unknown", created_at: "2026-06-01T00:00:00Z", prompt: "Old report",
    codes: ["MSFT"], total_return: 0, sharpe: null, parts: ["metrics", "equity"],
  };
  function page(items: unknown[]) {
    return {items, total: items.length, statuses: ["unknown"], errors: []};
  }

  it("opens comparison with the reviewed version of this backtest", async () => {
    apiMock.reports.mockResolvedValue(page([{ ...row, variant: "", status: "success" }]));
    render(<Reports />, { wrapper: MemoryRouter });
    expect(await screen.findByRole("link", { name: /compare/i })).toHaveAttribute("href",
      "/compare?version=abc&report_sha256=def&baseline=old-report");
  });

  it("names exports by instrument and selected version without including the prompt", async () => {
    const save = vi.spyOn(downloads, "downloadBlob").mockImplementation(() => {});
    try {
      apiMock.reports.mockResolvedValue(page([{ ...row, codes: ["BTC/USDT"] }]));
      const file = new Blob(["metrics"]);
      apiMock.reportFile.mockResolvedValue(file);
      render(<Reports />, { wrapper: MemoryRouter });
      fireEvent.click(await screen.findByRole("button", { name: "Export" }));
      await waitFor(() => expect(save).toHaveBeenCalledWith(file, "backtest-BTC_USDT-old-report-child-abc-metrics.csv", 1000));
    } finally {
      save.mockRestore();
    }
  });

  it("distinguishes warmup, evaluation and actual observations", async () => {
    apiMock.reports.mockResolvedValue(page([{ ...row,
      start_date: "2024-11-01", evaluation_start_date: "2025-01-01", end_date: "2025-01-05",
      observed_period: ["2025-01-02", "2025-01-03"],
    }]));
    render(<Reports />, { wrapper: MemoryRouter });
    expect(await screen.findByText("Data period: 2024-11-01 – 2025-01-05")).toBeVisible();
    expect(screen.getByText("Evaluation window: 2025-01-01 – 2025-01-05")).toBeVisible();
    expect(screen.getByText("Evaluated observations: 2025-01-02 – 2025-01-03")).toBeVisible();
  });

  it("uses the selected clock for intraday ranges and leaves daily dates intact", async () => {
    setBarTimeMode("exchange");
    apiMock.reports.mockResolvedValue(page([{ ...row,
      start_date: "2026-01-05T09:30:00-05:00", end_date: "2026-01-06",
    }]));
    render(<Reports />, { wrapper: MemoryRouter });
    expect(await screen.findByText(/2026-01-05 09:30 UTC-5/)).toHaveTextContent("2026-01-06");
  });

  it("keeps zero distinct from missing metrics and opens the exact selected child", async () => {
    apiMock.reports.mockResolvedValue(page([row]));
    render(<Reports />, { wrapper: MemoryRouter });
    expect(await screen.findByText("Old report")).toBeVisible();
    expect(screen.getByRole("link", {name: "Full Report"})).toHaveAttribute("href",
      "/runs/old-report?version=abc&report_sha256=def&variant=child");
    expect(screen.getByText(/0\.00%/)).toBeVisible();
    expect(screen.getByText("-")).toBeVisible();
    expect(screen.getByRole("combobox", { name: "Status" })).toBeInTheDocument();
    apiMock.reportFile.mockRejectedValue(new Error("409"));
    fireEvent.change(screen.getByRole("combobox", {name: "Export"}), {target: {value: "equity"}});
    fireEvent.click(screen.getByRole("button", {name: "Export"}));
    expect(await screen.findByText(/Export failed/)).toBeVisible();
    expect(apiMock.reportFile).toHaveBeenCalledWith(row, "equity");
  });

  async function openPreview(report = { ...row, source: "agent", parts: ["pdf"] }) {
    apiMock.reports.mockResolvedValue(page([report]));
    render(<Reports />, { wrapper: MemoryRouter });
    const button = await screen.findByRole("button", { name: "Preview" });
    fireEvent.click(button);
    return button;
  }

  it("previews only the selected version and skips embedded HTML and images", async () => {
    const report = { ...row, source: "desk", parts: ["markdown"] };
    apiMock.reportFile.mockResolvedValue({ text: async () => "# Findings\n\n![external](https://example.org/test.png)\n\n<script>bad()</script>" });
    await openPreview(report);
    expect(await screen.findByRole("heading", { name: "Findings" })).toBeVisible();
    expect(apiMock.reportFile).toHaveBeenCalledWith(report, "markdown", expect.any(AbortSignal));
    expect(screen.getByRole("dialog").querySelector("img,script")).toBeNull();
  });

  it("releases the PDF URL on close and rejects a non-PDF on reopen", async () => {
    const revoke = vi.fn();
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL = () => "blob:report";
      static revokeObjectURL = revoke;
    });
    apiMock.reportFile.mockResolvedValueOnce({ slice: () => ({ text: async () => "%PDF-" }) })
      .mockResolvedValueOnce({ slice: () => ({ text: async () => "<html" }) });
    const button = await openPreview();
    expect(await screen.findByRole("link", { name: /PDF/ })).toHaveAttribute("href", "blob:report");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(revoke).toHaveBeenCalledWith("blob:report");
    fireEvent.click(button);
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.queryByRole("link", { name: /PDF/ })).toBeNull();
  });

  it("aborts a pending preview when the dialog closes", async () => {
    apiMock.reportFile.mockReturnValue(new Promise(() => {}));
    await openPreview();
    fireEvent.click(await screen.findByRole("button", { name: "Close" }));
    await waitFor(() => expect(apiMock.reportFile.mock.calls[0][2].aborted).toBe(true));
  });

  it("pins a Desk report when opening its detail view", async () => {
    apiMock.reports.mockResolvedValue(page([{...row, source: "desk", variant: "", report_sha256: null, parts: ["markdown"]}]));
    render(<Reports />, {wrapper: MemoryRouter});
    expect(await screen.findByRole("link", {name: "Full Report"})).toHaveAttribute("href", "/desk/runs/old-report?version=abc");
  });

  it("returns to the last available page when evidence is withdrawn", async () => {
    apiMock.reports.mockResolvedValueOnce({...page([row]), total: 31})
      .mockResolvedValueOnce({...page([]), total: 1})
      .mockResolvedValueOnce(page([{...row, prompt: "Still available"}]));
    render(<Reports />, { wrapper: MemoryRouter });
    fireEvent.click(await screen.findByRole("button", {name: "Next"}));
    expect(await screen.findByText("Still available")).toBeVisible();
    expect(apiMock.reports.mock.calls.map(([q]) => q.get("offset"))).toEqual(["0", "30", "0"]);
  });

  it("filters across pages and resets the offset before querying", async () => {
    apiMock.reports.mockImplementation(async (q: URLSearchParams) => {
      if (q.get("search") === "MSFT" && q.get("offset") === "0") return page([row]);
      if (q.get("offset") === "30") return {...page([{...row, prompt: "Page two"}]), total: 31};
      return {...page([{...row, prompt: "Page one"}]), total: 31};
    });
    render(<Reports />, { wrapper: MemoryRouter });
    await screen.findByText("Page one");
    fireEvent.click(screen.getByRole("button", {name: "Next"}));
    await screen.findByText("Page two");
    fireEvent.change(screen.getByRole("textbox", {name: "Search"}), {target: {value: "MSFT"}});
    await screen.findByText("Old report");
    expect(screen.queryByText("Page two")).toBeNull();
  });

  it("restores filters and page on return, but reloads the current versions", async () => {
    function Detail() {
      const location = useLocation();
      const navigate = useNavigate();
      return <button onClick={() => navigate(-1)}>Back {location.search}</button>;
    }
    let revision = "first";
    apiMock.reports.mockImplementation(async (q: URLSearchParams) => ({
      ...page([{ ...row, prompt: `${q.get("search") || "all"} ${q.get("offset")} ${revision}` }]),
      total: 31,
    }));
    render(<MemoryRouter initialEntries={["/reports"]}>
      <Routes>
        <Route path="/reports" element={<Reports />} />
        <Route path="/runs/:id" element={<Detail />} />
      </Routes>
    </MemoryRouter>);
    await screen.findByText("all 0 first");
    fireEvent.change(screen.getByRole("textbox"), {target: {value: "MSFT"}});
    await screen.findByText("MSFT 0 first");
    fireEvent.click(screen.getByRole("button", {name: "Next"}));
    await screen.findByText("MSFT 30 first");
    fireEvent.click(screen.getByRole("link", {name: "Full Report"}));
    const back = await screen.findByRole("button", {name: /Back/});
    expect(back).not.toHaveTextContent("MSFT");
    revision = "updated";
    fireEvent.click(back);
    expect(await screen.findByText("MSFT 30 updated")).toBeVisible();
    expect(screen.getByRole("textbox")).toHaveValue("MSFT");
  });

  it("blocks reversed dates locally and clears the filters within the selected source", async () => {
    apiMock.reports.mockResolvedValue(page([row]));
    render(<Reports />, {wrapper: MemoryRouter});
    await screen.findByText("Old report");
    fireEvent.click(screen.getByRole("button", { name: "Backtest" }));
    fireEvent.change(screen.getByLabelText("Start date"), {target: {value: "2026-05-30"}});
    const count = apiMock.reports.mock.calls.length;
    fireEvent.change(screen.getByLabelText("End date"), {target: {value: "2026-05-10"}});
    expect(await screen.findByRole("alert")).toHaveTextContent("Choose an end date");
    expect(apiMock.reports).toHaveBeenCalledTimes(count);
    expect(screen.queryByText("Old report")).toBeNull();
    fireEvent.click(screen.getByRole("button", {name: "Clear filters"}));
    expect(await screen.findByText("Old report")).toBeVisible();
    const [params] = apiMock.reports.mock.calls.at(-1)!;
    expect(params.get("source")).toBe("backtest");
    expect(params.has("since")).toBe(false);
    expect(params.has("until")).toBe(false);
  });

  it("uses server-side source filtering for reports without metrics", async () => {
    apiMock.reports.mockImplementation(async (q: URLSearchParams) => q.get("source") === "agent"
      ? page([{...row, prompt: "Memo", source: "agent", parts: ["pdf"]}]) : page([]));
    render(<Reports />, { wrapper: MemoryRouter });
    await screen.findByText("No reports yet");
    fireEvent.click(screen.getByRole("button", {name: "Agent"}));
    expect(await screen.findByText("Memo")).toBeInTheDocument();
    expect(screen.getByRole("option", {name: "PDF"})).toBeVisible();
  });
});
