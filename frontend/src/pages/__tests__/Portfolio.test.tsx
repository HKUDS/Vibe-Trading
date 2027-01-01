import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Portfolio } from "@/pages/Portfolio";
import { api, ApiError, request } from "@/lib/api";
import i18n from "@/i18n";

const chartOptions = vi.hoisted(() => vi.fn());
vi.mock("@/lib/echarts", () => ({ echarts: { init: () => ({ setOption: chartOptions, on: vi.fn(), off: vi.fn(), resize: vi.fn(), dispose: vi.fn() }) } }));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    request: vi.fn(),
    api: {
      ...actual.api,
      getPortfolio: vi.fn(),
      getPortfolioAnalysisContext: vi.fn(),
      refreshPortfolio: vi.fn(),
      getPortfolioRefreshStatus: vi.fn(),
      reconnectPortfolioSource: vi.fn(),
      getPortfolioReconnectStatus: vi.fn(),
      getPortfolioSettings: vi.fn(),
      updatePortfolioSettings: vi.fn(),
      getConnections: vi.fn(),
      createConnection: vi.fn(),
      saveConnectionCredentials: vi.fn(),
      checkConnection: vi.fn(),
      deleteConnection: vi.fn(),
      getPortfolioHistory: vi.fn(),
      downloadPortfolioCsv: vi.fn(),
    },
  };
});

const mocked = api as unknown as {
  getPortfolio: ReturnType<typeof vi.fn>;
  getPortfolioAnalysisContext: ReturnType<typeof vi.fn>;
  refreshPortfolio: ReturnType<typeof vi.fn>;
  getPortfolioRefreshStatus: ReturnType<typeof vi.fn>;
  reconnectPortfolioSource: ReturnType<typeof vi.fn>;
  getPortfolioReconnectStatus: ReturnType<typeof vi.fn>;
  getPortfolioSettings: ReturnType<typeof vi.fn>;
  updatePortfolioSettings: ReturnType<typeof vi.fn>;
  getConnections: ReturnType<typeof vi.fn>;
  createConnection: ReturnType<typeof vi.fn>;
  saveConnectionCredentials: ReturnType<typeof vi.fn>;
  checkConnection: ReturnType<typeof vi.fn>;
  deleteConnection: ReturnType<typeof vi.fn>;
  getPortfolioHistory: ReturnType<typeof vi.fn>;
  downloadPortfolioCsv: ReturnType<typeof vi.fn>;
};

const snapshot = {
  snapshot_id: "snap-1",
  created_at: "2026-08-09T00:00:00Z",
  complete: true,
  totals: { usd: 1000, cny: 7200 },
  valuation: { priced_usd: 800, cash_usd: 200, unpriced_or_other_usd: 0, identified_coverage: 1 },
  fx: { rates: { SGD: 1.3 }, usd_cny: 7.2, usd_hkd: 7.8, fetched_at: "2026-08-09T00:00:00Z", stale: false },
  accounts: [
    { broker: "ibkr", status: "ok" as const, total_usd: 600, total_cny: 4320, position_count: 1, last_success_at: "2026-08-09T00:00:00Z", portfolio_compatibility: { level: "native" as const, contract_version: 1, asset_scope: "stocks_etfs", note: "Dedicated mapping." } },
    { broker: "longbridge", status: "ok" as const, total_usd: 300, total_cny: 2160, position_count: 1, last_success_at: "2026-08-09T00:00:00Z", portfolio_compatibility: { level: "native" as const, contract_version: 1, asset_scope: "stocks_etfs", note: "Dedicated mapping." } },
    { broker: "binance", status: "ok" as const, total_usd: 100, total_cny: 720, position_count: 1, last_success_at: "2026-08-09T00:00:00Z", portfolio_compatibility: { level: "native" as const, contract_version: 1, asset_scope: "spot", note: "Dedicated mapping." } },
  ],
  positions: [{
    broker: "ibkr", symbol: "AAPL", name: "Apple", asset_type: "stock", market: "US",
    currency: "USD", quantity: 2, cost_price: 100, market_price: 150,
    market_value_usd: 300, market_value_cny: 2160, unrealized_pnl_usd: 100,
    priced: true, updated_at: "2026-08-09T00:00:00Z",
  }],
  warnings: [],
};

// A source the backend could not read: status "error", no totals at all, and a
// last_success_at that is history only. It contributes nothing to the totals,
// which is why `complete` is false while the totals stay at the readable 1000.
const FAILED_LAST_SUCCESS = "2026-08-08T09:30:00Z";
const snapshotWithFailedSource = {
  ...snapshot,
  complete: false,
  accounts: [
    ...snapshot.accounts,
    {
      source_id: "binance-2",
      broker: "binance",
      label: "Binance backup",
      status: "error" as const,
      error_code: "ConnectionError",
      error: "Read timed out after 30s",
      failure_kind: "transient" as const,
      reconnect_required: false,
      last_success_at: FAILED_LAST_SUCCESS,
    },
  ],
  warnings: ["Binance backup could not be read and is excluded from the totals."],
};

const snapshotWithFailedOAuth = {
  ...snapshot,
  complete: false,
  accounts: [
    {
      source_id: "ibkr",
      broker: "ibkr",
      label: "IBKR",
      status: "error" as const,
      error_code: "AuthenticationError",
      error: "OAuth authorization expired",
      failure_kind: "authorization" as const,
      reconnect_required: true,
      auth: {
        method: "OAuth",
        renewal: "automatic" as const,
        readonly: true,
        detail: "Interactive reauthorization is required.",
      },
    },
    ...snapshot.accounts.slice(1),
  ],
  warnings: ["IBKR could not be read and is excluded from the totals."],
};

const portfolioConfiguration = {
  status: "ok",
  settings: {
    display_currency: "USD" as const,
    sources: [
      { connection_id: "ibkr", label: "IBKR", enabled: true, order: 0, include_cash: true },
      { connection_id: "longbridge", label: "Longbridge", enabled: true, order: 1, include_cash: true },
      { connection_id: "binance", label: "Binance", enabled: true, order: 2, include_cash: true },
    ],
  },
  catalog: [
    { id: "ibkr", connection_id: "ibkr", profile_id: "ibkr-live-official-mcp-readonly", connector: "ibkr", label: "IBKR", environment: "live" as const, transport: "remote_mcp" as const, capabilities: ["mcp.read.discovery"], readonly: true, notes: "", selected: true, source_id: "ibkr", supports_reconnect: true, credential_fields: [], credential_status: {}, credentials_configured: false, portfolio_compatibility: { level: "native" as const, contract_version: 1, asset_scope: "stocks_etfs", note: "Dedicated mapping." } },
    { id: "longbridge", connection_id: "longbridge", profile_id: "longbridge-live-sdk-readonly", connector: "longbridge", label: "Longbridge", environment: "live" as const, transport: "broker_sdk" as const, capabilities: ["account.read", "positions.read"], readonly: true, notes: "", selected: true, source_id: "longbridge", supports_reconnect: false, credential_fields: [], credential_status: {}, credentials_configured: false, portfolio_compatibility: { level: "native" as const, contract_version: 1, asset_scope: "stocks_etfs", note: "Dedicated mapping." } },
    { id: "binance", connection_id: "binance", profile_id: "binance-live-sdk-readonly", connector: "binance", label: "Binance", environment: "live" as const, transport: "broker_sdk" as const, capabilities: ["account.read", "positions.read"], readonly: true, notes: "", selected: true, source_id: "binance", supports_reconnect: false, credential_fields: [], credential_status: {}, credentials_configured: false, portfolio_compatibility: { level: "native" as const, contract_version: 1, asset_scope: "spot", note: "Dedicated mapping." } },
  ],
};

