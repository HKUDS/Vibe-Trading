import { fireEvent, render, screen } from "@testing-library/react";
import i18n from "@/i18n";
import { BrokerEvidence } from "../BrokerEvidence";

const inspect = vi.hoisted(() => vi.fn());
const lookup = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api: { brokerEvidence: inspect, publicListing: lookup } }));

it("distinguishes local writes, declared broker sandbox and live profiles", async () => {
  await i18n.changeLanguage("en");
  const base = { environment: "paper", readonly: false, operations: [], portfolio_readable: true, portfolio_reads: [] };
  inspect.mockResolvedValue({ profiles: [
    { ...base, profile_id: "longbridge-paper-trade", local_orders: true, local_pending_orders: true, paper_reads_unverified: true,
      test_operation: "account.read", local_dependency: { package: "longbridge", version: null, status: "missing" } },
    { ...base, profile_id: "upbit-paper-trade", connector: "upbit", local_orders: true, local_pending_orders: false },
    { ...base, profile_id: "alpaca-paper-trade", local_orders: false,
      local_dependency: { package: "alpaca-py", version: "0.41.0", status: "present" } },
    { ...base, profile_id: "alpaca-live-trade", environment: "live", local_orders: false,
      operations: [{ name: "orders.place.requires_mandate", declared: true, limit_time_in_force: ["day", "gtc"] }] },
  ] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const select = await screen.findByRole("combobox");
  expect(screen.getByText(i18n.t("runtime.unverifiedPaperReads"))).toBeVisible();
  expect(screen.getByText("longbridge").parentElement).toHaveTextContent(i18n.t("runtime.missing"));
  expect(screen.getByText("account.read").parentElement).toHaveTextContent(i18n.t("runtime.suggestedRead"));
  expect(screen.getByText(i18n.t("runtime.localPending"))).toBeVisible();
  fireEvent.change(select, { target: { value: "upbit-paper-trade" } });
  expect(screen.queryByText(i18n.t("runtime.localPending"))).toBeNull();
  expect(screen.getByText(i18n.t("runtime.localImmediate"))).toBeVisible();
  fireEvent.change(select, { target: { value: "alpaca-paper-trade" } });
  expect(screen.queryByText(i18n.t("runtime.unverifiedPaperReads"))).toBeNull();
  expect(screen.getByText("alpaca-py").parentElement).toHaveTextContent("0.41.0");
  expect(screen.queryByText(i18n.t("runtime.localOrders"))).toBeNull();
  expect(screen.getByText(i18n.t("runtime.sandboxOrders"))).toBeVisible();
  fireEvent.change(select, { target: { value: "alpaca-live-trade" } });
  expect(screen.queryByText(i18n.t("runtime.sandboxOrders"))).toBeNull();
  expect(screen.getByText(i18n.t("runtime.limitTerms", { terms: "DAY / GTC" }))).toBeVisible();
  expect(inspect).toHaveBeenCalledTimes(1);
});

it("shows a dated public read only alongside its own operation", async () => {
  await i18n.changeLanguage("en");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "okx-live-sdk-readonly", connector: "okx", environment: "live", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "account.read", declared: true, handler: "get_account_snapshot" },
      { name: "quotes.read", declared: true, handler: "get_quote",
        public_read: { symbol: "BTC-USDT", client: "python-okx 0.4.5", at: "2026-12-14T16:08:00Z", market_at: "2026-12-14T16:07:59Z", source_match: true, client_match: null } },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const row = (await screen.findByText(/BTC-USDT/)).closest("tr")!;
  expect(row).toHaveTextContent("quotes.read");
  expect(row).toHaveTextContent(i18n.t("runtime.sdkAbsent"));
  expect(row).toHaveTextContent(i18n.t("runtime.probeMatch"));
  expect(row.querySelector("time")).toHaveAttribute("datetime", "2026-12-14T16:08:00Z");
  expect(row.querySelectorAll("time")[1]).toHaveAttribute("datetime", "2026-12-14T16:07:59Z");
  expect(row).toHaveTextContent(i18n.t("runtime.tickerAt"));
  expect(row).not.toHaveTextContent(i18n.t("runtime.dailyOpenAt"));
  expect(screen.getByText("account.read").closest("tr")).toHaveTextContent(i18n.t("runtime.unrecorded"));
});

it("limits the spot pair warning to the matching read operation", async () => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "binance-paper-sdk", connector: "binance", environment: "paper", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "orders.read", declared: true, handler: "get_open_orders", execution_scope: "recent_spot_pair" },
      { name: "account.read", declared: true, handler: "get_account_snapshot" },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const hint = await screen.findByText(/查询近期现货成交需指定一个交易对/);
  expect(hint.closest("tr")).toHaveTextContent("orders.read");
  expect(hint.closest("tr")).not.toHaveTextContent("account.read");
});


