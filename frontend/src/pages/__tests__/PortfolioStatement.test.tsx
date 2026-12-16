import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { JournalAttribution } from "@/components/portfolio/JournalAttribution";
import { request } from "@/lib/api";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));

it("keeps the selected period and clears differences on edit", async () => {
  const scope = { version: "version1", start: "2026-12-07", end: "2026-12-10" };
  const api = vi.mocked(request);
  api.mockResolvedValueOnce({ ...scope, currency: "USD", twr: null, positions: [], curve: [], closing: 1206 })
    .mockResolvedValueOnce({ matched: false, checked: 8, differences: [
      { field: "qty.AAPL.US", journal: "8", statement: "9", difference: "-1" },
    ] });
  render(<JournalAttribution version={scope.version} />);
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
  const area = await screen.findByLabelText("Statement");
  expect((area as HTMLTextAreaElement).value).toContain("closing,\n");
  expect((area as HTMLTextAreaElement).value).not.toContain("1206");
  area.closest("details")!.open = true;
  fireEvent.change(area, { target: { value: "qty.AAPL.US,9" } });
  fireEvent.submit(area.closest("form")!);
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("qty.AAPL.US"));
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv: "qty.AAPL.US,9" });
  fireEvent.change(area, { target: { value: "qty.AAPL.US,8" } });
  expect(screen.queryByRole("status")).toBeNull();
});

it("marks the invalid FX row, submits the selected period and clears stale gains", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v2", start: "2026-12-08", end: "2026-12-09" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", converted_records: { HKD: 2, EUR: 3 }, opening_close: "2026-12-07", twr: null,
    positions: [], curve: [{ date: scope.start }, { date: scope.end }] })
    .mockRejectedValueOnce(new Error("journal_fx_invalid: expected 2026-12-08,positive_rate"))
    .mockResolvedValueOnce({ currency: "EUR", net: 50.7, fx_effect: 10.4, twr: 0.05, cash_fx: 3.25,
      positions: [{ symbol: "AAPL.US", price: 40.3, fees: 0, dividends: 0, fx_effect: 7.15, net: 47.45 }] });
  render(<JournalAttribution version={scope.version} />);
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
  const area = await screen.findByLabelText(/Add the reporting currency code/) as HTMLTextAreaElement;
  expect(screen.getByText("HKD → USD · 2")).toBeVisible();
  expect(screen.getByText("EUR → USD · 3")).toBeVisible();
  const template = "USD,\n2026-12-07,\n2026-12-08,\n2026-12-09,";
  expect(area.value).toBe(template);
  area.closest("details")!.open = true;
  fireEvent.submit(area.form!);
  expect(await screen.findByRole("alert")).toHaveTextContent(scope.start);
  expect(area.value.slice(area.selectionStart, area.selectionEnd)).toBe(scope.start + ",");
  const fx_csv = "USD,EUR\n2026-12-07,1.1\n2026-12-08,1.2\n2026-12-09,1.1";
  fireEvent.change(area, { target: { value: fx_csv } });
  fireEvent.submit(area.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("50.70");
  const translated = screen.getByRole("table", { name: /EUR/ });
  expect(translated).toHaveTextContent("AAPL.US");
  expect(translated).toHaveTextContent("7.15");
  expect(translated).toHaveTextContent("47.45");
  expect(translated).toHaveTextContent("Cash FX effect");
  expect(translated).toHaveTextContent("3.25");
  expect(api.mock.calls[2][0]).toBe("/api/portfolio/attribution/fx");
  expect(JSON.parse(String(api.mock.calls[2][1]?.body))).toEqual({ ...scope, fx_csv });
  fireEvent.change(area, { target: { value: template } });
  expect(screen.queryByRole("status")).toBeNull();
  expect(translated).not.toBeInTheDocument();
});

it("adds only session dates, preserves totals and shows the first daily discrepancy", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v3", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 12,
      daily: { sessions: 2, mismatched_sessions: 1, first_difference: scope.end },
      differences: [{ field: "daily.2026-12-08.closing_cash", journal: "924", statement: "920", difference: "4" }] })
    .mockRejectedValueOnce(new Error("statement_session_mismatch: 2026-12-07"));
  render(<JournalAttribution version={scope.version} />);
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value.replace("opening,", "opening,1000");
  fireEvent.change(box, { target: { value: totals } });
  const add = screen.getByRole("button", { name: /Add blank rows/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "daily,2026-12-07,,\ndaily,2026-12-08,,\n");
  expect(add).toBeDisabled();
  fireEvent.change(box, { target: { value: box.value.replace("07,,", "07,1019,499").replace("08,,", "08,1364,920") } });
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("First difference 2026-12-08");
  expect(screen.getByRole("status")).toHaveTextContent("2026-12-08 · Closing cash");
  fireEvent.change(box, { target: { value: totals + "daily,2026-12-08,1364,920" } });
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("alert")).toHaveTextContent("2026-12-07");
  expect(screen.queryByRole("status")).toBeNull();
});