describe("Portfolio page", () => {
  it("keeps phone holdings readable with missing FX, quote warnings and expandable source data", async () => {
    vi.spyOn(window, "matchMedia").mockReturnValue({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() } as unknown as MediaQueryList);
    mocked.getPortfolioSettings.mockResolvedValue({ ...portfolioConfiguration,
      settings: { ...portfolioConfiguration.settings, display_currency: "HKD" } });
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: { ...snapshot, fx: undefined,
      positions: [{ ...snapshot.positions[0], source_label: "Primary account", portfolio_id: "import-1",
        portfolio_name: "Long-term", price_error: "quote symbol does not match", price_as_of: snapshot.created_at }],
    } });
    const { container } = render(<Portfolio />);
    const symbol = await screen.findByText("AAPL");
    const holding = symbol.closest("details")!;
    expect(holding).toHaveAttribute("data-mobile-holding");
    expect(container.querySelector("[data-mobile-holdings] table")).toBeNull();
    const summary = holding.querySelector("summary")!;
    expect(summary).toHaveTextContent("HKD");
    expect(summary).toHaveTextContent("US · USD");
    expect(summary).toHaveTextContent("Unrealized P/L —");
    expect(within(summary).getByText("quote symbol does not match")).toBeVisible();
    fireEvent.click(summary);
    expect(within(holding).getByText("Quantity").nextElementSibling).toHaveTextContent("2");
    expect(within(holding).getByText(/Long-term · import-1/)).toBeVisible();
    expect(within(holding).getByText(/Quote as of/)).toBeVisible();
    const accountSection = container.querySelector('[data-portfolio-section="accounts"]')!;
    expect(holding.compareDocumentPosition(accountSection) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("keeps signed contract exposure separate from an unpriced phone holding", async () => {
    vi.spyOn(window, "matchMedia").mockReturnValue({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() } as unknown as MediaQueryList);
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: { ...snapshot,
      positions: [{ ...snapshot.positions[0], broker: "mt5", symbol: "EURUSDm", asset_type: "contract",
        priced: false, market_value_usd: 0, market_value_cny: 0, contract_exposure_usd: -5400,
        unrealized_pnl_usd: null, cost_price: null, market_price: null }],
    } });
    render(<Portfolio />);
    const holding = (await screen.findByText("EURUSDm")).closest("details")!;
    const summary = holding.querySelector("summary")!;
    expect(summary).toHaveTextContent("Exposure only");
    expect(within(summary).getByText("-$5,400.00")).toBeVisible();
    expect(summary).not.toHaveTextContent("$0.00");
    fireEvent.click(summary);
    expect(within(holding).getByText("Margin contract")).toBeVisible();
    expect(within(holding).getByText("Weight").nextElementSibling).toHaveTextContent("—");
    expect(within(holding).getByText(/Cost \/ Price/).nextElementSibling).toHaveTextContent("— / —");
  });

  it("keeps phone exports in the menu and shows an explicit empty search result", async () => {
    vi.spyOn(window, "matchMedia").mockReturnValue({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() } as unknown as MediaQueryList);
    render(<Portfolio />);
    await screen.findByText("AAPL");
    const more = screen.getByLabelText("More options", { selector: "summary" });
    fireEvent.click(more);
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Export research snapshot" })).toBeVisible();
    fireEvent.keyDown(more, { key: "Escape" });
    expect(more.parentElement).not.toHaveAttribute("open");
    fireEvent.change(screen.getByRole("textbox", { name: "Search broker, symbol or market" }), { target: { value: "absent-symbol" } });
    const holdings = screen.getByRole("region", { name: "Holdings" });
    expect(within(holdings).getByText("0 positions")).toBeVisible();
    expect(within(holdings).queryByText("AAPL")).toBeNull();
  });

  it("does not present a known cash subtotal as the entire cash balance", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot,
      valuation: { ...snapshot.valuation!, cash_usd: null, identified_cash_usd: 200 },
    } });
    render(<Portfolio />);
    expect(await screen.findByText(/Priced .* · cash —/)).toBeInTheDocument();
  });

  it("keeps hedged contract exposures separate from market value", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot,
      positions: [-5400, 5400, null].map(exposure => ({
        ...snapshot.positions[0], broker: "mt5", symbol: "EURUSDm", asset_type: "contract", priced: false,
        market_value_usd: 0, market_value_cny: 0, contract_exposure_usd: exposure,
      })),
    } });
    render(<Portfolio />);
    expect(await screen.findByText("Signed contract exposure (USD)")).toBeVisible();
    expect(screen.getAllByText("Exposure only")).toHaveLength(2);
    expect(screen.getAllByText("Margin contract")).toHaveLength(3);
    expect(screen.getByText("-$5,400.00")).toBeVisible();
    expect(screen.getByText("$5,400.00")).toBeVisible();
  });

  it("keeps date-only quotes on their trading date", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot, positions: [{ ...snapshot.positions[0], price_as_of: "2026-10-12" }],
    } });
    render(<Portfolio />);
    expect(await screen.findByText(/Quote as of/)).toHaveTextContent("2026-10-12");
  });

  it("shows the quote timestamp and pricing failure beside the position", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot,
      positions: [{ ...snapshot.positions[0], price_as_of: "2026-10-12T21:00:00Z", price_error: "quote symbol does not match" }],
    } });
    render(<Portfolio />);
    expect(await screen.findByText(/Quote as of/)).toBeInTheDocument();
    expect(screen.getByText("quote symbol does not match")).toBeInTheDocument();
  });

  it("labels only contributing sources on the total and separates test data", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot, accounts: [
        { ...snapshot.accounts[0], environment: "live", read_origin: "injected", status: "ok" },
        { ...snapshot.accounts[1], environment: "import", status: "error" },
      ],
    } });
    render(<Portfolio />);
    const total = await screen.findByText("Total assets");
    expect(total).toHaveTextContent("Test data");
    expect(total).not.toHaveTextContent(/Live|File import/);
    expect(screen.getAllByText("Test data").length).toBeGreaterThanOrEqual(2);
  });

  it.each([true, false, undefined])("limits the Shadow reconciliation link to eligible sources (%s)", async eligible => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot, accounts: [{ ...snapshot.accounts[1], source_id: "primary", label: "Selected broker",
        can_reconcile_shadow: eligible }],
    } });
    render(<Portfolio />);
    fireEvent.click(await screen.findByRole("button", { name: /Selected broker/ }));
    const link = screen.queryByRole("link", { name: "Track a shadow account" });
    if (eligible) expect(link).toHaveAttribute("href", "/paper-trading?personal&snapshot=snap-1&source=primary");
    else expect(link).toBeNull();
  });

  it("distinguishes holdings-only sums from total assets", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot, accounts: [{ ...snapshot.accounts[0], broker: "toss", status: "ok" }],
    } });
    render(<Portfolio />);
    expect(await screen.findByText("Included value")).toBeInTheDocument();
    expect(screen.queryByText("Total assets")).toBeNull();
  });

  it("explains the locked funds and direct quote requirement on Upbit", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot,
      accounts: [{ ...snapshot.accounts[0], broker: "upbit",
        auth: { method: "API key", renewal: "automatic", readonly: true, detail: "legacy description" } }],
    } });
    render(<Portfolio />);
    expect(await screen.findByText(/Balances include locked cash and coins/)).toBeInTheDocument();
    expect(screen.queryByText("legacy description")).toBeNull();
  });

  it("localizes structured evidence warnings and preserves unknown messages", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot, warnings: ["legacy text", "unknown warning"],
      warning_details: [
        { code: "experimental", message: "legacy text", items: ["Seoul"] },
        { code: "future", message: "unknown warning" },
      ],
    } });
    render(<Portfolio />);
    expect(await screen.findByText("Seoul")).toBeVisible();
    expect(screen.getByText(/experimental connections/)).toBeVisible();
    expect(screen.getByText("unknown warning")).toBeVisible();
    expect(screen.queryByText("legacy text")).toBeNull();
  });

  it("labels a fund mark as dated NAV instead of an equity quote", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot,
      positions: [{ ...snapshot.positions[0], broker: "longbridge", symbol: "FUND/LU1234567890",
        asset_type: "fund", market: "FUND", price_as_of: "2022-04-13T16:00:00Z" }],
    } });
    render(<Portfolio />);
    expect(await screen.findByText(/NAV as of/)).toBeVisible();
    expect(screen.getByText("Fund")).toBeVisible();
    expect(screen.queryByText(/Quote as of/)).not.toBeInTheDocument();
  });

  it("shows OpenD balances separately from withdrawable amounts", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot,
      accounts: [{ ...snapshot.accounts[1], broker: "futu", balance_details: [{
        currency: "HKD", max_finance_amount: null, remaining_finance_amount: null,
        cash_infos: [
          { currency: "USD", balance: -100, withdraw_cash: 0 },
          { currency: "CNH", balance: 120, withdraw_cash: null },
        ],
      }] }],
    } });
    render(<Portfolio />);
    const summary = await screen.findByText(i18n.t("portfolio.accounts.cashDetails"));
    fireEvent.click(summary);
    const panel = within(summary.closest("details")!);
    const cash = panel.getAllByText(i18n.t("portfolio.allocation.cash"));
    expect(cash[0].nextElementSibling).toHaveClass("text-danger");
    expect(cash[1].nextElementSibling).toHaveTextContent("120.00");
    expect(panel.queryByText(i18n.t("portfolio.accounts.cashAvailable"))).toBeNull();
    const withdrawals = panel.getAllByText(i18n.t("portfolio.accounts.cashWithdrawable"));
    expect(withdrawals[0].nextElementSibling).toHaveTextContent("0.00");
    expect(withdrawals[1].nextElementSibling).toHaveTextContent("—");
  });

  it("shows reported cash legs without replacing missing values or netting currencies", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot,
      accounts: [{ ...snapshot.accounts[1], balance_details: [{
        currency: "HKD", max_finance_amount: 5000, remaining_finance_amount: 0,
        cash_infos: [
          { currency: "USD", available_cash: 1000, withdraw_cash: null, frozen_cash: 0, settling_cash: 0 },
          { currency: "HKD", available_cash: -500, withdraw_cash: -600, frozen_cash: 500, settling_cash: -200 },
        ],
      }] }],
    } });
    render(<Portfolio />);
    const summary = await screen.findByText(i18n.t("portfolio.accounts.cashDetails"));
    const details = summary.closest("details")!;
    fireEvent.click(summary);
    expect(details.textContent).toContain("HKD");
    expect(details.textContent).toContain("USD");
    const amounts = within(details).getAllByText(i18n.t("portfolio.accounts.cashAvailable")).map((label) => label.nextElementSibling!);
    expect(amounts[0].textContent).toContain("1,000");
    expect(amounts[1].textContent).toMatch(/^-.*500\.00$/);
    expect(amounts[1]).toHaveClass("text-danger");
    expect(within(details).getAllByText(i18n.t("portfolio.accounts.cashWithdrawable"))[0].nextElementSibling).toHaveTextContent("—");
    expect(within(details).getByText("Remaining financing").nextElementSibling).toHaveTextContent("0.00");
  });

  it.each([
    ["binance_restricted_location", "portfolio.accounts.binanceRestrictedLocation"],
    ["IbkrAccountOverlap", "portfolio.accounts.ibkrOverlap"],
    ["DuplicateBrokerAccount", "portfolio.accounts.duplicateAccount"],
    ["RobinhoodAccountMismatch", "portfolio.accounts.accountMismatch"],
  ] as const)("explains the typed failure %s", async (code, label) => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshotWithFailedSource,
      accounts: [{ ...snapshotWithFailedSource.accounts.at(-1)!, error_code: code, error: "connector fallback text" }],
    } });
    render(<Portfolio />);
    expect(await screen.findByText(i18n.t(label))).toBeInTheDocument();
    expect(screen.queryByText("connector fallback text")).not.toBeInTheDocument();
  });

  it("warns about possible Longbridge overlap before saving and after aggregation", async () => {
    const warning = { code: "LongbridgePossibleOverlap", message: "possible overlap" };
    const ids = ["primary", "other"];
    mocked.getPortfolioSettings.mockResolvedValue({
      ...portfolioConfiguration,
      settings: { ...portfolioConfiguration.settings, sources: ids.map((connection_id, order) =>
        ({ ...portfolioConfiguration.settings.sources[1], connection_id, order })) },
      catalog: ids.map(id => ({ ...portfolioConfiguration.catalog[1], id, connection_id: id, source_id: id })),
    });
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot, accounts: ids.map(source_id => ({ ...snapshot.accounts[1], source_id, label: source_id })),
      warnings: [warning.message], warning_details: [warning],
    } });
    await act(async () => { render(<Portfolio />); });
    const hint = i18n.t("portfolio.accounts.longbridgeOverlap");
    expect(screen.getByText(hint)).toBeInTheDocument();
    expect(screen.getByText(i18n.t("portfolio.accounts.checkOverlap"))).toBeInTheDocument();
    fireEvent.click(screen.getByText(i18n.t("portfolio.page.manageAccounts")));
    expect(screen.getAllByText(hint)).toHaveLength(2);
    fireEvent.click(screen.getAllByLabelText(i18n.t("portfolio.editor.enableAccount"))[1]);
    expect(screen.getAllByText(hint)).toHaveLength(1);
    expect(mocked.updatePortfolioSettings).not.toHaveBeenCalled();
  });

  it("opens account management instead of retrying an unresolved IBKR overlap", async () => {
    const warning = { code: "IbkrAccountOverlap", message: "MCP excluded", items: ["Remote IBKR"] };
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshotWithFailedSource,
      warnings: [warning.message], warning_details: [warning],
      accounts: [{ ...snapshotWithFailedSource.accounts.at(-1)!, broker: "ibkr", label: "Remote IBKR",
        error_code: warning.code, failure_kind: "configuration", reconnect_required: false }],
    } });
    render(<Portfolio />);
    const message = await screen.findByTitle(i18n.t("portfolio.accounts.ibkrOverlap"));
    const card = within(message.closest('[role="button"]') as HTMLElement);
    expect(card.getByText(i18n.t("portfolio.accounts.overlapExcluded"))).toBeInTheDocument();
    expect(card.queryByText(i18n.t("portfolio.accounts.failed"))).not.toBeInTheDocument();
    expect(card.queryByText(i18n.t("portfolio.accounts.retryRead"))).not.toBeInTheDocument();
    fireEvent.click(card.getByText(i18n.t("portfolio.page.manageAccounts")));
    expect(await screen.findByRole("button", { name: i18n.t("portfolio.editor.openConnections") })).toBeInTheDocument();
    expect(mocked.refreshPortfolio).not.toHaveBeenCalled();
  });

  it("exports the displayed observation by id and reports a revoked snapshot", async () => {
    const context = { snapshot_id: "snap-1", totals: { usd: 1000 }, read_identity: { mode: "pinned" } };
    mocked.getPortfolioAnalysisContext.mockResolvedValue({ status: "ok", context });
    const create = vi.fn(() => "blob:research");
    const revoke = vi.fn();
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL = create;
      static revokeObjectURL = revoke;
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      render(<Portfolio />);
      const button = await screen.findByRole("button", { name: "Export research snapshot" });
      await waitFor(() => expect(button).toBeEnabled());
      fireEvent.click(button);
      await waitFor(() => expect(click).toHaveBeenCalledOnce());
      expect(mocked.getPortfolioAnalysisContext).toHaveBeenCalledWith("snap-1");
      expect(create).toHaveBeenCalledWith(expect.any(Blob));
      expect(revoke).toHaveBeenCalledWith("blob:research");
      mocked.getPortfolioAnalysisContext.mockRejectedValue(new Error("portfolio snapshot unavailable"));
      fireEvent.click(button);
      expect(await screen.findByText("portfolio snapshot unavailable")).toBeInTheDocument();
      expect(click).toHaveBeenCalledOnce();
      mocked.downloadPortfolioCsv.mockResolvedValue(new Blob(["csv"]));
      fireEvent.click(screen.getByRole("button", {name: "Export CSV"}));
      await waitFor(() => expect(click).toHaveBeenCalledTimes(2));
      expect(mocked.downloadPortfolioCsv).toHaveBeenCalledWith("snap-1");
    } finally {
      click.mockRestore();
      vi.unstubAllGlobals();
    }
  });

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(request).mockImplementation(async path => path.startsWith("/api/portfolio/accounts")
      ? { accounts: [], paper_status: "ok" } : { status: "unavailable" });
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot });
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [] });
    mocked.getPortfolioSettings.mockResolvedValue(portfolioConfiguration);
    mocked.updatePortfolioSettings.mockResolvedValue(portfolioConfiguration);
    mocked.refreshPortfolio.mockResolvedValue({ status: "ok", snapshot });
    mocked.reconnectPortfolioSource.mockResolvedValue({
      status: "started",
      reconnect: { running: true, source_id: "ibkr", status: "authorizing" },
    });
    mocked.getPortfolioReconnectStatus.mockResolvedValue({
      status: "ok",
      reconnect: { running: false, source_id: "ibkr", status: "authorized", error: null },
    });
    mocked.getPortfolioRefreshStatus.mockResolvedValue({
      status: "ok",
      refresh: {
        running: false,
        current: null,
        sources: {
          ibkr: { status: "ok" },
          longbridge: { status: "ok" },
          binance: { status: "ok" },
        },
      },
    });
    mocked.getConnections.mockResolvedValue({
      status: "ok",
      connections: portfolioConfiguration.catalog,
      profiles: [{
        id: "sample-live-readonly",
        connector: "sample",
        label: "Sample Live · Local Read-Only",
        environment: "live",
        transport: "local_plugin",
        capabilities: ["account.read", "positions.read"],
        readonly: true,
        notes: "",
        local_plugin: true,
        credential_fields: [],
        supports_reconnect: false,
        portfolio_compatibility: { level: "experimental", contract_version: 1, asset_scope: "declared_by_connector", note: "No built-in fixture." },
      }],
      plugin_directory: "/tmp/vibe/connectors",
    });
    mocked.createConnection.mockResolvedValue({ status: "ok", connection: {} });
    mocked.checkConnection.mockResolvedValue({ status: "ok", connection_id: "ibkr", report: { status: "ok" } });
  });

  it("hides old holdings when a connection becomes ambiguous", async () => {
    mocked.refreshPortfolio.mockRejectedValueOnce(new ApiError("duplicate", 422, "duplicate_connection_id"));
    render(<Portfolio />);
    await screen.findByText("AAPL");
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.refreshAll") }));
    expect(await screen.findByText(i18n.t("portfolio.connections.duplicateIds"))).toBeInTheDocument();
    expect(screen.queryByText("AAPL")).not.toBeInTheDocument();
    mocked.getConnections.mockResolvedValueOnce({
      status: "ok", connections: [], profiles: [], plugin_directory: "/tmp", duplicate_ids: ["main-alpaca"],
    });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.editor.openConnections") }));
    expect(await screen.findByRole("alert")).toHaveTextContent("main-alpaca");
  });

  it("hides prior holdings if cash or account switches cannot be verified", async () => {
    mocked.refreshPortfolio.mockRejectedValueOnce(new ApiError("scope", 422, "invalid_portfolio_scope"));
    render(<Portfolio />);
    await screen.findByText("AAPL");
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.refreshAll") }));
    expect(await screen.findByText(i18n.t("portfolio.connections.invalidScope"))).toBeVisible();
    expect(screen.queryByText("AAPL")).not.toBeInTheDocument();
  });

  it("keeps the snapshot visible during a competing refresh", async () => {
    mocked.refreshPortfolio.mockRejectedValueOnce(new ApiError("busy", 409));
    render(<Portfolio />);
    await screen.findByText("AAPL");
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.refreshAll") }));
    expect(await screen.findByText(i18n.t("portfolio.page.refreshBusy"))).toBeInTheDocument();
    expect(screen.getByText("AAPL")).toBeInTheDocument();
  });

  it("filters holdings by source and clears the account and query together without refreshing", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: { ...snapshot,
      positions: [{ ...snapshot.positions[0], source_label: "Retirement" }],
    } });
    render(<Portfolio />);
    const search = await screen.findByRole("textbox", { name: i18n.t("portfolio.holdings.search") });
    fireEvent.change(search, { target: { value: "retire" } });
    expect(screen.getByText("AAPL")).toBeVisible();
    const other = screen.getByRole("button", { name: /LONGbridge/i, pressed: false });
    fireEvent.keyDown(other, { key: " " });
    expect(other).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByText("AAPL")).toBeNull();
    expect(screen.getByText("$1,000.00")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(other).toHaveAttribute("aria-pressed", "false");
    expect(search).toHaveValue("");
    expect(screen.getByText("AAPL")).toBeVisible();
    expect(mocked.refreshPortfolio).not.toHaveBeenCalled();
  });

  it("distinguishes an empty snapshot from unmatched filters and withholds undefined weights", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: { ...snapshot, positions: [] } });
    const page = render(<Portfolio />);
    expect(await screen.findByText(i18n.t("portfolio.holdings.empty"))).toBeVisible();
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
    page.unmount();
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: { ...snapshot, totals: { ...snapshot.totals, usd: 0 } } });
    render(<Portfolio />);
    const row = (await screen.findByText("AAPL")).closest("tr")!;
    expect(row.cells[6]).toHaveTextContent("—");
  });

  it("renders the combined portfolio and refreshes all connectors", async () => {
    render(<Portfolio />);
    expect(await screen.findByText("AAPL")).toBeInTheDocument();
    expect(screen.getByText("$1,000.00")).toBeInTheDocument();
    const badge = screen.getAllByText(i18n.t("portfolio.compatibility.native"))[0];
    const note = within(badge.closest("details")!).getByText("Dedicated mapping.");
    expect(note).not.toBeVisible();
    fireEvent.click(badge);
    expect(note).toBeVisible();
    expect(badge.closest('[role="button"]')).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.refreshAll") }));
    await waitFor(() => expect(mocked.refreshPortfolio).toHaveBeenCalledTimes(1));
  });

  it("keeps rendering when a legacy refresh response has a malformed source", async () => {
    let finishRefresh!: (value: { status: string; snapshot: typeof snapshot }) => void;
    mocked.refreshPortfolio.mockReturnValue(new Promise((resolve) => { finishRefresh = resolve; }));
    mocked.getPortfolioRefreshStatus.mockResolvedValue({
      status: "ok",
      refresh: {
        running: true,
        current: "ibkr",
        brokers: { ibkr: null },
      },
    });

    render(<Portfolio />);
    await screen.findByText("AAPL");
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.refreshAll") }));

    await waitFor(() => expect(mocked.getPortfolioRefreshStatus).toHaveBeenCalled(), { timeout: 2_000 });
    expect(screen.getByRole("heading", { name: i18n.t("portfolio.page.title") })).toBeInTheDocument();

    finishRefresh({ status: "ok", snapshot });
    await waitFor(() => expect(mocked.getPortfolioHistory).toHaveBeenCalledTimes(2));
  });

  it("polls an OAuth reconnect to completion before refreshing the portfolio", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: snapshotWithFailedOAuth });
    render(<Portfolio />);
    await screen.findByText("OAuth authorization expired");

    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.accounts.reconnect") }));

    await waitFor(() => expect(mocked.reconnectPortfolioSource).toHaveBeenCalledWith("ibkr"));
    await waitFor(() => expect(mocked.getPortfolioReconnectStatus).toHaveBeenCalled(), { timeout: 2_000 });
    await waitFor(() => expect(mocked.refreshPortfolio).toHaveBeenCalledTimes(1), { timeout: 2_000 });
  });

  it("reuses a saved rate for a display-only switch without refreshing broker accounts", async () => {
    const configuration = { ...portfolioConfiguration, display_currencies: ["USD", "SGD", "JPY"] };
    const converted = { ...configuration, settings: { ...configuration.settings, display_currency: "SGD" } };
    mocked.getPortfolioSettings.mockResolvedValueOnce(configuration).mockResolvedValue(converted);
    mocked.updatePortfolioSettings.mockResolvedValue(converted);
    render(<Portfolio />);
    await screen.findByText("AAPL");
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.manageAccounts") }));
    const editor = within(await screen.findByRole("dialog"));
    fireEvent.click(editor.getByRole("button", { name: "JPY" }));
    expect(editor.getByRole("button", { name: i18n.t("portfolio.editor.save") })).toBeVisible();
    fireEvent.click(editor.getByRole("button", { name: "SGD" }));
    fireEvent.click(editor.getByRole("button", { name: i18n.t("portfolio.editor.saveCurrency") }));
    expect(await screen.findByText(/USD\/SGD 1.30000/)).toBeVisible();
    expect(mocked.refreshPortfolio).not.toHaveBeenCalled();
    expect(mocked.updatePortfolioSettings).toHaveBeenCalledWith(converted.settings);
  });

  it("keeps margin-only sources disabled while supporting saved INR display rates", async () => {
    const source = { ...portfolioConfiguration.settings.sources[0], connection_id: "limits", enabled: false };
    const item = { ...portfolioConfiguration.catalog[1], connector: "dhan", profile_id: "dhan-paper-sdk",
      environment: "paper", paper_reads_unverified: true, id: "limits", connection_id: "limits", source_id: "limits", margin_limits_only: true };
    const configuration = { ...portfolioConfiguration, display_currencies: ["USD", "INR", "BRL"],
      settings: { ...portfolioConfiguration.settings, sources: [source, portfolioConfiguration.settings.sources[1]] },
      catalog: [item, portfolioConfiguration.catalog[1]] };
    mocked.getPortfolioSettings.mockResolvedValue(configuration);
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: { ...snapshot,
      fx: { ...snapshot.fx, rates: { INR: 80 } } } });
    await act(async () => { render(<Portfolio />); });
    fireEvent.click(screen.getByText(i18n.t("portfolio.page.manageAccounts")));
    const editor = within(screen.getByRole("dialog"));
    expect(editor.getByText(i18n.t("runtime.marginLimitsOnly"))).toBeInTheDocument();
    expect(editor.getByText(i18n.t("runtime.unverifiedPaperReads"))).toBeInTheDocument();
    const [blocked, active] = editor.getAllByLabelText(i18n.t("portfolio.editor.enableAccount"));
    expect(blocked).toBeDisabled();
    expect(blocked).not.toBeChecked();
    expect(active).toBeEnabled();
    fireEvent.click(editor.getByText("INR"));
    expect(editor.getByText(i18n.t("portfolio.editor.saveCurrency"))).toBeVisible();
    fireEvent.click(editor.getByText("BRL"));
    expect(editor.getByText(i18n.t("portfolio.editor.save"))).toBeVisible();
    expect(mocked.refreshPortfolio).not.toHaveBeenCalled();
  });

  it("edits selected read-only accounts without collecting credentials", async () => {
    render(<Portfolio />);
    await screen.findByText("AAPL");

    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.manageAccounts") }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    const labels = screen.getAllByRole("textbox", { name: i18n.t("portfolio.editor.accountLabel") });
    fireEvent.change(labels[0], { target: { value: "Main IBKR" } });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.editor.save") }));

    await waitFor(() => expect(mocked.updatePortfolioSettings).toHaveBeenCalledWith(
      expect.objectContaining({
        sources: expect.arrayContaining([expect.objectContaining({ label: "Main IBKR" })]),
      }),
    ));
  });

  it("creates a computer-local connection from the connection center", async () => {
    render(<Portfolio />);
    await screen.findByText("AAPL");

    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.manageAccounts") }));
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.editor.openConnections") }));
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    expect(screen.getByRole("button", { name: i18n.t("portfolio.connections.close") })).toHaveFocus();
    fireEvent.keyDown(window, { key: "Escape" });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.editor.openConnections") }));
    fireEvent.change(await screen.findByLabelText(i18n.t("portfolio.connections.profile")), {
      target: { value: "sample-live-readonly" },
    });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.create") }));

    await waitFor(() => expect(mocked.createConnection).toHaveBeenCalledWith({
      id: "sample-live",
      profile_id: "sample-live-readonly",
      label: "Sample Live · Local Read-Only",
    }));
  });

  it("keeps paper balances out of the broker total and links the separate ledger", async () => {
    vi.mocked(request).mockResolvedValue({ accounts: [
      { label: "Simulation A", paper_id: "sim", currency: "HKD", environment: "paper", as_of: "2026-09-01", status: "ok", nav: 500, cash: 50, exposure: 0.9 },
    ], paper_status: "ok" });
    render(<Portfolio />);
    const link = await screen.findByRole("link", { name: "Simulation A" });
    expect(link).toHaveAttribute("href", "/paper-trading?account=sim");
    expect(link.closest("tr")).toHaveTextContent(/HKD\s*500/);
    expect(link.closest("tr")).toHaveTextContent("90%");
    expect(screen.getAllByText("$1,000.00").length).toBeGreaterThan(0);
  });

  it.each(["missing_fx", "stale_fx"] as const)("explains %s without showing a value bridge", async reason => {
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [
      { id: "first", created_at: "2026-08-07T00:00:00Z", complete: 1 },
    ] });
    vi.mocked(request).mockImplementation(async path => path.startsWith("/api/portfolio/changes")
      ? { status: "unavailable", reason } : { accounts: [], paper_status: "ok" });
    await act(async () => { render(<Portfolio />); });
    expect(screen.getByText(i18n.t(`portfolio.changes.${reason}`))).toBeInTheDocument();
    expect(screen.queryByText(i18n.t("portfolio.changes.note"))).toBeNull();
  });

  it.each([true, false])("checks the response currency before presenting HKD changes (%s)", async matched => {
    mocked.getPortfolioSettings.mockResolvedValue({ ...portfolioConfiguration,
      settings: { ...portfolioConfiguration.settings, display_currency: "HKD" } });
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [
      { id: "first", created_at: "2026-08-07T00:00:00Z", complete: 1 },
    ] });
    vi.mocked(request).mockImplementation(async path => path.startsWith("/api/portfolio/changes")
      ? { status: "ok", from_id: "first", to_id: "snap-1", positions: [],
          ...(matched ? { reporting_currency: "HKD", change: 300, price: 100, inventory: 180, cash: 0, fx: 0, residual: 20 }
            : { change_usd: 300 }) }
      : { accounts: [], paper_status: "ok" });
    await act(async () => { render(<Portfolio />); });
    expect(vi.mocked(request).mock.calls.some(([path]) => path.includes("baseline_id=first&currency=HKD"))).toBe(true);
    if (matched) {
      expect(screen.getByText("+HK$300.00")).toBeVisible();
      expect(screen.getByText("+HK$180.00")).toBeVisible();
    } else {
      expect(screen.queryByText("+HK$300.00")).toBeNull();
      expect(screen.getByText(i18n.t("portfolio.changes.unavailable"))).toBeVisible();
    }
  });

  it("keeps margin equity in the value change and both contract legs outside it", async () => {
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [
      { id: "first", created_at: "2026-08-07T00:00:00Z", complete: 1 },
    ] });
    vi.mocked(request).mockImplementation(async path => path.startsWith("/api/portfolio/changes")
      ? { status: "ok", from_id: "first", to_id: "snap-1", positions: [],
          price_usd: 10, inventory_usd: 0, cash_usd: 0, fx_usd: 0, residual_usd: 0, change_usd: 15, margin_equity_usd: 5,
          contract_changes: [{ account: "account_1", broker: "mt5", symbol: "AAA", instrument: "AAA",
            opening_gross_usd: 210, closing_gross_usd: 250, opening_net_usd: 30, closing_net_usd: -10 }] }
      : { accounts: [], paper_status: "ok" });
    await act(async () => { render(<Portfolio />); });
    expect(screen.getByText("Margin account equity change")).toBeVisible();
    expect(screen.getByText("+$5.00")).toBeVisible();
    fireEvent.click(screen.getByText(/Contract exposure changes/));
    expect(screen.getByText("$210.00 → $250.00")).toBeVisible();
    expect(screen.getByText("+$30.00 → -$10.00")).toBeVisible();
  });

  it("explains a conflicting classification even without comparable position rows", async () => {
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [
      { id: "first", created_at: "2026-08-07T00:00:00Z", complete: 1 },
    ] });
    const effects = { price_usd: 0, fx_usd: 0, cash_usd: 0, inventory_usd: 0, residual_usd: 30, change_usd: 30 };
    vi.mocked(request).mockImplementation(async path => path.startsWith("/api/portfolio/changes")
      ? { ...effects, status: "ok", from_id: "first", to_id: "snap-1", positions: [],
          classification_conflicts: ["0700.HK"], accounts: [{ ...effects, account: "account_1",
            opening_usd: 100, closing_usd: 130, unmatched_listings: ["0700.HK"] }] }
      : { accounts: [], paper_status: "ok" });
    await act(async () => { render(<Portfolio />); });
    expect(screen.getByText(i18n.t("portfolio.changes.classificationConflict", { symbols: "0700.HK" }))).toBeVisible();
    fireEvent.click(screen.getByText(/Value change by account/));
    expect(screen.getByText("0700.HK").closest("td")).toHaveTextContent("+$30.00");
    expect(screen.queryByText(/Opposite moves across accounts/)).toBeNull();
  });

  it("distinguishes the included cash leg from an excluded account", async () => {
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [
      { id: "first", created_at: "2026-08-07T00:00:00Z", complete: 1 },
    ] });
    const effects = { price_usd: 0, inventory_usd: 0, fx_usd: 10, residual_usd: 0 };
    vi.mocked(request).mockImplementation(async path => path.startsWith("/api/portfolio/accounts")
      ? { accounts: [], paper_status: "ok" }
      : { ...effects, status: "ok", from_id: "first", to_id: "snap-1",
          change_usd: 15, cash_usd: 5, cash_scope: "partial",
          accounts: [{ ...effects, account: "account_1", opening_usd: 590, closing_usd: 600,
            change_usd: 10, cash_usd: null }], positions: [] });
    render(<Portfolio />);
    expect(await screen.findByText("Included cash only")).toBeVisible();
    fireEvent.click(screen.getByText(/Value change by account/));
    expect(screen.getByText("$590.00").closest("tr")?.cells[7]).toHaveTextContent("—");
  });

  it("pins the selected interval and expands the reconciled quantities", async () => {
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [
      { id: "first", created_at: "2026-08-07T00:00:00Z", complete: 1 },
      { id: "second", created_at: "2026-08-08T00:00:00Z", complete: 1 },
    ] });
    vi.mocked(request).mockImplementation(async path => path.startsWith("/api/portfolio/accounts")
      ? { accounts: [], paper_status: "ok" }
      : { status: "ok", from_id: path.endsWith("first") ? "first" : "second", to_id: "snap-1",
          change_usd: path.endsWith("first") ? 21 : 11, price_usd: 1, inventory_usd: 10,
          fx_usd: 0, residual_usd: 0, cash_usd: path.endsWith("first") ? 10 : 0,
          accounts: [{account: "account_1", cash_effects: path.endsWith("first") ? { fx_usd: 6.667, balance_usd: 3.333 } : null, opening_usd: path.endsWith("first") ? 579 : 589, closing_usd: 600, price_usd: 1,
            inventory_usd: 10, fx_usd: 0, cash_usd: path.endsWith("first") ? 10 : 0, residual_usd: 0, change_usd: path.endsWith("first") ? 21 : 11}],
          opposing_instruments: 1,
          positions: [...[1, -1].map((sign, i) => ({
            instrument: "0700.HK", currency: "HKD", account: `account_${i+1}`, opposing_change: true,
            opening_quantity: 1, closing_quantity: 1 + sign * 5, quantity_change: sign * 5,
            price_usd: 0, inventory_usd: sign * 50, fx_usd: 0, change_usd: sign * 50,
          })), {instrument: "MSFT", account: "account_1", currency: "USD", quantity_change: 2,
            price_usd: 1, inventory_usd: 10, fx_usd: 0, change_usd: 11}] });
    render(<Portfolio />);
    await screen.findByText(i18n.t("portfolio.changes.note"));
    fireEvent.change(screen.getByRole("combobox", { name: /Compare from/ }), { target: { value: "first" } });
    await screen.findAllByText("+$21.00");
    fireEvent.click(screen.getByText(/Value change by account/));
    const row = screen.getByText("$579.00").closest("tr");
    expect(row).toHaveTextContent("ibkr");
    expect(row).toHaveTextContent("$600.00");
    expect(row).toHaveTextContent("+$21.00");
    expect(row).toHaveTextContent("Cash FX effect+$6.67");
    expect(row).toHaveTextContent("Balance change at closing rates+$3.33");
    fireEvent.click(screen.getByText(/Position changes/));
    expect(screen.getByText("MSFT · USD").closest("tr")).toHaveTextContent("+2");
    const toggle = screen.getByLabelText(i18n.t("portfolio.changes.onlyOpposing"));
    fireEvent.click(toggle);
    expect(screen.queryByText("MSFT · USD")).toBeNull();
    expect(screen.getAllByText("0700.HK · HKD")).toHaveLength(2);
    expect(screen.getByText("+1 → -4")).toBeVisible();
    fireEvent.change(screen.getByRole("combobox", { name: /Compare from/ }), { target: { value: "second" } });
    expect(await screen.findByText("MSFT · USD")).toBeInTheDocument();
  });

  it("shows a failed connection check on the matching connection card", async () => {
    mocked.checkConnection.mockResolvedValue({
      status: "ok",
      connection_id: "ibkr",
      report: { status: "error", error: "missing api_key" },
    });
    render(<Portfolio />);
    await screen.findByText("AAPL");

    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.manageAccounts") }));
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.editor.openConnections") }));
    fireEvent.click((await screen.findAllByRole("button", { name: i18n.t("portfolio.connections.test") }))[0]);

    expect(await screen.findByRole("status")).toHaveTextContent(
      i18n.t("portfolio.connections.testFailed", {
        label: "IBKR",
        error: i18n.t("portfolio.connections.unknownTestError"),
      }),
    );
  });

  it("invalidates the page after deletion even if reloading the connection list fails", async () => {
    render(<Portfolio />);
    await screen.findByText("AAPL");
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.manageAccounts") }));
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.editor.openConnections") }));
    const buttons = await screen.findAllByRole("button", { name: i18n.t("portfolio.connections.delete") });
    mocked.deleteConnection.mockResolvedValueOnce({ status: "ok" });
    mocked.getConnections.mockRejectedValueOnce(new Error("list unavailable"));
    mocked.getPortfolio.mockResolvedValueOnce({ status: "empty", snapshot: null });
    fireEvent.click(buttons[0]);
    fireEvent.keyDown(screen.getByRole("alertdialog"), { key: "Escape" });
    expect(mocked.deleteConnection).not.toHaveBeenCalled();
    fireEvent.click(buttons[0]);
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: i18n.t("portfolio.connections.delete") }));
    await screen.findByText("list unavailable");
    await waitFor(() => expect(screen.queryByText("AAPL")).not.toBeInTheDocument());
    expect(mocked.getPortfolioHistory).toHaveBeenCalledTimes(2);
  });

  it.each([true, false])("drops stale reads and downloads after a vault edit (success=%s)", async (success) => {
    mocked.getConnections.mockResolvedValue({
      status: "ok",
      connections: [{
        ...portfolioConfiguration.catalog[2],
        credential_fields: [
          { name: "api_key", label: "API Key", secret: true, required: true },
          { name: "api_secret", label: "API Secret", secret: true, required: true },
        ],
        credential_status: { api_key: false, api_secret: false },
        onboarding: {
          schema_version: 1,
          auth_type: "api_key",
          credential_fields: [],
          dependency: "ccxt",
          install_command: "pip install ccxt keyring",
          test_operation: "account.read",
          setup_hint: "Create a read-only key.",
          secret_storage: "os_keyring",
        },
      }],
      profiles: [],
      plugin_directory: "/tmp/vibe/connectors",
    });
    mocked.saveConnectionCredentials.mockResolvedValue({
      status: "ok",
      credential_status: { api_key: true, api_secret: true },
    });
    if (!success) mocked.saveConnectionCredentials.mockRejectedValueOnce(new Error("vault interrupted"));
    let finishRefresh!: (value: { status: string; snapshot: typeof snapshot }) => void;
    let rejectExport!: (reason: Error) => void;
    mocked.refreshPortfolio.mockReturnValueOnce(new Promise((resolve) => { finishRefresh = resolve; }));
    mocked.downloadPortfolioCsv.mockReturnValueOnce(new Promise((_, reject) => { rejectExport = reject; }));
    render(<Portfolio />);
    await screen.findByText("AAPL");

    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.refreshAll") }));
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.exportCsv") }));
    expect(mocked.downloadPortfolioCsv).toHaveBeenCalledWith("snap-1");
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.page.manageAccounts") }));
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.editor.openConnections") }));
    fireEvent.change(await screen.findByLabelText(/API Key/), { target: { value: "local-key" } });
    fireEvent.change(screen.getByLabelText(/API Secret/), { target: { value: "local-secret" } });
    mocked.getPortfolio.mockResolvedValueOnce({ status: "empty", snapshot: null });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.saveVault") }));

    await waitFor(() => expect(mocked.saveConnectionCredentials).toHaveBeenCalledWith(
      "binance",
      { api_key: "local-key", api_secret: "local-secret" },
    ));
    await waitFor(() => expect(screen.queryByText("AAPL")).not.toBeInTheDocument());
    await act(async () => {
      finishRefresh({ status: "ok", snapshot });
      rejectExport(new Error("obsolete export"));
    });
    expect(screen.queryByText("obsolete export")).not.toBeInTheDocument();
    expect(screen.queryByText("AAPL")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: i18n.t("portfolio.page.exportCsv") })).toBeDisabled();
    expect(mocked.getPortfolioHistory).toHaveBeenCalledTimes(2);
    expect(screen.getByText("ccxt")).toBeInTheDocument();
  });

  it("reports an unreadable account as an error and keeps it out of the total", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: snapshotWithFailedSource });
    render(<Portfolio />);
    await screen.findByText("AAPL");

    expect(screen.getByText(i18n.t("portfolio.accounts.failed"))).toBeInTheDocument();
    expect(screen.getByText("Read timed out after 30s")).toBeInTheDocument();
    expect(screen.getByText(
      i18n.t("portfolio.accounts.lastSuccess", {
        time: new Date(FAILED_LAST_SUCCESS).toLocaleString(i18n.language),
      }),
    )).toBeInTheDocument();

    // The headline total stays at the readable value and says so out loud.
    expect(screen.getByText("$1,000.00")).toBeInTheDocument();
    expect(screen.getByText(i18n.t("portfolio.metrics.excluded", { count: 1 }))).toBeInTheDocument();
    expect(screen.getByText(snapshotWithFailedSource.warnings[0])).toBeInTheDocument();
    expect(screen.getByRole("button", { name: i18n.t("portfolio.accounts.retryRead") })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: i18n.t("portfolio.accounts.reconnect") })).not.toBeInTheDocument();
  });

  it("offers reconnect only when an OAuth source explicitly needs authorization", async () => {
    mocked.getPortfolio.mockResolvedValue({
      status: "ok",
      snapshot: {
        ...snapshotWithFailedSource,
        accounts: [
          ...snapshot.accounts,
          {
            source_id: "ibkr-auth",
            broker: "ibkr",
            label: "IBKR authorization",
            status: "error" as const,
            error: "OAuth authorization required",
            failure_kind: "authorization" as const,
            reconnect_required: true,
            auth: { method: "OAuth", renewal: "automatic" as const, readonly: true, detail: "" },
          },
        ],
      },
    });
    render(<Portfolio />);
    expect((await screen.findAllByText("IBKR authorization")).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.accounts.reconnect") }));

    await waitFor(() => expect(mocked.reconnectPortfolioSource).toHaveBeenCalledWith("ibkr-auth"));
    expect(screen.queryByRole("button", { name: i18n.t("portfolio.accounts.retryRead") })).not.toBeInTheDocument();
  });
  it.each([
    [10313.875, 11002.8, "+$688.93"],
    [11002.8, 10313.875, "-$688.93"],
  ] as const)("rounds the daily change from %s to %s at snapshot precision", async (opening, closing, expected) => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot, totals: { ...snapshot.totals, usd: closing }, created_at: "2026-08-09T00:01:00Z",
    } });
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [
      { id: "baseline", created_at: snapshot.created_at, complete: 1, total_usd: String(opening) },
    ] });
    render(<Portfolio />);
    expect(await screen.findByText(expected)).toBeInTheDocument();
  });

  it.each(["opening", "closing"])("excludes a cached %s FX observation from daily change", async endpoint => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: { ...snapshot,
      created_at: "2026-08-09T00:01:00Z", fx: { ...snapshot.fx, stale: endpoint === "closing" } } });
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [
      { id: "baseline", created_at: snapshot.created_at, complete: 1, total_usd: "900", fx_stale: endpoint === "opening" },
    ] });
    render(<Portfolio />);
    await screen.findByText("AAPL");
    expect(screen.queryByText("+$100.00")).toBeNull();
    if (endpoint === "opening") expect(screen.getByText(i18n.t("portfolio.history.fxGap"))).toBeVisible();
  });

  it.each([true, false])("compares same-day HKD totals only for complete observations (%s)", async (complete) => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: { ...snapshot, complete, created_at: "2026-08-09T00:01:00Z" } });
    mocked.getPortfolioSettings.mockResolvedValue({ ...portfolioConfiguration, settings: { ...portfolioConfiguration.settings, display_currency: "HKD" } });
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [
      { id: "baseline", created_at: snapshot.created_at, complete: 1, total_usd: "900", total_cny: "6300", total_hkd: "7200" },
    ] });
    render(<Portfolio />);
    await screen.findByText("AAPL");
    const expected = "+" + new Intl.NumberFormat(i18n.language || "en", { style: "currency", currency: "HKD" }).format(600);
    expect(screen.queryByText(expected) != null).toBe(complete);
    expect(screen.queryByText("+$100.00")).toBeNull();
  });

  it("distinguishes two identically labelled accounts at one broker", async () => {
    const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(280);
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot,
      accounts: ["east", "west"].map(source_id => ({ ...snapshot.accounts[1], source_id, label: "Demo" })),
    } });
    try {
      render(<Portfolio />);
      await waitFor(() => expect(chartOptions.mock.calls.some(([option]) =>
        option.series?.[0]?.data?.[0]?.id === "east")).toBe(true));
      const chart = chartOptions.mock.calls.map(([option]) => option).find(option => option.series?.[0]?.data?.[0]?.id === "east");
      expect(chart.series[0].data.map((item: { name: string }) => item.name)).toEqual(["Demo · east", "Demo · west"]);
      expect(chart.color[0]).not.toEqual(chart.color[1]);
      expect(chart.series[0].label.show).toBe(false);
      expect(chart.legend.formatter("Demo · east")).toContain("50.0%");
      expect(chart.tooltip.formatter({ name: "<Demo>", value: 1, percent: 50 })).toContain("&lt;Demo&gt;");
    } finally {
      width.mockRestore();
    }
  });

  it("names partially priced holdings without treating missing marks as zero prices", async () => {
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: {
      ...snapshot,
      combined_holdings: [
        { canonical_id: "US:AAPL", symbol: "AAPL", valuation_incomplete: true, market_value_usd: 300 },
        { canonical_id: "US:MSFT", symbol: "MSFT", valuation_incomplete: true, market_value_usd: 0 },
        { canonical_id: "US:AMD", symbol: "AMD", market_value_usd: 200 },
      ],
    } });
    render(<Portfolio />);
    const note = await screen.findByText(i18n.t("portfolio.allocation.partialHoldings", { symbols: "\u2068US:AAPL\u2069" }));
    expect(note).toBeVisible();
    expect(note.closest("p")?.parentElement).toContainElement(screen.getByText(i18n.t("portfolio.allocation.byHolding")));
  });

  it.each(["CNY", "HKD", "SGD"])("withholds conflicting %s amounts despite a saved rate", async currency => {
    mocked.getPortfolioSettings.mockResolvedValue({ ...portfolioConfiguration,
      settings: { ...portfolioConfiguration.settings, display_currency: currency } });
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: { ...snapshot,
      fx: { ...snapshot.fx, unavailable_currencies: [currency] } } });
    render(<Portfolio />);
    const row = (await screen.findByText("AAPL")).closest("tr")!;
    expect(within(row).getAllByRole("cell")[7]).toHaveTextContent("—");
    expect(screen.queryByText(new RegExp("USD/" + currency))).not.toBeInTheDocument();
    expect(screen.getByText(i18n.t("portfolio.page.fxUnavailable", { currency }))).toBeVisible();
    expect(within(row).getByText(/300\.00/)).toBeInTheDocument();
  });

  it.each(["USD", "CNY", "HKD", "SGD"])("shows holdings, PnL and history in %s", async (currency) => {
    const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(640);
    mocked.getPortfolioSettings.mockResolvedValue({ ...portfolioConfiguration, settings: { ...portfolioConfiguration.settings, display_currency: currency } });
    mocked.getPortfolioHistory.mockResolvedValue({ status: "ok", history: [
      { id: "historical", created_at: snapshot.created_at, complete: 1, total_usd: "100", total_cny: "700", total_hkd: "800", converted_totals: { SGD: "129" } },
      { id: "cached", created_at: snapshot.created_at, complete: 1, total_usd: "999", total_cny: "999", fx_stale: true },
      { id: "legacy", created_at: snapshot.created_at, complete: 1, total_usd: "100", total_cny: "700", total_hkd: null },
    ] });
    try {
      render(<Portfolio />);
      const row = (await screen.findByText("AAPL")).closest("tr")!;
      const format = (value: number) => new Intl.NumberFormat(i18n.language || "en", { style: "currency", currency, maximumFractionDigits: currency === "CNY" ? 0 : 2 }).format(value);
      const rate = currency === "USD" ? 1 : currency === "CNY" ? 7.2 : currency === "SGD" ? 1.3 : 7.8;
      expect(within(row).getByText(format(300 * rate), { normalizer: text => text })).toBeInTheDocument();
      expect(within(row).getByText(format(100 * rate), { normalizer: text => text })).toBeInTheDocument();
      await waitFor(() => expect(chartOptions.mock.calls.some(([option]) => option.series?.[0]?.type === "line")).toBe(true));
      const history = chartOptions.mock.calls.map(([option]) => option).find(option => option.series?.[0]?.type === "line");
      if (currency === "SGD") {
        expect(screen.getByText(/USD\/SGD 1.30000/)).toBeVisible();
        const pie = chartOptions.mock.calls.map(([option]) => option).find(option => option.series?.[0]?.type === "pie");
        expect(pie.tooltip.formatter({ name: "AAPL", value: 300, percent: 10 })).toContain(format(390));
      }
      expect(history.series[0].data).toEqual(currency === "SGD" ? [129, null, null] : currency === "HKD" ? [800, null, null] : currency === "CNY" ? [700, null, 700] : [100, null, 100]);
      expect(history.tooltip.formatter([{ dataIndex: 0, value: history.series[0].data[0] }])).toContain(format(history.series[0].data[0]));
    } finally { width.mockRestore(); }
  });

  it("does not invent an FX rate for unconvertible PnL", async () => {
    mocked.getPortfolioSettings.mockResolvedValue({ ...portfolioConfiguration, settings: { ...portfolioConfiguration.settings, display_currency: "HKD" } });
    mocked.getPortfolio.mockResolvedValue({ status: "ok", snapshot: { ...snapshot, fx: undefined } });
    render(<Portfolio />);
    const row = (await screen.findByText("AAPL")).closest("tr")!;
    expect(within(row).getAllByRole("cell")[7]).toHaveTextContent("—");
  });

});