it("explains the seven-day Upbit order creation window only on order reads", async () => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "upbit-live-sdk-readonly", connector: "upbit", environment: "live", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "orders.read", declared: true, handler: "get_open_orders", execution_scope: "upbit_order_totals" },
      { name: "positions.read", declared: true, handler: "get_positions" },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const hint = await screen.findByText(/近七天内创建/);
  expect(hint.closest("tr")).toHaveTextContent("orders.read");
  expect(hint.closest("tr")).not.toHaveTextContent("positions.read");
});

it("shows the pending lot valuation rule on MT5 order reads", async () => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "mt5-live-sdk-readonly", connector: "mt5", environment: "live", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "orders.read", declared: true, handler: "get_open_orders", execution_scope: "mt5_pending_lots" },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const hint = await screen.findByText(/剩余手数/);
  expect(hint.closest("tr")).toHaveTextContent("orders.read");
});

it.each(["tiger", "futu", "alpaca"])("explains USD reservations for %s orders", async connector => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: connector + "-live-sdk-readonly", connector, environment: "live", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "orders.read", declared: true, handler: "get_open_orders", execution_scope: "us_stock_limit_buys", sell_scope: "covered_stock_limits" },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const row = (await screen.findByText(/剩余股数/)).closest("tr");
  expect(row).toHaveTextContent("orders.read");
  expect(row).toHaveTextContent("持仓");
  expect(row).not.toHaveTextContent("其他挂单或无法估值");
});