it("adds independent holdings rows without copying positions and labels each quantity difference", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v4", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 12,
      daily: { fields: ["positions", "qty"], sessions: 2, mismatched_sessions: 1, first_difference: scope.start },
      differences: [{ field: "daily.2026-12-07.qty.AAPL.US", journal: "10", statement: "9", difference: "1" }] });
  render(<JournalAttribution version={scope.version} />);
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value;
  const add = screen.getByRole("button", { name: /Add holdings rows/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "holdings,2026-12-07,\nholdings,2026-12-08,\n");
  expect(add).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add blank rows/ })).toBeEnabled();
  const statement_csv = totals + "holdings,2026-12-07,1,AAPL.US,9\nholdings,2026-12-08,1,AAPL.US,8\n";
  fireEvent.change(box, { target: { value: statement_csv } });
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("2026-12-07 · AAPL.US · Quantity");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv });
  fireEvent.change(box, { target: { value: totals } });
  expect(screen.queryByRole("status")).toBeNull();
  expect(add).toBeEnabled();
});

it("checks closing position values separately without pre-filling the journal", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v4", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 12,
      daily: { fields: ["positions", "qty", "market_value"], sessions: 2, mismatched_sessions: 1, first_difference: scope.start },
      differences: [{ field: "daily.2026-12-07.market_value.AAPL.US", journal: "520.00", statement: "519.99", difference: "0.01" }] });
  render(<JournalAttribution version={scope.version} />);
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value;
  const add = screen.getByRole("button", { name: /Add quantities and values/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "valued,2026-12-07,\nvalued,2026-12-08,\n");
  expect(add).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add holdings rows/ })).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add blank rows/ })).toBeEnabled();
  const statement_csv = totals + "valued,2026-12-07,1,AAPL.US,10,519.99\nvalued,2026-12-08,1,AAPL.US,8,440\n";
  fireEvent.change(box, { target: { value: statement_csv } });
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("2026-12-07 · AAPL.US · Closing market value");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv });
  fireEvent.change(box, { target: { value: totals } });
  expect(screen.queryByRole("status")).toBeNull();
  expect(add).toBeEnabled();
});

it("previews a local file before submission and keeps manual input on invalid files", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v5", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null, curve: [] })
    .mockResolvedValueOnce({ matched: true, checked: 12, differences: [] });
  render(<JournalAttribution version={scope.version} />);
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  fireEvent.change(box, { target: { value: "opening,1000" } });
  const select = (data: BlobPart) => fireEvent.change(screen.getByLabelText(/Preview a statement CSV/), {
    target: { files: [new File([data], "statement.csv")] },
  });
  select("\ufeffopening,900\r\nfees,1");
  const preview = await screen.findByDisplayValue("opening,900 fees,1") as HTMLTextAreaElement;
  expect(preview.readOnly).toBe(true);
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.submit(preview.form!);
  await screen.findByRole("status");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv: "opening,900\nfees,1" });
  for (const bad of ["", "0".repeat(131073), new Uint8Array([255])]) {
    select(bad);
    await screen.findByRole("alert");
    expect(screen.queryByRole("status")).toBeNull();
    fireEvent.submit(box.form!);
    expect(api).toHaveBeenCalledTimes(2);
  }
  fireEvent.click(screen.getByText("Return to manual entry"));
  expect(box).toBeEnabled();
  expect(box.value).toBe("opening,1000");
});

it("separates transfers from investment results when navigating translated closes", async () => {
  const { SessionAttribution } = await import("@/components/portfolio/SessionAttribution");
  const curve = [
    { date: "2026-12-07", opening: 100, nav: 131, flow: 20, twr: 0.0917, cash_flow: 10, asset_flow: 10,
      fees: 1, price: 3, dividends: 2, net: 11, fx_effect: 7, opening_rate: "1.20", rate: "1.30" },
    { date: "2026-12-08", opening: 131, nav: 81, flow: -50, twr: 0.0917, cash_flow: -50, asset_flow: 0,
      fees: 0, price: 0, dividends: 0, net: 0, fx_effect: 0, opening_rate: "1.30", rate: "1.30" },
  ];
  const view = render(<SessionAttribution curve={curve} currency="USD" />);
  fireEvent.click(screen.getByText("Explain this day · USD"));
  expect(screen.getByText("Net investment P/L").parentElement).toHaveTextContent("0.00");
  expect(screen.getByText("Net cash flows").parentElement).toHaveTextContent("-50.00");
  fireEvent.change(screen.getByRole("slider"), { target: { value: "0" } });
  expect(screen.getByText("Net investment P/L").parentElement).toHaveTextContent("11.00");
  expect(screen.getByText("Fees").parentElement).toHaveTextContent("-1.00");
  expect(screen.getByText("1.20 → 1.30")).toBeVisible();
  expect(screen.getByText("Closing value").parentElement).toHaveTextContent("131.00");
  view.rerender(<SessionAttribution curve={curve.slice(1)} currency="USD" />);
  expect(screen.queryByRole("slider")).toBeNull();
  expect(screen.getByText("Closing value").parentElement).toHaveTextContent("81.00");
});

