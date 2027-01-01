import "@/tests/isolateAnalysisState";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { api } from "@/lib/api";
import type { OptionsChainResponse, OptionsContractRow } from "@/lib/options";
import { OptionsChainTable } from "../OptionsChainTable";

const { t } = vi.hoisted(() => ({ t: (key: string) => key }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t, i18n: { language: "en" } }) }));
vi.mock("@/lib/api", () => ({ api: { getOptionsChain: vi.fn() } }));

function chain(strikes: number[], atm: number | null): OptionsChainResponse {
  return {
    ok: true, market: "us", source: "yahoo", data: {
      ticker: "AAPL", expiration: 1750000000, expirations: [1750000000],
      underlying_price: atm === null ? null : 337.4, atm_strike: atm,
      calls_count: strikes.length, puts_count: 0, puts: [],
      calls: strikes.map((strike) => ({ contract_symbol: `call-${strike}`, strike,
        last_price: null, bid: null, ask: null, volume: null, open_interest: null,
        implied_volatility: null, in_the_money: false, expiration: 1750000000,
      } satisfies OptionsContractRow)),
    },
  };
}

afterEach(() => vi.resetAllMocks());

it.each(["response", "network"])("retries the failed ticker and expiration after a %s error", async (failure) => {
  const initial = chain([100], 100);
  const later = initial.data!.expiration! + 7 * 86400;
  initial.data!.expirations.push(later);
  const loaded = { ...initial, data: { ...initial.data!, expiration: later } };
  const apiCall = vi.mocked(api.getOptionsChain).mockResolvedValueOnce(initial);
  if (failure === "network") apiCall.mockRejectedValueOnce(new Error("offline"));
  else apiCall.mockResolvedValueOnce({ ok: false, error: "unavailable" });
  apiCall.mockResolvedValueOnce(loaded);
  render(<OptionsChainTable />);
  await screen.findByText("100");
  fireEvent.change(screen.getByLabelText("options.chain.expiration"), { target: { value: String(later) } });
  const retry = await screen.findByRole("button", { name: "options.chain.retry" });
  fireEvent.change(screen.getByLabelText("options.chain.ticker"), { target: { value: "MSFT" } });
  fireEvent.click(retry);
  await waitFor(() => expect(apiCall).toHaveBeenCalledTimes(3));
  expect(apiCall).toHaveBeenNthCalledWith(2, "AAPL", later);
  expect(apiCall).toHaveBeenNthCalledWith(3, "AAPL", later);
  await waitFor(() => expect(screen.getByLabelText("options.chain.expiration")).toHaveValue(String(later)));
});

it("marks the source-derived ATM strike instead of the simulator's default 100", async () => {
  vi.mocked(api.getOptionsChain).mockResolvedValue(chain([100, 330, 337, 340], 337));
  render(<OptionsChainTable />);
  const badge = await screen.findByText("options.chain.atm");
  expect(badge.closest("td")).toHaveTextContent("337");
});

it.each([
  ["missing quote", chain([100, 330, 337, 340], null)],
  ["ATM outside the displayed row cap", chain([100, 110, 120], 337)],
])("does not invent an ATM badge when %s", async (_name, response) => {
  vi.mocked(api.getOptionsChain).mockResolvedValue(response);
  render(<OptionsChainTable />);
  await waitFor(() => expect(screen.getByText("100")).toBeInTheDocument());
  expect(screen.queryByText("options.chain.atm")).not.toBeInTheDocument();
});

it("pairs strikes by price, flags crossed quotes and distinguishes missing open interest from zero", async () => {
  const response = chain([95, 100, 105], 100);
  const data = response.data!;
  data.puts = [{ ...data.calls[1], contract_symbol: "put-100", bid: 1.77, ask: 1.72, open_interest: 0 }];
  data.puts_count = 1;
  vi.mocked(api.getOptionsChain).mockResolvedValue(response);
  render(<OptionsChainTable />);
  const current = await screen.findByRole("button", { name: "options.chain.strike 100 · options.chain.calls — · options.chain.puts 0" });
  expect(current).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("put-100")).toBeVisible();
  expect(screen.getAllByText("options.chain.crossed")).toHaveLength(2);
  fireEvent.keyDown(current, { key: "ArrowDown" });
  expect(screen.getByText("call-105")).toBeVisible();
  expect(screen.queryByText("put-100")).toBeNull();
  expect(screen.getByRole("button", { name: /options.chain.strike 105/ })).toHaveFocus();
});
