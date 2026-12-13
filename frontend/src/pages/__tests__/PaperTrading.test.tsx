import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { PaperTrading } from "../PaperTrading";
import { paperApi, personalApi, combineShadows } from "@/lib/api";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@/lib/api", () => ({
  combineShadows: vi.fn(),
  personalApi: { list: vi.fn(), execute: vi.fn() },
  paperApi: { list: vi.fn(), get: vi.fn(), write: vi.fn(), preview: vi.fn() },
}));
const account = {
  id: "paper-1",
  label: "Example",
  base_currency: "USD",
  mode: "manual" as const,
  cursor_utc: "",
  hidden: 0,
  legacy_market: null,
  cash: { USD: "1000" },
  report: { total_return: null, max_drawdown: null },
  nav: [],
  positions: [],
  fills: [],
  orders: [],
  events: [],
  versions: [],
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(paperApi.list).mockResolvedValue([account]);
  vi.mocked(paperApi.get).mockResolvedValue(account);
});

test("uses the server clock and never announces a pending settlement as saved", async () => {
  vi.mocked(paperApi.write).mockResolvedValue({
    status: "pending_settlement",
    reason: "PAPER_DATA_NOT_READY",
  });
  render(<PaperTrading />);
  await screen.findByRole("option", { name: "Example · USD" });
  fireEvent.change(screen.getByLabelText("paper.accounts"), {
    target: { value: "paper-1" },
  });
  fireEvent.click(await screen.findByRole("button", { name: "paper.advance" }));
  await waitFor(() =>
    expect(paperApi.write).toHaveBeenCalledWith({
      action: "settle",
      account_id: "paper-1",
    }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "PAPER_DATA_NOT_READY",
  );
  expect(screen.getByRole("status")).toHaveTextContent("paper.notSaved");
  expect(screen.queryByText("paper.saved")).not.toBeInTheDocument();
});

test("preserves configurable initial ledger and next-session selection", async () => {
  vi.mocked(paperApi.write).mockResolvedValue({ ...account });
  render(<PaperTrading />);
  fireEvent.change(screen.getByLabelText("paper.label"), {
    target: { value: "My simulated account" },
  });
  fireEvent.change(screen.getByLabelText("paper.start"), {
    target: { value: "next_session" },
  });
  fireEvent.change(screen.getByLabelText(/paper.cash/), {
    target: { value: "2500" },
  });
  fireEvent.click(screen.getByRole("button", { name: "paper.addPosition" }));
  fireEvent.change(screen.getByLabelText("paper.symbol"), {
    target: { value: "AAPL.US" },
  });
  fireEvent.change(screen.getByLabelText("paper.quantity"), {
    target: { value: "5" },
  });
  fireEvent.change(screen.getByLabelText("paper.cost"), {
    target: { value: "100" },
  });
  fireEvent.click(screen.getByRole("button", { name: "paper.create" }));
  await waitFor(() =>
    expect(paperApi.write).toHaveBeenCalledWith({
      action: "create",
      request_id: expect.any(String),
      label: "My simulated account",
      base_currency: "USD",
      start: "next_session",
      cash: "2500",
      positions: [{ symbol: "AAPL.US", qty: 5, avg_cost: 100 }],
    }),
  );
});

const version = {
  source_id: "journal",
  version: "v1",
  run_id: "frozen",
  market: "us",
  through: "2026-01-05",
  quarters: [],
  model: {
    leaves: [],
    hold: 4,
    stop: 0.03,
    weight: 0.1,
    benchmark: "SPY.US",
    train_end: "2025-05-01",
  },
};

test("historical validation never opens an account and hands off the tested configuration", async () => {
  vi.mocked(personalApi.list).mockResolvedValue([version]);
  vi.mocked(personalApi.execute).mockResolvedValue({
    run_id: "derived-00000001",
    metrics: {
      total_return: 0.12,
      max_drawdown: -0.03,
      gross_turnover: 2,
      total_trades: 4,
      fees: 5,
    },
  });
  render(<PaperTrading />);
  fireEvent.click(screen.getByRole("button", { name: "paper.personal" }));
  fireEvent.click(
    await screen.findByRole("button", { name: "paper.validate" }),
  );
  const start = await screen.findByRole("button", {
    name: /paper.fromRun · 00000001/,
  });
  expect(personalApi.execute).toHaveBeenCalledWith({
    action: "backtest",
    source_id: "journal",
    version: "v1",
    robustness: false,
  });
  fireEvent.click(start);
  expect(await screen.findByLabelText("paper.run")).toHaveValue(
    "derived-00000001",
  );
  expect(paperApi.write).not.toHaveBeenCalled();
});

test("a forward comparison cannot detach its source or show unearned historical returns", async () => {
  vi.mocked(personalApi.list).mockResolvedValue([version]);
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account,
    mode: "strategy",
    comparison: {
      source_id: "journal",
      version: "v1",
      anchor: "2026-01-05",
      real_through: "2026-01-05",
      paper_through: null,
      through: null,
      curve: [],
      reason: null,
      stopped: false,
      difference_pp: null,
    },
  });
  render(<PaperTrading />);
  await screen.findByRole("option", { name: "Example · USD" });
  fireEvent.change(screen.getByLabelText("paper.accounts"), {
    target: { value: account.id },
  });
  expect(await screen.findByText(/paper.waiting/)).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "paper.detach" }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText(/paper.gap/)).not.toBeInTheDocument();
  expect(personalApi.execute).not.toHaveBeenCalled();
});

test("combines only selected shadow accounts in the requested reporting currency", async () => {
  vi.mocked(paperApi.list).mockResolvedValue([
    { ...account, shadow: 1 },
    {
      ...account,
      id: "second",
      label: "Other",
      base_currency: "HKD",
      shadow: 1,
    },
  ]);
  vi.mocked(combineShadows).mockResolvedValue({
    currency: "USD",
    anchor: null,
    through: null,
    curve: [],
    difference_pp: null,
    reason: "waiting_for_common_marks",
  });
  render(<PaperTrading />);
  fireEvent.click((await screen.findAllByText("paper.combine"))[0]);
  fireEvent.click(screen.getByRole("checkbox", { name: /Example/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /Other/ }));
  fireEvent.click(screen.getByRole("button", { name: "paper.combine" }));
  expect(await screen.findByText("paper.waiting")).toBeInTheDocument();
  expect(combineShadows).toHaveBeenCalledWith(["paper-1", "second"], "USD");
});
