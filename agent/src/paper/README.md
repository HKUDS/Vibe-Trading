# Paper trading

Ask the agent to start a local simulation with cash, optional positions and a chosen daily run. The Paper trading page shows accounts, holdings, fills, NAV and comparisons. Links prepare editable agent requests without submitting them. Reviewing a strategy alone never authorizes opening an account.

In the web app, open Automation → Investment tracking → New paper account. Enter the market, uninvested cash, tickers, whole shares and average cost per share. The form defaults to daily settlement. Check the first eligible close in the account view. A manual check before that close leaves performance pending. The account view links back to tracking.

For a new journal omit `source_id`. The agent can use `include_review=true` on import to return both historical windows after acceptance. Read `entry_rules` for the exact inequality. Use the original source and version for forward tracking. The agent's track receipt includes the local simulation ID and comparison in `paper`. A failed follow-up read does not roll back creation. Reuse the original request ID when retrying. Only refresh a source with a complete updated export.

Review the execution assumptions. Paper uses raw prices and whole shares. Backtests can include slippage and fractional US shares. Daily strategies receive prior bars and target the next eligible open.

Ordinary Paper accounts default to automatic settlement. Use `paper create --manual` or `automatic=false` on create for manual checks. New Shadow accounts default to manual settlement. Only opt in with `paper track --automatic` or `automatic=true` on track if you want scheduled settlement. See the [community verification guide](../../../guides/community-verification-2026-12-27.zh.md#case96) for the manual workflow. Existing accounts without tracking consent stay paused unless their operator explicitly enabled the legacy sweep. Check the actual task in Automations.

- Run the API or `vibe-trading automation worker` against the same local runtime root. No external cron is needed. The standalone worker handles tracking and thesis reviews only.
- Explicit `VIBE_TRADING_ENABLE_SCHEDULER=0` disables automatic work on that host. `VIBE_TRADING_PAPER_AUTO_SETTLE=0` disables its Paper and Shadow execution. An external invocation of `paper daily` remains a one-shot manual sweep that respects pauses.
- Use `vibe-trading automation status paper:<id>` and `pause`, `resume`, or `check` with the same key. A manual check does not change the recurring preference.

The worker waits until 30 minutes after the last applicable market close, skips completed dates and stopped shadows, and catches up in batches on restart. Hidden accounts continue to settle. Read the last check in the dashboard or the `daily` field of `paper_account` show. It records the last settlement check, not a heartbeat. Manual settlement remains available.

Routine work uses no model. AI diagnosis is a separate per-account opt-in and may cost money. When enabled, three consecutive transient failures, a journal lag of three valued sessions, or an integrity incident trigger read-only diagnosis. The configured model receives a reason code and fixed context only. Calls are grouped by reason per sweep. An unresolved issue with a diagnosis is not sent again. Failed diagnostics retry after 24 hours. Count usage once per row in `daily_diagnostics` as affected accounts share the same call. Missing usage stays unknown. File comparisons still require complete updated exports from the same source.

No broker receives orders. The database lives under `<runtime_root>/paper/paper.db`. Existing paper accounts are copied from the old database on first write. Their historical NAV stays separate from forward performance.

## CLI

```bash
vibe-trading paper create --label 'US research' --base-currency USD --cash 100000
vibe-trading paper list
vibe-trading paper show ACCOUNT_ID
vibe-trading paper order ACCOUNT_ID --symbol AAPL.US --side buy --qty 10 --request-id example-1
vibe-trading paper settle ACCOUNT_ID
vibe-trading paper history ACCOUNT_ID
vibe-trading paper create --label 'Strategy' --cash 100000 --base-currency USD --strategy-ref RUN_ID
```

The account detail returned by `paper show`, the API and the Agent includes
a `report.gap` date and reason when a close is pending, a balance fails
reconciliation, an excluded date interrupts the series or the adjusted
opening balance is nonpositive. Total return and maximum drawdown remain
unavailable until the series can be reconciled. An applied transfer counts
at the start of its own day. A missing close on that date cannot turn a
deposit into a gain. The chart leaves a gap and current ledger cash remains
visible separately. When the close discloses currency balances, their
converted sum must match recorded cash. Pending FX reservations stay in
that sum once and cannot exceed the original currency balance. Check
the frozen amounts, reservation and quote date with `paper history` to
inspect the original stored rows.

## API

Read with `GET /api/paper-accounts`, `GET /api/paper-accounts/{id}` or
`GET /api/paper-accounts/{id}/history`. Preview a daily run with
`GET /api/paper-strategy?run_id=RUN_ID`. Submit commands to
`POST /api/paper-accounts` under the settings write gate.

```json
{"action":"create","label":"US research","base_currency":"USD","cash":100000,"request_id":"example-1"}
```

Use `account_id` on subsequent requests. Actions include `order`, `cancel`,
`settle`, `attach`, `detach` and `hide`. Reuse the request ID on retries of
create, order, attach and detach. A conflicting payload returns HTTP 409 on
account creation. The server supplies the time. The old advance endpoint has
been retired. Read the account before retrying an interrupted settlement.

## External snapshots and replay

Use `paper_trade` in Agent or MCP, or send the same action to `POST /api/paper-accounts`. MCP takes the action separately and the remaining fields in `params`. Creation always opens a new ledger. Reuse the same request ID only to retry that creation. Opening holdings are settled whole shares in the chosen currency. Omit `snapshot` when using separate `cash` and `positions` fields.

```json
{"action":"create","label":"Mainland","base_currency":"CNY","interval":"5m","request_id":"mainland-example","snapshot":{"cash":50000,"positions":[{"symbol":"600519.SH","qty":100,"avg_cost":1200}]}}
```

```sh
vibe-trading paper create --label Mainland --base-currency CNY --interval 5m --snapshot '{"cash":50000,"positions":[]}'
vibe-trading paper simulate replay.json
vibe-trading paper reconcile audit.json
```

For a one-off simulation, put the following object in `replay.json` or pass it as `simulation` with `action="simulate"`. The optional account ID is a caller label. This action does not create, read or replace saved accounts.

```json
{"market":"cn_a","interval":"5m","account_state":{"cash":50000,"positions":[]},"from_date":"2026-10-20","to_date":"2026-10-20","orders":[{"symbol":"600000.SH","side":"buy","qty":100}]}
```

For `action="reconcile"`, supply `account_state` and `result` (the complete matching receipt). The CLI reads both fields from `audit.json`. An archived matching receipt can also be checked.

Both saved accounts and one-off simulations use the same price checks, fee arithmetic, cash and position checks, and cost basis calculation. A saved account applies dated fees and tracks sellable lots. A one-off simulation uses the fee model in the request. Both share each five-minute bar’s available volume across orders in submission order.

## Saved daily accounts

An order eligible at the open can fill at that price when its limit permits.
When only the day's high or low proves a touch, the ledger books the limit
price at the close. Those proceeds cannot finance opening purchases. A
close-only order still checks just the closing price. A reported zero-volume
bar expires the order as `suspended`. A bound strategy also checks effective
split and dividend terms against its saved configuration before settlement.

## Saved five-minute accounts

The default interval is `1D`. Choose `5m` at creation for a CNY account trading ordinary Shanghai or Shenzhen stocks. Tushare minute access is required. Only one active order symbol or one bound strategy symbol is supported. Strategies still produce daily instructions. After the close and data readiness delay, the ledger replays five-minute bars in sequence and records each fill with its time and fee. A manual order cannot use a bar that began before submission. Cancellation prevents subsequent fills. The bar volume is shared across outstanding orders. Unfilled quantities expire at the end of the session. NAV is daily. Missing minute data leaves settlement pending without a daily fallback.

## Strategy contract

Place a Python file under `<runtime_root>/strategies/`. The `SignalEngine` class
is required; `UNIVERSE` supplies symbols for cash-only accounts.

```python
UNIVERSE = ("AAPL.US",)

class SignalEngine:
    def generate_signals(self, ctx, trade_date):
        history = ctx.history("AAPL.US")
        if len(history) < 20 or ctx.account_state.positions:
            return []
        if history["close"].iloc[-1] > history["close"].iloc[-20:].mean():
            return [{"symbol": "AAPL.US", "side": "buy", "qty": 1}]
        return []
```

History contains **only dates strictly before execution**. For a one-off daily simulation, orders fill at the close. Its isolated process keeps the strategy instance across dates in that call and passes the updated ledger to each invocation. A strategy failure discards the whole simulation.

Saved accounts start an isolated invocation for each decision. Bind an order strategy with a declared `UNIVERSE` or a daily backtest with `SignalEngine.generate(frames)` returning one dated series per symbol. The shared executor validates the output before the account applies its sizing and execution rules. Both paths enforce source validation and timeouts.

## Five-minute cn_a steps

The simulation accepts `interval="5m"` for A-shares. One step covers exactly
one completed session and matches bar by bar against its 48 continuous
five-minute bars. The 09:30 label is the opening
call-auction print, single-priced on 4 of 5 probed days, and is excluded by
policy without an event. A label in 09:15-09:25 or from 14:57 up to but not
including 15:00 is an auction-window anomaly, excluded from matching and
reported as an `auction_window` event; the 15:00 label is a continuous bar.

A symbol with 5m rows but no continuous session bar on a calendar-open day is
`halted`: its position is valued at the last available close (carry-forward),
and an order on it is rejected `suspended` with one
`canceled_after_failed_match` row. A requested 5m symbol whose response carried
no row at all while its daily bar exists is a provider omission and returns
`PAPER_DATA_NOT_READY`, not a halt.

| Field | Values | Default | Meaning |
| --- | --- | --- | --- |
| `interval` | `1d`, `5m` | `1d` | `5m` is cn_a-only and accepts one date per step |
| `session` | `auto`, `cn_a` | `auto` | coherence selector only: `cn_a` requires `market="cn_a"` and does not change the day boundary |
| `path_model` | `bar_median`, `bar_close` | `bar_median` | reference price from each bar |
| `fill_model` | `all_or_none`, `volume_share` | `volume_share` | Allow partial fills across bars |
| `order_volume_ratio` | number in `(0, 1]` | `1.0` | Shared fraction of each bar with `volume_share` |

A market order can start filling at the first continuous bar whose gates pass. If a
buy is blocked at the upper price limit or a sell at the lower limit, it is
canceled immediately and cannot fill on a later bar even if the price reopens.
The result contains one `canceled_orders` entry with the existing
`canceled_after_failed_match` reason and a detail naming `limit_up` or
`limit_down`, plus a `price_limit` event; it is not a rejected order. A limit
order blocked by the price band instead stays open until it fills or expires at
the end of the session ([JoinQuant API guide, order processing](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf)).
The default daily pt-v1.1 contract is unchanged and
continues to report its established rejection reasons.

A resting limit follows JoinQuant's bar matching: a buy triggers only when
`bar.low < limit` (its 委托价 above the bar's low) and a sell only when
`bar.high > limit` (its 委托价 below the bar's high), and a triggered fill
executes at the order's 委托价 rather than the bar reference. Equality does not
fill, so a bar that only touches the limit leaves the order resting, and a limit
that never triggers is canceled at session end (15:00 on a complete session). On
the first bar with volume, an already-marketable reference (`ref < limit` for a
buy, `ref > limit` for a sell) fills at that strictly better price instead,
which wins over the 委托价 even when the bar also crosses.

For each symbol, market and limit orders share
`floor(bar volume × order_volume_ratio / lot) × lot` shares in submission order.
Only successful fills consume volume. A zero-volume bar never fills.
The public five-minute default is `volume_share`. Each partial fill pays its
own commission. Remaining shares can trade on later bars at those bars’ prices.
At session end unfilled market quantities receive `canceled_after_volume_cap`
and resting limits receive `canceled_after_failed_match`. With explicit
`all_or_none`, the full quantity must fit within one bar’s remaining volume.

A pt-v1.3 result adds `order_states`: one row per submitted order, in
submission order, with exactly `order_id`, `status`, `add_time`, `amount`,
`filled`, `price` and `side`. `add_time` is the cn_a session open
(`YYYY-MM-DDT09:30:00+08:00`), `amount` is the requested quantity, `filled` is
the executed quantity and `price` is `0.0` when nothing filled.

Inside the five-minute session (the daily path builds no order book), order
statuses use JoinQuant's `OrderStatus` vocabulary: `held` means fully filled
and terminal, `canceled` and `rejected` are also terminal, and `new`, `open`
and `pending_cancel` are not. JoinQuant's `filled` (partially filled, residual
still in `open_orders()`) is reachable under `fill_model="volume_share"`; with
the explicit all-or-none path it is not reached. A pt-v1.3 result exposes these
states in `order_states`; the daily path keeps them internal.

The matcher walks a shared chronological timeline across the supplied symbol
frames, so later proceeds cannot fund an earlier order. At a shared timestamp,
orders are evaluated in caller submission order, including the cash check;
there is no implicit sell-first priority. Each symbol tracks its own first
positive-volume bar for the better-price rule. This engine behavior does not
relax the public tool's single-symbol provider limit below.

The 5m leg uses Tushare `stk_mins` and is resolved separately from the daily
chain: Tencent's raw loader serves daily bars only. The measured provider limit
is one symbol per step (1 call/minute, 1 call/hour and 2 calls/day; a refused
call still consumes the daily budget), so a 5m step with two order symbols is
refused before any fetch. Split the orders across steps or use `interval="1d"`.
Orders mode derives the 5m universe from the order symbols; strategy mode
requires a non-empty `UNIVERSE` and refuses any order outside it. When no
5m-capable loader is configured, the step returns `PAPER_DATA_NOT_READY` naming
the loader instead of reading the daily source as a 5m source.

A step with `"orders": []` issues no `stk_mins` request. Its NAV comes from the
daily leg and follows the `interval="1d"` contract exactly: without the target
daily bar it returns the same `PAPER_DATA_NOT_READY`; with the target daily bar
it produces the NAV row from that day's closes.

The options below apply to a one-off simulation. Saved accounts use the ledger rules above.

Daily data supplies the prior close for price-limit bands and the final NAV.
The band and cash gates check the price the fill would execute at, so a 5m
market order is gated at its bar reference and a resting limit at its 委托价;
a limit order waits while its side is blocked by a price limit, while a blocked
market order is canceled immediately. Zero-volume bars cannot fill. Corporate
actions remain fail-closed.

## Caller cancellation (pt-v1.4)

The stateless 5m step can replay a caller's cancellation plan alongside its orders. A non-null `orders[].order_id` or `cancel_schedule` selects pt-v1.4. Missing or null fields keep v1.1/v1.2/v1.3 behavior; an explicit empty schedule selects v1.4 without requesting a cancellation. This is single-day, `market="cn_a"`, `interval="5m"`, orders-mode research only. Saved accounts and strategy mode do not accept this extension.

For example, a complete step payload can name an order and stop its future matching at 09:40:

```json
{
  "account_id": "research-example",
  "market": "cn_a",
  "account_state": {"cash": 100000, "positions": []},
  "from_date": "2026-10-20",
  "to_date": "2026-10-20",
  "interval": "5m",
  "fill_model": "volume_share",
  "order_volume_ratio": 0.1,
  "orders": [
    {"order_id": "entry-a", "symbol": "600519.SH", "side": "buy", "qty": 300, "limit": 10}
  ],
  "cancel_schedule": [
    {"order_id": "entry-a", "at": "2026-10-20T09:40:00+08:00"}
  ]
}
```

The prices and date above are illustrative, not a current quote or a recommendation. The usual market-data readiness and provider limits still apply. Pass the payload as `simulation` in the `simulate` action, or use `vibe-trading paper simulate replay.json`.

IDs are opaque, valid-Unicode strings of 1 to 128 characters; unpaired surrogate escapes are rejected before hashing or transport. Without an explicit ID, the existing lifecycle assigns `pt-<index>` in submission order. Duplicate IDs, including collisions between explicit and positional IDs, and unknown cancel targets are rejected before a provider is resolved or fetched. IDs belong to this batch; this is not a persistent platform order registry.

`at` must use the request date and the exact `YYYY-MM-DDTHH:MM:00+08:00` spelling. Accepted times lie on the five-minute grid from 09:30 through 11:30 or 13:00 through 15:00. Lunch, another date, an unspecified timezone, off-grid seconds and unknown schedule fields are invalid. Events execute chronologically; ties retain schedule input order, independently of order submission order. A missing or zero-volume bar does not erase a scheduled cancellation.

**Timing is a discrete model convention:** cancellation runs before matching at the same bar-end label. A 09:40 request prevents the model's 09:40 match; it does not establish that a real venue could cancel a fill already executed during the 09:35 to 09:40 interval. No intrabar queue, latency or exchange acknowledgement is simulated. The existing `request_cancel` state stops further matching as `pending_cancel`; `settle_day` confirms it as `canceled` at session end. Already executed shares and their fees remain booked. Repeated pending requests are idempotent. A request against `held`, `rejected` or already `canceled` returns a rejected cancel receipt without reversing the ledger or relabeling an existing price-limit or volume-cap cancel.

A v1.4 result always includes the existing seven-field `order_states` plus `cancel_results`. Each cancel receipt has `order_id`, `at`, `status`, `filled`, `remaining` and `reason`, describing the state at request time; final states are reported separately after settlement. `fills`, `rejected_orders` and `canceled_orders` also carry `order_id` so equal-symbol orders remain distinguishable. Caller-canceled residuals use the v1.4-only `canceled_by_caller` token. No frozen rejection or session-event vocabulary changes, and earlier result versions do not gain these keys.

The new model covers the supplied schedule in both `received_state_hash` and `engine_fingerprint`; an ID-only request covers an empty schedule. The state hash still excludes `orders`, including their IDs. It is state/model evidence, not a digest of every trading instruction. Error envelopes use the same schedule parser and omit the hash when its coverage is not computable. The old schemas, fixtures, fee defaults and `RULES_VERSION` remain unchanged.

## JoinQuant parity

Reference: the official JoinQuant API guide,
<https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf>, sections `订单处理`
(order handling) and `OrderStatus`, pp. 12-13. "Our reading" below marks
behavior inferred from that material, not a verbatim quote.

| Area | JoinQuant | This engine (pt-v1.3) | Status |
| --- | --- | --- | --- |
| Request surface | `order_volume_ratio` limits participation | Five-minute simulations default to `volume_share` | Shared across orders |
| Default ratio | The cited 2018 PDF states no default; its example uses 0.25, and live JoinQuant docs may state 0.25 | `1.0`, meaning no reduction; an absent field and an explicit `null` both mean 1.0 | Deliberate opt-in default, not an official default |
| Domain | A ratio is a positive share of volume | `0 < r <= 1`; `0`, negatives, `NaN`, `Infinity`, booleans and strings are rejected | Stricter, fail-closed |
| Cap basis | Each order is limited independently by its own ratio | Orders share one lot-rounded cap for each symbol and bar | Intentional difference |
| Market order | A market order completes against available session volume | Each fill uses the current bar’s price and remaining volume | Intentional difference |
| Limit order | A buy fills when `委托价 > bar 的最低价`, a sell when `委托价 < bar 的最高价`, and `成交价为委托价`; an unfinished order is canceled at day end | Strict `bar.low < limit` for a buy and `bar.high > limit` for a sell; equality rests; a triggered fill executes at its 委托价; the residual rests and is canceled at session end (`canceled_after_failed_match`); on the first bar with volume, an already-marketable reference may fill better | Aligned, strict equality |
| Status names | `filled = 1` means "订单未完成, 部分成交"; `held = 4` means "订单完成, 全部成交" | `filled` is a partial that stays active; `held` is a full fill and terminal; `canceled` and `rejected` are terminal; `new`, `open` and `pending_cancel` are not emitted | Aligned |
| Order state | `OrderStatus` exposes the order's status, amount, filled quantity, price and side | `order_states` has exactly `order_id`, `status`, `add_time`, `amount`, `filled`, `price`, `side`, in submission order; `add_time` is `YYYY-MM-DDT09:30:00+08:00`; `price` is `0.0` when unfilled | Aligned shape, pinned time |
| Session volume | JoinQuant matches within its served trading session | Matching uses the served continuous session: the 09:30 opening call-auction print is excluded (single-priced on 4 of 5 probed days), and a short session caps at its served volume with an `N/48` warning; a zero-volume session is a halt | Disclosed source boundary |

The exact quoted basis is:

- `OrderStatus`: `filled = 1`, "订单未完成, 部分成交"; `held = 4`,
  "订单完成, 全部成交, Order.filled 等于 Order.amount".
- 订单处理: buy `委托价 > bar 的最低价`, sell `委托价 < bar 的最高价`,
  `成交价为委托价`; `一天结束后, 所有未完成的订单会被取消`.
- `set_option('order_volume_ratio')`: the option limits each order
  independently; the cited PDF gives `0.25` in its example and states no
  default.



### Compatibility and rule versioning

Stored results retain their original rule version and fingerprint. New matches use
`pt-rules-v7` for shared five-minute bar liquidity and dated mainland price
limits (see "Matching changes are versioned" below). The fingerprint includes `order_volume_ratio` for a
`volume_share` call, so archived results retain the rule set that produced
them.

### Parity backlog

Four platform gaps remain, plus one disclosed fee divergence:

1. **Slippage.** No spread, market impact, latency or queue-position model; a
   fill uses the bar reference or the 委托价.
2. **Interactive cancel/replace.** v1.4 accepts a predeclared cancel schedule, not new requests during a running session. There is no replace, TIF or interactive cancel API.
3. **Platform-generated order IDs.** Default IDs remain `pt-0`, `pt-1`, ...; v1.4 also honours caller IDs. Neither is a persistent platform-wide order registry.
4. **Venue `pending_cancel`.** v1.4 exposes the model's pending state in `cancel_results` and confirms it through day-end settlement. It does not model a real venue acknowledgement or an observable live pending interval.

Disclosed fee divergence: the cited PDF charges one commission per completed
order, while this engine books and charges every fill separately, so a two-fill
order pays two minimum commissions. The per-fill charge keeps cash and position
accounting exact. Under `fill_model="volume_share"`, a sell is rejected
`insufficient_cash` before booking when its quantized notional minus that fill's
fee would make cash negative; projected cash exactly zero is allowed. Legacy
`all_or_none` behavior is unchanged.

## Independent ledger reconciliation

The `reconcile` action of `paper_trade` accepts the initial
`{cash, positions}` ledger and a successful simulation document. It
replays the returned fills with Decimal arithmetic, independently checks the
per-fill fee schedule, cash, position quantities and fee-exclusive average
costs, cn_a T+1 availability, `end_state`, and each NAV row's cash and
`nav = cash + position_value` identity. A valid result with discrepancies returns
`reconciled: false` and field-level issues; malformed input returns a stable
JSON error envelope.

A cash-only NAV row must have zero `position_value`. Reconciliation uses holdings
at the close of each NAV date, including dates between liquidation and reopening.
A position fully sold by the replay must be absent from `end_state.positions`.
A nonzero residual is a quantity mismatch even if the symbol appeared in the
initial ledger; an explicit zero-quantity ending row is reported separately.

This is a ledger audit, not a second market replay. The step document does not
contain the bars behind `position_value`, so that market value is not
recomputed. `received_state_hash` and `engine_fingerprint` are not recomputed
either, and duplicate fills cannot be detected without stable order ids. These
limits are listed in `not_verified`. The tool fetches no data, reads no broker
state and writes nothing.

## Known limits

- **Zero-calendar markets (HK/US).** A mid-range candidate weekday with no bar
  for any symbol is inferred closed: the day is recorded as
  `market_closed_inferred` with a warning, no NAV row is produced for it, its
  orders are rejected `suspended` and positions carry the last available close
  forward. An all-market zero bar
  on the target day is `PAPER_DATA_NOT_READY` (retryable), because a provider
  outage looks identical; a saved-account advance then returns `committed:
  false` and leaves the account unchanged, since a result with an empty
  `nav_series` is never committed. A single-symbol zero bar on a day another
  symbol traded is `suspended` with carry-forward valuation.
- **5m payload integrity.** A zero-volume 48-bar session is a halt: the day is
  dropped with a warning, orders are rejected `suspended` and positions are
  valued at the last available close. Off-grid continuous labels (for example a
  1m payload served as 5m) and continuous bars that are all NaN are provider
  faults, so the step returns `PAPER_DATA_NOT_READY` instead of a session.
- **The provider's bar count is authoritative.** There is no 48-bar gate: a
  session assembled from fewer bars still fills, and the `N/48 continuous bars`
  warning is returned in the step's `warnings`. Run a same-day step only after
  the session has settled, or the step prices a partial-session bar.
- **5m halt detection needs 5m evidence.** A requested 5m symbol with no row at
  all while its daily bar exists is a provider omission and returns
  `PAPER_DATA_NOT_READY`. A symbol that produced any 5m row (the 09:30 auction
  print counts) but no continuous session is `halted`, not data-not-ready.
- **5m strategy UNIVERSE is strict.** An order on a position outside the
  declared `UNIVERSE` fails the whole call, so such a position cannot be reduced
  by a 5m strategy step; use the 1d step for that.
- **Matching changes are versioned.** `pt-rules-v7` dates the mainland price
  limits: ChiNext is 10% before 2020-08-24 and includes 302 codes, main-board ST
  stocks move from 5% to 10% on 2026-07-06, STAR funds are 20% from 2020-08-21
  and funds on the SZSE ChiNext list from 2020-08-24. Fund bands use a ¥0.001
  tick. An estimated band is not applied in a new listing's first sessions when
  the price is more than 1% of the previous close beyond it. `pt-rules-v6` shares bar volume across orders.
  `pt-rules-v5` used independent caps. `pt-rules-v4` identifies chronological
  matching across symbols and submission order at shared timestamps.
  `pt-rules-v3` identified the immediate price-limit market cancellation;
  `pt-rules-v2` identified the corrected
  full/partial order statuses and 5m limit-fill rules. Each rule version has a
  different engine fingerprint even with identical bars and model settings;
  archived results retain their original version.

## Data and model limits

Execution requires raw prices. Tencent's unadjusted endpoint serves A-shares/HK;
raw-capable providers such as Sina serve US stocks. These paths are separate
from adjusted backtest feeds. Adjusted/unknown price calibers are rejected.
A-shares also require an available, complete ClickHouse trading calendar;
missing dates return `PAPER_DATA_NOT_READY`, not guessed holidays. ClickHouse
historical bars retain priority on overlapping dates.

Price/volume ratios cannot establish a split. Split-like discontinuities return
`PAPER_DATA_NOT_READY` without multiplying holdings. Other unresolved
discontinuities reject affected orders and disclose the issue. Automatic action
reconciliation and cash dividends are not implemented. NAV is not total return.
A-shares are included in the raw-price discontinuity checks.

Daily fills are all-or-none. Five-minute fills share each bar’s volume as described above. HK lot fallback is disclosed. A daily bar flagged for
invalid OHLC is excluded from fills, position valuation and the A-share
heuristic price-limit reference. Valuation uses the latest eligible close on
or before the valuation day, falling back to average cost with a warning.
Heuristic bands use an eligible close strictly before the matching day.
When a rejected row has a positive finite close, the bar fingerprint also
covers its date and replacement close (or the absence of one).
This is not broker-execution simulation. Settlement, margin, options
and cross-market phases in #1938 remain follow-up work.


## Personal strategies

Open `/paper-trading?personal` to inspect learned versions and review windows. Give the agent the full file in chat, or use `GET` and `POST /api/personal-strategies`.
Use a single account and market. Upload a complete CSV with
`datetime,symbol,side,qty,price,fee` (include zero fees explicitly), opening
cash in the market currency and a completed session through which all activity
is covered. Include losses, starting positions (`--initial`) and signed external
cash flows (`--flows '{"2025-04-01":5000}'`) where applicable. Reimport the full
history with the same `--source-id` to extend coverage. Reconcile past changes
before starting a new segment. Portfolio snapshots can cross-check balances.

```bash
vibe-trading paper import --journal-path uploads/trades.csv --cash 100000 --through 2026-09-30
vibe-trading paper strategies
vibe-trading paper review --source-id SOURCE --version VERSION
vibe-trading paper backtest --source-id SOURCE --version VERSION --robustness
vibe-trading paper backtest --source-id SOURCE --version VERSION --target 00700.HK 00005.HK --hk-lot-sizes '{"00700.HK":100,"00005.HK":400}' --cash 1000000
vibe-trading paper track --source-id SOURCE --version VERSION --label 'Forward' --request-id forward-1
vibe-trading paper settle ACCOUNT_ID
vibe-trading paper compare ACCOUNT_ID
vibe-trading paper switch ACCOUNT_ID --version NEXT_VERSION
vibe-trading paper stop ACCOUNT_ID
```

Check the example lots against the target venue before use. A target pool must
have been available at evaluation time. A transfer creates a separate run for
ordinary simulation. Personal backtests, matched replay and forward settlement
use the same ledger, native share units and ex-date corporate actions. Dividend
coverage depends on the source. With robustness enabled, a target-weight
reference is available when the test period has no corporate events. Inspect
`artifacts/skipped.json` for desired allocations below one trading unit.
Matching consumes each observed and simulated entry once within three trading
sessions on either side. Precision uses simulated entries as denominator.
Recall uses recorded entries. F1 is their harmonic mean. Holdout windows can overlap and must not be compounded.

Only accepted personal versions can start tracking. Check the latest cash and
inventory before activation. A backtest is optional. Use a stable request ID for
retries. Settlement is explicit and can require multiple passes. Comparison
waits for a shared close and reports the shadow return minus the source return
in percentage points. The closing equity gap in account currency includes
fee savings, overlapping execution price differences, unmatched trade cash,
closing position values, dividend differences and cash for fractional shares.
Read the cash and position terms together. The residual retains any remaining
difference, including rounding. See the [portfolio guide](../../../guides/portfolio-and-brokers.md).
Stopping preserves history. Legacy shadow reports remain historical research.

For an ordinary manual account, queue an explicit conversion with
`vibe-trading paper fx ACCOUNT_ID --from-ccy USD --to-ccy HKD --cash 1000`.
Each managed account has one market and settlement currency. To track a
multi-market portfolio, import and start separate independently funded accounts.
Settle each, then run
`vibe-trading paper combine --account-ids US_ID HK_ID --base-currency USD`.
The combined view uses common local session dates, with separate closing clocks
and a common USD cross dated at least two calendar days earlier. A missing
rate or an intervening flow on a non-common date breaks the series. No shared
buying power, automatic conversions or order routing are implied.

Add `--transfers '{"2026-01-02":{"MSFT.US":5}}'` to an import for settled
pre-open share movements. Negative quantities withdraw shares. The previous
close values both legs and acts as entry basis for incoming shares. Use only
for transfers matching that convention. Do not also count their value as cash.
An incompatible market, unknown holding, insufficient deliverable quantity,
same-day corporate event or late change requires reconciliation.
To correct earlier history, import the complete corrected export with
`--source-id SOURCE --reconcile-from LATEST_VERSION`. This forks the source.
Stop the previous account and verify the new opening preview before tracking.
Original history remains intact. A fork cannot be combined with its parent.