it("only looks up a listing on submit and clears the result on edit or profile change", async () => {
  await i18n.changeLanguage("en");
  const base = { environment: "live", readonly: true, operations: [], portfolio_reads: [] };
  inspect.mockResolvedValue({ profiles: [
    { ...base, profile_id: "upbit-live-sdk-readonly", public_listing_example: "KRW-BTC" },
    { ...base, profile_id: "dhan-live-sdk-readonly", public_listing_example: "RELIANCE.NS" },
    { ...base, profile_id: "mstock-live-rest-readonly", public_listing_example: "RELIANCE.NS" },
    { ...base, profile_id: "kis-live-sdk-readonly", public_listing_example: "005930.KS" },
    { ...base, profile_id: "zerodha-paper-sdk", public_listing_example: "RELIANCE.NS" },
    { ...base, profile_id: "shoonya-paper-sdk", public_listing_example: "RELIANCE.NS" },
  ] });
  lookup.mockResolvedValueOnce({profile_id:"upbit-live-sdk-readonly", query:"KRW-BTC",
    instruments:[{exchange:"UPBIT", symbol:"KRW-BTC", warning:true, caution:true}]});
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const input = await screen.findByRole("textbox");
  expect(lookup).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText(i18n.t("runtime.publicLookup")));
  expect(await screen.findByRole("status")).toHaveTextContent("UPBIT · KRW-BTC");
  expect(screen.getByText(i18n.t("runtime.upbitWarning"))).toBeVisible();
  expect(screen.getByText(i18n.t("runtime.upbitCaution"))).toBeVisible();
  fireEvent.change(input, {target:{value:"KRW-ETH"}});
  expect(screen.queryByRole("status")).toBeNull();
  fireEvent.change(screen.getByRole("combobox"), {target:{value:"dhan-live-sdk-readonly"}});
  expect(screen.getByRole("textbox")).toHaveValue("RELIANCE.NS");
  expect(lookup).toHaveBeenCalledTimes(1);
  lookup.mockResolvedValueOnce({profile_id:"shoonya-paper-sdk", query:"RELIANCE.NS", instruments:[
    { exchange:"NSE", symbol:"RELIANCE.NS", instrument_token:"2885", native_symbol:"RELIANCE-EQ", series:"EQ" },
  ]});
  fireEvent.change(screen.getByRole("combobox"), {target:{value:"shoonya-paper-sdk"}});
  fireEvent.click(screen.getByText(i18n.t("runtime.publicLookup")));
  expect(await screen.findByRole("status")).toHaveTextContent("Instrument token 2885 · Trading symbol RELIANCE-EQ · EQ");
  fireEvent.change(screen.getByRole("combobox"), {target:{value:"mstock-live-rest-readonly"}});
  expect(screen.getByText(i18n.t("runtime.mstockDirectory"))).toBeVisible();
  lookup.mockResolvedValueOnce({profile_id:"mstock-live-rest-readonly", query:"RELIANCE.NS", instruments:[
    { exchange:"NSE", symbol:"RELIANCE.NS", instrument_token:"2885", native_symbol:"RELIANCE", series:"EQ" },
  ]});
  fireEvent.click(screen.getByText(i18n.t("runtime.publicLookup")));
  expect(await screen.findByRole("status")).toHaveTextContent("Instrument token 2885 · Trading symbol RELIANCE · EQ");
  fireEvent.change(screen.getByRole("combobox"), {target:{value:"kis-live-sdk-readonly"}});
  expect(screen.getByText(i18n.t("runtime.kisDirectory"))).toBeVisible();
  expect(screen.getByRole("textbox")).toHaveValue("005930.KS");
  lookup.mockResolvedValueOnce({profile_id:"kis-live-sdk-readonly", query:"005930.KS", instruments:[
    { exchange:"KOSPI", symbol:"005930.KS", native_symbol:"005930", isin:"KR7005930003", name:"삼성전자", currency:"KRW" },
  ]});
  fireEvent.click(screen.getByText(i18n.t("runtime.publicLookup")));
  const identity = await screen.findByRole("status");
  expect(identity).toHaveTextContent("삼성전자 · ISIN KR7005930003 · KRW");
  expect(identity).toHaveTextContent("Trading symbol 005930");
  lookup.mockResolvedValueOnce({profile_id:"zerodha-paper-sdk", query:"RELIANCE.NS", instruments:[
    { exchange:"NSE", symbol:"RELIANCE.NS", instrument_token:"738561", exchange_token:"2885", native_symbol:"RELIANCE", series:"EQ" },
  ]});
  fireEvent.change(screen.getByRole("combobox"), {target:{value:"zerodha-paper-sdk"}});
  fireEvent.click(screen.getByText(i18n.t("runtime.publicLookup")));
  expect(await screen.findByRole("status")).toHaveTextContent("Instrument token 738561 · Exchange code 2885 · Trading symbol RELIANCE · EQ");
});

it("distinguishes MT5 pending order removal from closing positions", async () => {
  await i18n.changeLanguage("en");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "mt5-live-trade", environment: "live", readonly: false,
    operations: [{ name: "orders.cancel", cancel_scope: "pending_only", cancel_receipt: "TRADE_RETCODE_DONE" }],
    portfolio_readable: false, portfolio_reads: [],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  expect(await screen.findByText(i18n.t("runtime.mt5Cancel"))).toHaveTextContent("TRADE_RETCODE_DONE");
});

