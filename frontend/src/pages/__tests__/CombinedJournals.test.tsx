import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { CombinedJournals } from "@/components/portfolio/CombinedJournals";
import { request, type PersonalVersion } from "@/lib/api";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));

it("keeps the complete journal identity available behind the short label", () => {
  const rows = ["source-a", "source-b"].map(source_id => ({
    market: "us", source_id, version: "1234567890" + source_id, through: "2025-07-07",
  })) as PersonalVersion[];
  render(<CombinedJournals rows={rows} />);
  expect(screen.getByTitle("source-b / 1234567890source-b")).toHaveTextContent("Journal 2 · US");
  const details = screen.getAllByText("Source and version");
  const identity = screen.getByText("source-b / 1234567890source-b");
  expect(identity).not.toBeVisible();
  fireEvent.click(screen.getByText("Combine journals", { selector: "summary" }));
  fireEvent.click(details[1]);
  expect(identity).toBeVisible();
  expect(screen.getByText("source-a / 1234567890source-a")).not.toBeVisible();
  for (const box of screen.getAllByRole("checkbox")) expect(box).not.toBeChecked();
});

it("keeps the FX template only for its accounts and clears stale totals on edit", async () => {
  const rows = ["us", "hk", "us"].map((market, i) => ({
    market, source_id: market, version: String(i), through: "2025-07-07",
  })) as PersonalVersion[];
  const template = "USD,HKD\n2025-07-03,\n2025-07-04,\n2025-07-07,";
  const api = vi.mocked(request);
  const report = { status: "ok", accounts: [], currency: "USD", net: 5, cash_fx: -1,
    positions: [{ market: "us", symbol: "SPY.US", price: 4, dividends: 3, fees: 1, fx_effect: 0, net: 6 }], curve: [
      { date: "2025-07-03", nav: 200, closed: [] }, { date: "2025-07-04", nav: 188.8, closed: ["us"] },
      { date: "2025-07-07", nav: 225, closed: [] },
    ] };
  api.mockResolvedValueOnce({ status: "rates_required", template }).mockResolvedValueOnce(report);
  const { container } = render(<CombinedJournals rows={rows} />);
  container.querySelector("details")!.open = true;
  const [us, hk, duplicate] = screen.getAllByRole("checkbox");
  fireEvent.click(us);
  expect((duplicate as HTMLInputElement).disabled).toBe(true);
  fireEvent.click(hk);
  const submit = screen.getByRole("button");
  fireEvent.click(submit);
  const area = await screen.findByRole("textbox") as HTMLTextAreaElement;
  expect(area.value).toBe(template);
  const csv = template.replaceAll(/,$/gm, ",0.125");
  fireEvent.change(area, { target: { value: csv } });
  fireEvent.click(submit);
  const slider = await screen.findByRole("slider");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({ currency: "USD", versions: ["0", "1"], fx_csv: csv, account_breakdown: true });
  expect(screen.getByText("US · SPY.US")).toBeVisible();
  expect(screen.getByText("Cash FX effect").parentElement).toHaveTextContent("-1.00");
  fireEvent.change(slider, { target: { value: "1" } });
  expect(slider.getAttribute("aria-valuetext")).toContain("prior balances: US");
  api.mockResolvedValueOnce({ ...report, net: 6, daily_detail: {
    date: "2025-07-04", net: -18, accounts: [],
  } });
  fireEvent.click(screen.getByRole("button", { name: /Explain this day/ }));
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByText(/-18.00/)).toBeNull();
  api.mockResolvedValueOnce({ ...report, daily_detail: {
    date: "2025-07-04", net: -21.2, cash_fx: -22.2,
    positions: [{ market: "hk", symbol: "02800.HK", price: 0, dividends: 1, fees: 0, fx_effect: 0, net: 1 }],
    accounts: [{ version: "0", market: "us", native_currency: "USD",
      source_opening: "2025-07-03", source_close: "2025-07-03", native_opening: "95", native_closing: "100",
      opening_rate: "1", closing_rate: "1" }],
  } });
  fireEvent.click(screen.getByRole("button", { name: /Explain this day/ }));
  expect((await screen.findByTitle("100")).parentElement?.textContent).toContain("2025-07-03 · 100.00 USD × 1");
  expect(screen.getByText("HK · 02800.HK")).toBeVisible();
  expect(screen.getByText("Cash FX effect").parentElement).toHaveTextContent("-22.20");
  expect(screen.queryByText("US · SPY.US")).toBeNull();
  expect(JSON.parse(String(api.mock.calls[3][1]?.body))).toMatchObject({ detail_date: "2025-07-04", fx_csv: csv });
  fireEvent.change(slider, { target: { value: "0" } });
  expect(screen.queryByTitle("100")).toBeNull();
  expect(screen.queryByText("HK · 02800.HK")).toBeNull();
  expect(screen.getByText("US · SPY.US")).toBeVisible();
  expect((screen.getByRole("button", { name: /Explain this day/ }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(area, { target: { value: template } });
  expect(screen.queryByRole("slider")).toBeNull();
  fireEvent.click(hk);
  expect(screen.queryByRole("textbox")).toBeNull();
});

it("distinguishes an unfunded day from a measured zero return", async () => {
  const { ReturnPeriods } = await import("@/components/portfolio/ReturnPeriods");
  render(<ReturnPeriods periods={[
    { start: "2025-07-08", end: "2025-07-08", sessions: 1, funded: false },
    { start: "2025-07-09", end: "2025-07-11", sessions: 3, funded: true, twr: 0, max_drawdown: -.05 },
  ]} />);
  expect(screen.getByRole("region", { name: "Time-weighted return" })).toHaveAttribute("tabindex", "0");
  expect(screen.getByText("Zero capital").closest("tr")?.textContent).toContain("2025-07-08");
  const row = screen.getByText("2025-07-09 – 2025-07-11").closest("tr");
  expect(row?.textContent).toContain("0%-5%");
});

it("keeps a full loss visible beside the return on newly deposited capital", async () => {
  const rows = ["left", "right"].map(version => ({
    market: "us", source_id: version, version, through: "2025-07-08",
  })) as PersonalVersion[];
  vi.mocked(request).mockResolvedValueOnce({
    status: "ok", currency: "USD", accounts: [], net: 18, opening: 2, twr: null, max_drawdown: null,
    curve: [
      { date: "2025-07-03", nav: 2, closed: [] },
      { date: "2025-07-07", nav: 0, closed: [] },
      { date: "2025-07-08", nav: 220, closed: [] },
    ],
    return_periods: [
      { start: "2025-07-07", end: "2025-07-07", sessions: 1, funded: true, twr: -1, max_drawdown: -1 },
      { start: "2025-07-08", end: "2025-07-08", sessions: 1, funded: true, twr: .1, max_drawdown: 0 },
    ],
  });
  const { container } = render(<CombinedJournals rows={rows} />);
  container.querySelector("details")!.open = true;
  for (const box of screen.getAllByRole("checkbox")) fireEvent.click(box);
  fireEvent.click(screen.getByRole("button"));
  expect(await screen.findByText(/full withdrawal or loss/)).toBeVisible();
  expect(screen.getAllByText("-100%")).toHaveLength(2);
  expect(screen.getByText("10%")).toBeVisible();
});

it("identifies the holiday record and clears the warning when the selection changes", async () => {
  vi.mocked(request).mockReset().mockRejectedValueOnce(new Error("journal_unexpected_close: us 2025-07-04"));
  const rows = ["us", "hk"].map(market => ({
    market, source_id: market, version: market, through: "2025-07-07",
  })) as PersonalVersion[];
  const { container } = render(<CombinedJournals rows={rows} />);
  container.querySelector("details")!.open = true;
  const [us, hk] = screen.getAllByRole("checkbox");
  fireEvent.click(us);
  fireEvent.click(hk);
  fireEvent.click(screen.getByRole("button"));
  const error = await screen.findByRole("alert");
  expect(error).toHaveTextContent("Unexpected balance");
  expect(error).toHaveTextContent("US · 2025-07-04");
  fireEvent.click(us);
  expect(screen.queryByRole("alert")).toBeNull();
});

it("drills into each journal without merging the same symbol or sending another request", async () => {
  const rows = ["a", "b"].map(version => ({
    market: "us", version, source_id: version, through: "2025-07-07",
  })) as PersonalVersion[];
  const position = (net: number) => ({ market: "us", symbol: "SPY.US", net, dividends: net, price: 0, fx_effect: 0, fees: 0 });
  const accounts = rows.map(({ version }, i) => ({
    ...position(i + 1), version, market: "us", native_currency: "USD", positions: [position(i + 1)], cash_fx: 0,
  }));
  vi.mocked(request).mockClear().mockResolvedValueOnce({
    status: "ok", accounts, currency: "USD", net: 3, cash_fx: 0, opening: 200, positions: [position(3)],
    curve: [{ date: "2025-07-03", nav: 200, closed: [] }, { date: "2025-07-07", nav: 203, closed: [] }],
  });
  const { container } = render(<CombinedJournals rows={rows} />);
  container.querySelector("details")!.open = true;
  for (const box of screen.getAllByRole("checkbox")) fireEvent.click(box);
  fireEvent.click(screen.getByRole("button", { name: "Combine journals" }));
  const select = await screen.findByRole("combobox", { name: /Account/ });
  for (const [version, expected] of [["a", "1.00"], ["b", "2.00"], ["", "3.00"]]) {
    fireEvent.change(select, { target: { value: version } });
    expect(screen.getByText("US · SPY.US").closest("tr")?.lastElementChild).toHaveTextContent(expected);
  }
  expect(request).toHaveBeenCalledTimes(1);
});