it("names the market and date of a missing close before displaying gains", async () => {
  vi.mocked(request).mockReset().mockRejectedValueOnce(new Error("journal_missing_close: hk 2025-07-04"));
  render(<JournalAttribution version="missing" />);
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
  const error = await screen.findByRole("alert");
  expect(error).toHaveTextContent("Missing closing balance");
  expect(error).toHaveTextContent("HK · 2025-07-04");
  expect(screen.queryByLabelText("Statement")).toBeNull();
});

it("compares daily buy and sell totals without copying the journal", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v6", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 13,
      daily: { fields: ["trade_groups"], sessions: 2, mismatched_sessions: 1, first_difference: scope.start },
      differences: [{ field: "daily.2026-12-07.sell.gross.AAPL.US", journal: "520.00", statement: "519.99", difference: "0.01" }] });
  render(<JournalAttribution version={scope.version} />);
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value;
  const add = screen.getByRole("button", { name: /Add trade rows/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "trades,2026-12-07,\ntrades,2026-12-08,\n");
  expect(add).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add holdings rows/ })).toBeEnabled();
  const statement_csv = totals + "trades,2026-12-07,1,AAPL.US,sell,10,519.99,1\ntrades,2026-12-08,0\n";
  fireEvent.change(box, { target: { value: statement_csv } });
  fireEvent.submit(box.form!);
  expect(await screen.findByRole("status")).toHaveTextContent("2026-12-07 · AAPL.US · Sell · Gross amount");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv });
});

it("checks repeated fills by exact price without filling in unknown days", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v7", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 13,
      daily: { fields: ["fill_count"], sessions: 2, mismatched_sessions: 1, first_difference: scope.start },
      differences: [{ field: "daily.2026-12-07.fill|AAPL.US|buy|4|49.9999|0.2", journal: "2", statement: "1", difference: "1" }] });
  render(<JournalAttribution version={scope.version} />);
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value;
  const add = screen.getByRole("button", { name: /Add fill rows/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "fills,2026-12-07,\nfills,2026-12-08,\n");
  expect(add).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add trade rows/ })).toBeEnabled();
  const statement_csv = totals + "fills,2026-12-07,1,AAPL.US,buy,4,49.9999,0.20\nfills,2026-12-08,0\n";
  fireEvent.change(box, { target: { value: statement_csv } });
  fireEvent.submit(box.form!);
  const result = await screen.findByRole("status");
  expect(result).toHaveTextContent("Fill count");
  expect(result).toHaveTextContent("AAPL.US · Buy");
  expect(result).toHaveTextContent("Price 49.9999 · Fee 0.2");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv });
});

it("checks dividend credits independently of trades and daily totals", async () => {
  const api = vi.mocked(request);
  api.mockReset();
  const scope = { version: "v7", start: "2026-12-07", end: "2026-12-08" };
  api.mockResolvedValueOnce({ ...scope, currency: "USD", positions: [], twr: null,
    curve: [{ date: scope.start, nav: 1019 }, { date: scope.end, nav: 1364 }] })
    .mockResolvedValueOnce({ matched: false, checked: 13,
      daily: { fields: ["credit_count"], sessions: 2, mismatched_sessions: 1, first_difference: scope.start },
      differences: [{ field: "daily.2026-12-07.credit|AAPL.US|12|0.2", journal: "2", statement: "1", difference: "1" }] });
  render(<JournalAttribution version={scope.version} />);
  const panel = screen.getByText("Journal attribution").closest("details")!;
  panel.open = true;
  fireEvent(panel, new Event("toggle"));
  const box = await screen.findByLabelText("Statement") as HTMLTextAreaElement;
  box.closest("details")!.open = true;
  const totals = box.value;
  const add = screen.getByRole("button", { name: /Add dividend rows/ });
  fireEvent.click(add);
  expect(box.value).toBe(totals + "credits,2026-12-07,\ncredits,2026-12-08,\n");
  expect(add).toBeDisabled();
  expect(screen.getByRole("button", { name: /Add trade rows/ })).toBeEnabled();
  const statement_csv = totals + "credits,2026-12-07,1,AAPL.US,12,0.20\ncredits,2026-12-08,0\n";
  fireEvent.change(box, { target: { value: statement_csv } });
  fireEvent.submit(box.form!);
  const result = await screen.findByRole("status");
  expect(result).toHaveTextContent("Dividend count");
  expect(result).toHaveTextContent("AAPL.US");
  expect(result).toHaveTextContent("Dividends 12 · Fee 0.2");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ ...scope, statement_csv });
});

it("identifies the conflicting valuation without exposing account identifiers", async () => {
  const { AttributionError } = await import("@/components/portfolio/SessionAttribution");
  const view = render(<AttributionError message="journal_conflicting_mark: us AAPL.US 2025-07-03" />);
  expect(view.container).toHaveTextContent("Closing prices differ across accounts");
  view.rerender(<AttributionError message="journal_conflicting_split: us AAPL.US 2025-07-03" />);
  expect(view.container).toHaveTextContent("Stock split ratios differ across accounts");
  expect(view.container.querySelector("bdi")).toHaveTextContent("US · AAPL.US · 2025-07-03");
});