it("shows the receipt fields and requires a final broker check", async () => {
  await i18n.changeLanguage("en");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "futu-paper-trade", environment: "paper", readonly: false,
    operations: [{ name: "orders.cancel", cancel_scope: "request_only", cancel_receipt: "order_id + trd_env" }],
    portfolio_readable: false, portfolio_reads: [],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  expect(await screen.findByText(/order_id \+ trd_env.*final order status/)).toBeVisible();
});

it("shows an active spot listing separately from account access", async () => {
  await i18n.changeLanguage("en");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "binance-paper-sdk", environment: "paper", readonly: true,
    public_listing_example: "BTC-USDT", portfolio_reads: [], operations: [],
  }] });
  lookup.mockResolvedValueOnce({ profile_id: "binance-paper-sdk", query: "BTC-USDT",
    instruments: [{ exchange: "BINANCE", symbol: "BTC-USDT", exchange_symbol: "BTCUSDT", active: true }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  fireEvent.click(await screen.findByText(i18n.t("runtime.publicLookup")));
  const result = await screen.findByRole("status");
  expect(result).toHaveTextContent("BINANCE · BTC-USDT");
  expect(result).toHaveTextContent("Active spot listing. Account permissions were not checked. · BTCUSDT");
});

it("labels Toss order aggregates separately from individual fills", async () => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "toss-live-sdk-readonly", connector: "toss", environment: "live", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "orders.read", declared: true, handler: "get_open_orders", execution_scope: "toss_order_totals" },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  expect((await screen.findByText(/零成交的已关闭委托/)).closest("tr")).toHaveTextContent("orders.read");
});

it("discloses the local IBKR fill window and correction policy", async () => {
  await i18n.changeLanguage("en");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "ibkr-paper-local", connector: "ibkr", environment: "paper", readonly: true,
    portfolio_reads: [], portfolio_readable: true,
    operations: [{ name: "orders.read", declared: true, execution_scope: "ibkr_session_fills" }],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  expect(await screen.findByText(i18n.t("runtime.ibkrSessionFills"))).toBeVisible();
});

it.each(["longbridge", "dhan", "shoonya", "zerodha"])("warns that %s paper reads may cover today's live account activity", async connector => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: `${connector}-paper-sdk`, connector, environment: "paper", readonly: true,
    portfolio_reads: [], portfolio_readable: true, paper_reads_unverified: true,
    operations: [{ name: "orders.read", declared: true, execution_scope: `${connector}_today` }],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  expect((await screen.findByText(/当日委托和成交/)).closest("tr")).toHaveTextContent("实盘账户");
});

it("distinguishes the eToro closed position preview from individual fills", async () => {
  await i18n.changeLanguage("en");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "etoro-live-sdk-readonly", connector: "etoro", environment: "live", readonly: true,
    portfolio_reads: [], portfolio_readable: true,
    operations: [{ name: "orders.read", declared: true, execution_scope: "etoro_closed_trades" }],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const line = (await screen.findByText(/one page of closed trades/)).closest("tr");
  expect(line).toHaveTextContent("orders.read");
  expect(line).toHaveTextContent("Individual fills are unavailable");
});

it("shows the KIS order totals only for order reads", async () => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "kis-paper-sdk", connector: "kis", environment: "paper", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "orders.read", declared: true, handler: "get_open_orders", execution_scope: "kis_order_totals" },
      { name: "history.read", declared: true, handler: "get_historical_bars" },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const hint = await screen.findByText(/按韩国时间列出当日每笔委托的累计成交量/);
  expect(hint.closest("tr")).toHaveTextContent("orders.read");
  expect(screen.getByText("history.read").closest("tr")).not.toHaveTextContent("累计成交量");
});

it("shows the OKX fill window only for order reads", async () => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "okx-paper-sdk", connector: "okx", environment: "paper", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "orders.read", declared: true, handler: "get_open_orders", execution_scope: "okx_recent_fills" },
      { name: "history.read", declared: true, handler: "get_historical_bars" },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const hint = await screen.findByText(/最近三天的逐笔成交/);
  expect(hint.closest("tr")).toHaveTextContent("orders.read");
  expect(screen.getByText("history.read").closest("tr")).not.toHaveTextContent("逐笔成交");
});

it("separates Trading 212 page and fill totals from open positions", async () => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "trading212-paper-sdk", connector: "trading212", environment: "paper", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "orders.read", declared: true, handler: "get_open_orders", execution_scope: "trading212_page" },
      { name: "positions.read", declared: true, handler: "get_positions" },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const hint = await screen.findByText(/每次只返回一页历史记录/);
  expect(hint.closest("tr")).toHaveTextContent("orders.read");
  expect(hint).toHaveTextContent("next_page_path");
  expect(screen.getByText("positions.read").closest("tr")).not.toHaveTextContent("累计成交量");
});


it.each([true, false])("keeps the KOSDAQ receipt separate when KOSPI is present %s", async primary => {
  await i18n.changeLanguage("zh-CN");
  const client = "requests 2.32.5";
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "kis-live-sdk-readonly", connector: "kis", environment: "live", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "orders.read", declared: true, handler: "get_open_orders" },
      { name: "instruments.search", declared: true, handler: "search_instruments",
        public_read: primary ? { symbol: "005930.KS", client, at: "2026-12-15T08:00:00Z" } : null,
        additional_public_reads: [{ symbol: "247540.KQ", client, at: "2026-12-15T08:01:00Z" }] },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const receipt = await screen.findByText(/247540.KQ/);
  expect(receipt.closest("tr")).toHaveTextContent("instruments.search");
  expect(receipt.parentElement?.querySelector("time")).toHaveAttribute("datetime", "2026-12-15T08:01:00Z");
  expect(!!screen.queryByText(/005930.KS/)).toBe(primary);
  expect(screen.getByText("orders.read").closest("tr")).toHaveTextContent(i18n.t("runtime.unrecorded"));
});

it("distinguishes OpenAlgo analyzer fills from live activity", async () => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "openalgo-live-rest-readonly", environment: "live", readonly: true,
    portfolio_reads: [], operations: [
      { name: "orders.read", declared: true, handler: "get_open_orders", execution_scope: "openalgo_today" },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  expect(await screen.findByText(/OpenAlgo 只返回当日订单和成交.*Analyzer 中的交易均为模拟交易/)).toBeVisible();
  expect(screen.queryByText(i18n.t("runtime.brokerToday"))).toBeNull();
});

it("separates minute and monthly history checks even when the daily receipt is missing", async () => {
  await i18n.changeLanguage("zh-CN");
  inspect.mockResolvedValue({ profiles: [{
    profile_id: "binance-paper-sdk", connector: "binance", environment: "paper", readonly: true,
    portfolio_readable: true, portfolio_reads: [], operations: [
      { name: "history.read", declared: true, handler: "get_historical_bars", history_periods: [
        { period: "1m", read: { symbol: "BTC-USDT", client: "ccxt 4", at: "2026-12-14T16:08:03Z",
          bar_opens: ["2026-12-14T16:06:00Z", "2026-12-14T16:07:00Z", "2026-12-14T16:08:00Z"],
          market_at: "2026-12-14T16:08:00Z", source_match: true, client_match: false } },
        { period: "1M", read: null },
      ] },
    ],
  }] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const intervals = await screen.findByText("其他 K 线周期 · 1/2");
  expect(screen.getByText("适配器与客户端均匹配 · 0/2")).toBeVisible();
  const calls = inspect.mock.calls.length;
  fireEvent.click(intervals);
  fireEvent(intervals.closest("details")!, new Event("toggle"));
  expect(inspect).toHaveBeenCalledTimes(calls);
  expect(intervals.closest("details")).toHaveAttribute("open");
  const minute = screen.getByText("1m").closest("div")!;
  expect(minute).toHaveTextContent(i18n.t("runtime.probeMismatch"));
  expect(minute).toHaveTextContent("最新 K 线开盘时间");
  expect(minute.querySelectorAll("time")[1]).toHaveAttribute("datetime", "2026-12-14T16:08:00Z");
  fireEvent.click(screen.getByText("已核验的 K 线开盘时间 · 3"));
  expect(minute.querySelectorAll("li time")).toHaveLength(3);
  expect(minute.querySelector("li time")).toHaveAttribute("datetime", "2026-12-14T16:06:00Z");
  expect(screen.getByText("1M").closest("div")).toHaveTextContent("未记录");
  await i18n.changeLanguage("en");
});

it("requires a new choice when refresh removes the displayed profile", async () => {
  await i18n.changeLanguage("en");
  const base = { connector: "example", readonly: true, portfolio_readable: true, portfolio_reads: [],
    operations: [{ name: "positions.read", declared: true, broker_verified: false }] };
  const paper = { ...base, profile_id: "example-paper", environment: "paper" };
  const live = { ...base, profile_id: "example-live", environment: "live",
    portfolio_reads: [{ connection_id: "sample", at: "2026-12-14T16:08:03Z", result: "read" }] };
  inspect.mockResolvedValueOnce({ profiles: [paper, live] }).mockResolvedValueOnce({ profiles: [live] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const select = await screen.findByRole("combobox");
  expect(select).toHaveValue(paper.profile_id);
  fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
  expect(await screen.findByRole("alert")).toHaveTextContent(paper.profile_id);
  expect(select).toHaveValue("");
  expect(screen.queryByText("sample")).toBeNull();
  fireEvent.change(select, { target: { value: live.profile_id } });
  expect(screen.getByText(i18n.t("runtime.brokerUnverified"))).toBeVisible();
  expect(screen.getByText("sample").parentElement?.querySelector("time"))
    .toHaveAttribute("datetime", "2026-12-14T16:08:03Z");
});

it("shows a failed interval separately from old successful listing checks", async () => {
  await i18n.changeLanguage("zh-CN");
  const failed = { symbol: "BTC-USDT", client: "ccxt 4", at: "2026-12-16T01:21:00Z",
    source_match: true, client_match: true, reason: "history_count=1/3" };
  const base = { environment: "paper", readonly: true, portfolio_readable: true, portfolio_reads: [] };
  inspect.mockResolvedValue({ profiles: [
    { ...base, profile_id: "binance-paper-sdk", connector: "binance", operations: [
      { name: "history.read", declared: true, history_periods: [{ period: "1M",
        read: { ...failed, at: "2026-12-01T01:21:00Z" },
        failure: { ...failed, endpoint_count: 1, adapter_count: 1 } }] },
    ] },
    { ...base, profile_id: "mstock-live-rest-readonly", environment: "live", connector: "mstock", operations: [
      { name: "instruments.search", declared: true,
        public_read: { ...failed, symbol: "RELIANCE.NS", source_match: false, at: "2026-12-01T01:21:00Z" },
        public_failures: [{ ...failed, symbol: "RELIANCE.NS", reason: "http_status=502" }] },
    ] },
  ] });
  render(<BrokerEvidence />);
  fireEvent.click(screen.getByText(i18n.t("runtime.evidence")));
  const heading = (await screen.findByText("其他 K 线周期 · 0/1")).closest("summary")!;
  expect(heading).toHaveTextContent("最近一次公开核验失败 · 1M");
  fireEvent.click(heading);
  const failure = screen.getByText("请求 3 根 K 线，仅返回 1 根");
  expect(failure).toBeVisible();
  expect(failure.closest("dd")).not.toHaveTextContent("未记录");
  expect(failure.closest("dd")).toHaveTextContent("接口返回 1 根 · 适配器输出 1 根");
  expect(failure.closest("dd")).toHaveTextContent("此前通过的核验");
  expect(heading).toHaveTextContent("适配器与客户端均匹配 · 0/1");
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "mstock-live-rest-readonly" } });
  expect(screen.getByText("HTTP 502")).toBeVisible();
  expect(screen.getByText("此前通过的核验")).toBeVisible();
  expect(screen.queryByText("1M")).toBeNull();
  await i18n.changeLanguage("en");
});
