# Portfolio and broker connections

For ETF exposure, stress tests, cash-only drafts, journal matching, attribution and links to Projects, see [Portfolio review · December 27](portfolio-2026-12-27.md).

When editing `portfolio.json` or sending settings through the API, use JSON booleans for `enabled` and `include_cash`. Both default to `true` when omitted. To disable a source, set `"enabled": false`. A quoted value such as `"false"` blocks refresh and hides holdings until you correct the setting and reload Portfolio.

### Import an extraETF holdings export

Open **Portfolio → Manage accounts → Import extraETF Investments**, choose the official Investments CSV, confirm the number of holdings in extraETF, and choose the maximum file age you accept. Add the imported source, save, and refresh. Transactions, dividends and X-Ray exports are not holdings and are refused. Imports are local file evidence, separate from broker connections; no extraETF login or browser scraping is used.

```bash
vibe-trading portfolio import-extraetf ~/Downloads/Investments.csv \
  --label "extraETF export" --expected-positions 27 --max-age-days 7 --select
vibe-trading portfolio refresh
vibe-trading portfolio show
```

The row count and age above are examples to replace with your own. The entire import fails on an unreadable row, count mismatch, missing price, future file time or expired freshness policy. File mtime is labelled as file mtime, never as a price observation; copying a file can change it. `Portfolio ID` keeps accounts separate even when they hold the same ISIN. Imported totals are quantity × exported price and **exclude cash and other assets absent from the export**. Select disjoint sources: an extraETF view can include accounts already selected through broker connections.

Choose a reporting currency in **Manage accounts**. The 30 supported codes are USD, CNY, HKD, EUR, GBP, JPY, SGD, CAD, AUD, CHF, NZD, MYR, KRW, BRL, CZK, DKK, HUF, IDR, ILS, INR, ISK, MXN, NOK, PHP, PLN, RON, SEK, THB, TRY and ZAR. The dashboard uses [Frankfurter daily reference rates](https://frankfurter.dev/v1/) and stores the reference date separately from the retrieval time. Each historical point uses its own saved rates. A missing rate leaves a gap in that currency. No account or holding identifiers are sent to the FX provider. An unavailable currency fails valuation. Cached rates are labelled stale and cannot produce a rebalancing proposal. An ISIN identifies a security but not its trading venue: imported holdings remain excluded from historical risk-series tools until that identity is resolved.

Connection IDs are compared after trimming surrounding whitespace and ignoring case. If the registry contains duplicates, **Open connection center** lists the conflicting IDs separately. Check the original account bindings in a backup of `connections.json` before correcting the file. Reload the page and confirm the selected accounts before refreshing. The app never picks a duplicate by row order or merges its credentials. A selected conflict blocks the portfolio view and cancels affected weight research before a prompt or result can be released. Unrelated IDs remain available through the connection center.

Portfolio uses the order in which refreshes were saved to identify the latest attempt and the preceding complete snapshot. If the computer clock moves backwards, an earlier success cannot override a newer failure or a login change. The last successful time is omitted if it would come after the failed attempt. Account and combined value charts stop at a reversal in their observation times. A change comparison requires the starting snapshot to have been saved first and timestamped earlier. No weight signal is generated for a reversed or equal-time pair. Correct the clock and refresh again to establish a forward interval. The original captures remain on disk.

The combined value curve stops when the account identity or read origin changes. A snapshot containing two results for the same connection cannot establish the portfolio total. A failed account read can show the time of a previous successful read from the same connection and origin, but contributes no balance.

Only one refresh can run at a time for each portfolio database, including across CLI and Web processes. A second request stops before fetching FX or balances and the API returns HTTP 409. You can still read the last saved snapshot. Reload the page after the active refresh finishes. If that process exits, you can retry without removing any files.

When only the display currency changes and the snapshot already contains that rate, **Save currency** reuses the stored observation without requesting balances or writing a new history point. If the rate is missing, **Save and refresh** requests a new observation. Pinned reads retain the original display currency. A proposal uses the selected currency with the pinned rates and identifies the original currency in `captured_currency`.

Portfolio checks each conversion against the saved rate table, any separate USD/CNY or USD/HKD quote and the captured reporting total. If these disagree, the chart leaves a gap for that currency and the change report returns `missing_fx`. Other reproducible conversions remain available. For example, a conflicting HKD quote hides the HKD amount while preserving the recorded USD balance. Refresh the portfolio or select another currency. The snapshot API retains the recorded fields for inspection and flags affected currencies in `fx.unavailable_currencies`. The CLI and Web view show a dash for those conversions. Existing snapshots are unchanged.

**Listing identity** keeps the same ticker on different markets separate. For example, `US:TD` and `TO:TD` have independent weights. Hong Kong codes with different leading zeros share a weight. A conflict between listing and quote currency leaves the row visible as `UNRESOLVED` and outside the risk basket. An ambiguous mark cannot trigger a weight investigation for the matching ticker. Historical snapshots retain the original grouping. If a previous grouping changed, refresh and review the new IDs before requesting an allocation.

**Allocation proposal** requires priced long-only positions. Holdings and cash must reconcile to each account’s net assets before accounts are combined. A short position offset by another account’s long position still prevents a proposal. The calculator accepts user-defined percentages totalling 100% and shows value changes for review. It creates no orders, quantities, taxes or fee estimates. The same operation is available through `POST /api/portfolio/rebalance`, `portfolio_summary(snapshot_id=..., target_weights=...)`, or:

```bash
# targets.json maps the snapshot's holdings canonical_id (or CASH) to fractions.
vibe-trading portfolio rebalance --snapshot-id <snapshot-id> --targets targets.json
```

### Compare independently funded accounts

**Missing cost or profit data.** A position can have a current market
value without a known unrealized gain or loss. Portfolio uses the
broker’s reported unrealized P/L, including an explicit zero. If the
field is absent or blank, Portfolio can calculate it from a positive cost
basis and a valid price. An invalid reported amount leaves the result
unavailable. If any position in a combined holding lacks P/L, its combined
P/L stays blank in the CLI and null in the analysis API and Agent.
Complete prices still support market values and weights. The individual
positions and CSV retain the available amounts for each account.

**Partial refreshes.** Only successful sources contribute to the displayed subtotal. When reopening a snapshot, Portfolio checks the USD subtotal against those accounts, including when another connection was excluded as a duplicate. It checks the source, broker, profile, counts and priced subtotal of each stored position list. A failed source cannot supply positions or a balance. If these checks fail, refresh before relying on the aggregate. Account comparison can still show independently reported balances. Risk measures require positions from the matching account and profile.

**Portfolio history.** Use `vibe-trading portfolio history --limit 180`, authenticated `GET /api/portfolio/history?limit=180` or ask the Agent for `portfolio_summary(history_limit=180)`. Request 1–2000 recent complete snapshots for the selected sources, oldest first. Use the same arguments with `page_cursor` for later Agent pages. Restart if the history changes. The series excludes local Paper and Shadow ledgers. The `environments`, `includes_test_data` and `partial_valuation` fields describe the scope. A holdings-only source or excluded cash means the combined figure may cover only part of the assets.

[Frankfurter v1](https://frankfurter.dev/v1/) normally publishes around 16:00 Frankfurt time on working days. Portfolio allows an extra hour for publication. Before 17:00, it accepts the previous publication or a same-day update. From 17:00 it expects the current working day's rates. Weekends and [TARGET closing days](https://www.ecb.europa.eu/ecb/contacts/working-hours/html/index.en.html) carry forward the last working day. This checks the reference date at retrieval, including when reading historical snapshots. It does not certify an intraday price. If the first response is outside this window and there is no usable cache, check the system clock and retry after publication.

If the same provider returns an earlier reference date, Portfolio keeps the newer saved table and marks the valuation as cached. A correction for the same date is accepted. A response with repeated JSON fields cannot replace a saved table. If both the response and the saved table are invalid, refresh stops without saving a valuation. A valid response can repair the cache. Older per-pair caches can supply CNY and HKD together only if their timestamps identify the same instant. Otherwise, retry refresh when the reference feed recovers.

A snapshot without explicit FX freshness confirmation remains available for inspection. It cannot support a rebalancing proposal or a value change comparison. The original archive is unchanged.

A complete read can use cached rates. If FX freshness is unconfirmed, the time remains on the chart with `fx_stale=true`, null USD and CNY totals and no converted values. Even USD can depend on foreign currency balances. The original snapshot remains available for inspection. The daily change is unavailable if either the opening or current observation uses cached rates. Balance differences can include transfers. Use a reconciled journal for investment returns.

Open **Portfolio → Account comparison**, run `vibe-trading portfolio accounts`, request `GET /api/portfolio/accounts` or ask the agent for `portfolio_summary(account_overview=true)`. The agent sees aliases. Broker and imported rows use the selected USD snapshot. Local Paper and Shadow rows use each visible account’s latest ledger close in its base currency, even when a broker snapshot is pinned. A provisional or hindsight close leaves the values blank. Click the simulation name to open its ledger. The comparison has no combined balance or execution controls. Invested exposure divides identified market value by independently reported net assets when those values are available and net assets are positive.

A broker login change starts a new curve, even when you switch back. Older snapshots remain in the archive. A failed read leaves a dated gap in that account’s history. Paper and Shadow also show gaps for pending closes and flag balances that fail reconciliation. For each saved closing position, Paper checks quantity times price times the frozen currency conversion against its value. The sum must reconcile to the invested balance after rounding. Inconsistent holdings leave a gap in the Portfolio curve and suspend Paper performance. Older closes without a holdings record still use the cash, invested balance and dividend checks. A posted Shadow transfer appears under the date in Account comparison even if settlement pauses before the first closing valuation. The history shows a gap for that date. NAV, cash and exposure stay blank until the close is confirmed. A retry fills in the same observation. Scheduled transfers that have not posted are excluded.

Expand **Cash** for each account to see the amounts behind its reported
balance. Each row shows the original currency, the rate in account display
units per original unit, and the converted value. The total already includes
these amounts. A broker may report one consolidated cash value. Its available,
withdrawable, frozen and settling amounts can overlap and are displayed
separately. They do not increase the balance. A missing field stays blank.
When a source excludes cash, the included amount can differ from account equity.
For example, a USD 1,000 account with USD 200 of cash contributes USD 800
when cash is excluded. Account comparison shows this subtotal next to the
account name and leaves NAV, cash and NAV-based ratios blank. Select the
subtotal to see its own history. Changing the cash selection starts a separate
history. MT5 and eToro use reported equity without a separate cash leg.

For MT5 and eToro, the holdings table and `portfolio show` list signed
contract exposure in USD. Positive amounts are long and negative amounts
are short. A blank or dash means unknown. Opposing MT5 positions remain
separate. The CSV field is `contract_exposure_usd` and the Agent receives
anonymous rows in `context.contract_positions`. Never add these amounts
to account equity or use them as market values for equity weights.

If the eToro account summary and either direct holdings read identify
different accounts, Portfolio excludes that refresh and starts a new
history on recovery. A valuation error alone leaves a gap in the same
account history. No account ID is included in the conflict message.

In the accounts response, `valuation_basis=cash_excluded` uses
`included_value` for the subtotal. It can differ from the sum of marked
positions. Toss and extraETF supply only holdings, so their rows use
`valuation_basis=holdings_only` and chart `invested`.

Portfolio rebuilds each complete USD total from the account balances
before displaying the combined curve or using a snapshot as a baseline.
If only the combined total disagrees, the individual account histories
remain available.

Binance spot, Toss and extraETF totals come from individual holdings.
Portfolio checks the position count, marks, conversion rates and subtotal.
For extraETF it also checks the import ID and expected holding count.
A mismatch leaves a gap in that account's curve and excludes the snapshot
from combined history and change attribution. Other accounts retain their
own valid observations. Refresh the connection or reimport the original
export to capture a new valuation.

Paper and Shadow freeze their currency balances and rates at the same
instant as the positions for each new close. Pending Paper FX reservations
are included in cash until the conversion settles. The **Reserved for FX**
line reports how much of a balance was committed at capture. It does not
establish buying power. Neither an account comparison nor moving the chart
slider requests a quote, changes balances or executes a conversion.

The same data appears under `cash_breakdown` in the CLI, API and Agent tool.
The `basis` is `reported` for a broker and `ledger` for simulations.
Each entry in `legs` gives `currency`, `amount`, `rate` and `value`.
The separate `disclosures` use the broker's stated currency and retain
signed amounts. The optional `rate_date` is the rate observation date.
On the history chart, move the date slider to see `cash` and
`cash_by_currency` for that observation. A missing, stale or inconsistent
breakdown leaves those fields absent. Older Paper closes without currency
evidence never borrow balances from the current ledger.

For Paper and Shadow, a saved currency breakdown must reconcile to closing
cash after conversion and rounding. A reservation cannot exceed its currency
balance. Foreign cash uses a frozen rate dated two to nine calendar days
before the close, matching settlement. A conflict leaves a gap on the
affected date and suspends performance across that interval. Earlier valid
observations remain visible. Legacy balances without a readable currency
breakdown still undergo the aggregate balance checks.

**Dividends still due at close.** For Paper and Shadow, expand **Still due at
close** in account comparison or select a historical date. Each unpaid
currency amount uses that close’s saved rate, even after the shares are sold.
The amount is included in net assets and excluded from cash and position
exposure. For example, USD 100 cash, USD 3 unpaid and HKD 78 unpaid at
HKD 7.8 per USD give USD 113 of net assets if there are no positions.

The CLI, API and Agent expose `dividend_receivable` on the account and
on the corresponding history points. Its `total` is in the account currency.
Each entry in `legs` shows the original currency and amount, conversion
rate and translated value. Round after adding the converted amounts.
A foreign dividend requires a saved `rate_date` in the settlement window.
A mismatch with the stored total leaves a gap at that close.

Expand gross exposure to see long and short values, the largest holding, concentration and net exposure by quote currency. Shares and spot balances of the same instrument are netted within an account. For example, if the venue and currency agree, a long position of 15 shares in `700.HK` and a short position of 5 in `HK.00700` in one account contribute 10 shares of exposure. In separate accounts the positions contribute 20 shares of gross exposure and 10 shares of net exposure. Gross exposure sums their absolute market values and the absolute USD exposure of each eligible contract leg. HHI sums squared shares of gross exposure. Currency exposure excludes cash. Account exposure ratios require a full account valuation. These measures use marked values and do not estimate derivative sensitivities. Missing, stale or unreconciled marks leave exposure unavailable. For a full account with separate cash and securities, marked positions plus cash must match the saved USD net assets. A shortfall or excess leaves the reported balance visible but hides account exposure ratios. Use **Value change by account** to check how the unexplained difference changed across snapshots. Paper and Shadow group lots by the symbol, market and currency checked at settlement. Extra broker identifiers on a simulated lot cannot change its weight or currency. Paper records holdings at new closes only. Old balances cannot reconstruct past lots.

With two or more broker sources, expand **Broker exposure across accounts**. The `broker_risk` section of `portfolio accounts`, `GET /api/portfolio/accounts` and `portfolio_summary(account_overview=true)` uses the same snapshot. Each percentage uses combined USD net assets as its denominator. A long worth $100 and a short worth $40 in separate accounts contribute $140 gross and $60 net. Concentration uses each instrument’s share of gross exposure. The account count measures selected connections. Check that they represent distinct accounts, especially where a broker supplies no account identifier.

Only complete, reconciled connections in one environment with the same read origin qualify. The combined view covers identified shares, ETFs, spot balances and supported MT5 and eToro contracts. Unsupported contracts, missing notionals, imports, unresolved listings or stale FX leave the combined figures unavailable. Local Paper and Shadow balances stay separate. No execution permission changes.

For contracts, `broker_risk.positions[].contract_scope` distinguishes a broker instrument from a share with a similar name. MT5 symbols are specific to the terminal, so each account has its own group, identified by its number in the snapshot. The same symbol in two terminals can represent different contracts. This can understate concentration if the exposures refer to the same underlying. eToro groups by instrument ID and requires matching labels. A long and a short count separately toward gross exposure even within a single MT5 account. Signed exposures determine the net. When `currency_excludes_contracts` is true, `currency_net` covers only non-contract positions. A USD notional does not establish a USD currency position.

Select an underlined balance in Account comparison to open its history. Move the slider or use the arrow keys to inspect individual observations. The horizontal axis follows observation order. Broker and imported rows use the latest 90 snapshot records through the selected observation, retaining only the same source, binding, environment, origin, valuation version and cash setting. They use the USD value at refresh time. A failed account read, stale FX or an incomplete derived Binance value leaves a gap. If the selected snapshot has cached or unconfirmed rates, Account comparison also leaves converted balances and exposure blank. The API, CLI and Agent report `failure_kind: stale_fx` for affected rows. Refresh rates and capture a new snapshot. You can still inspect earlier confirmed observations and independent Paper and Shadow closes. An unrelated account failure does not erase a confirmed balance. Legacy broker records without a binding are omitted.

Local simulations show up to 90 observations in their own base currency. For an active strategy with a readable attachment, Portfolio checks the exchange sessions from the first eligible decision through the account’s settlement cursor. A missing close or missing execution isolation stamp leaves a dated gap, even if the entire decision and valuation disappeared. If the latest close is missing, the balance and exposure stay blank. The check skips future sessions and does not require a strategy stamp on earlier account valuations. If the attachment clock or market is unavailable, only recorded observations can be shown.

Provisional and hindsight marks leave gaps. Short Shadow histories also include the matched opening valuation when available. Recorded net transfers include securities at their booked value. A missing transfer field does not establish that there were no flows. Balance changes alone cannot establish investment returns. Use journal attribution or matched Shadow returns for that question. The API and CLI expose these observations under each row’s `history`. The anonymous Agent summary defaults to the last five observations per account. Use `portfolio_summary(account_overview=true, include_curve=true)` for up to 90 per account. Follow `next_page_cursor` as `page_cursor` with the same inputs. Each top-level `history` record carries its account alias, environment and currency. Match aliases only within that response and its pages.

Shadow comparisons use the latest common confirmed date with the linked imported journal. They show the return difference, fees, drawdown and buys by symbol and day, including additions to existing positions. For all executions after the opening date through the last common close, each symbol and day counts once. Split fills add up separately for buys and sells. The five groups are real only, Shadow only, different sides, same sides with different quantities, and matching sides and quantities. For each common date, symbol and side, multiply the smaller quantity by the difference between volume-weighted execution prices (journal minus Shadow for buys, reversed for sells). A positive amount favors Shadow. Timing can affect this comparison, so it cannot isolate slippage. Dividends and asset transfers are excluded from fill counts.

A `ledger_evidence_break` pauses the comparison at the last reliable close. Check the Shadow account currency against the journal market, the built-in strategy settlement stamp, and each filled order against its execution receipt. The simulator books one receipt per filled order. A missing, duplicate, retrospective or mismatched receipt stops the series, including its contribution to combined returns. An incompatible account currency also excludes the opening valuation. The separate account balance view still reports the ledger balance. Check the source records before relying on a later date.

A journal can add its first split or dividend after the previous closing date. Changing an event within the frozen history still requires reconciliation. For shares held overnight by Shadow, the simulated split ratio must match the journal’s terms even if the real account sold earlier. Combined comparisons also check those shares against other accounts after the common opening date. A position opened after the split is exempt from that day’s check.

When the first affected session can be identified, the comparison includes `evidence_break.date` in the exchange calendar and `evidence_break.check`. The date marks the failed check. The separate `through` date is the last reliable common close. A problem with the opening currency or an undated posting may leave the date unknown.

| Check | Records to compare |
| --- | --- |
| `transfer` | External cash, transferred quantities and prior marks, and their posting events at the open. The net amount alone cannot establish the transfer. |
| `decision` | The strategy version bound before the session cutoff, its decision inputs and the execution record for that session, including days without trades. |
| `execution` | The order’s link to the decision, opening time, currency, side, quantity, positive price, recorded data source, rules version and each fee component. |
| `close` | Settlement status, overnight split ratios against the frozen journal, posted corporate credits, cash after each fill, closing market value and total equity. A cash mismatch can also come from a wrong execution price. |

Shadow recalculates each execution fee from the order’s saved fee schedule and
overrides, trading date, market, side, quantity, price and ETF classification.
It compares every component before rounding the sum to the booked fee. A shift
between commission and levy stops the comparison even if cash still balances.
A fill must name a data source and match the account’s rules version. These
checks use the local ledger and do not independently verify market prices.

The replay starts with the journal cash copied at the opening close. It applies dividends, the cash leg of external movements, fills in booking order and fractional cash. A security transfer changes holdings without adding its value to cash. The opening cash and quantities must match the copied account. On days with recorded closing lots, the comparison also checks the quantities after splits, transfers and trades and recomputes the total market value from the saved closing prices. All lots of one symbol must use the same close. When both books hold that symbol, the Shadow close applied to the journal’s own quantity must reproduce its recorded value at journal precision. A mismatch stops both individual and combined comparisons at the prior reliable close. A legacy day without saved lots has no independent position check. These checks establish internal consistency of the recorded amounts. They cannot authenticate a broker statement or prove a fill price against an independent feed.

Shadow checks each recorded close against the cent-rounded ledger before using the original lot values for returns, exposure, and the equity gap. The cash balance stays at settlement precision. For a transfer of securities, the original share counts and previous closing prices plus the cash leg must agree with the recorded flow. This keeps a full withdrawal from leaving fractional capital or showing a spurious loss. Older closes without lot records retain their posted precision. For combined returns, Shadow applies each transfer in the account currency before converting the remaining capital at the opening rate.

For a personal strategy, Shadow checks the version used on each day. A switch can leave an unused decision for the next session under the old version. Only the decision linked to that day's executed basket counts. Two basket receipts for the same account and session stop the comparison, even if one receipt has lost its decision record. Receipts for another account do not affect the comparison. The simulator may compute a built-in rule later using earlier closes. Its recorded computation time must match the order submission record. The simulated fill time must match the session open. If the check fails, comparison stops at the preceding verified close and leaves the ledger unchanged.

Open **Matched turnover** to see how much trading the price comparison covers.
For each date, symbol and side, value the overlapping units at each book’s own
volume-weighted price. Divide the sum by that book’s gross buys plus gross
sales before fees. For example, if the journal buys 10 shares at $50 and
Shadow buys 4 at $49, the journal covers $200 of $500 (40%) and Shadow
covers $196 of $196 (100%). The price effect is +$4 for Shadow.
A dash means that book had no trades. Zero means it traded but nothing matched.

Read `execution_coverage` in `attribution`, the selected `session_gap` or the
combined `equity_gap`. Each of `real` and `paper` has `matched`, `gross` and
`ratio` (a fraction or null). With no trading in either book the section is
absent. The combined comparison translates turnover at each common interval’s
opening FX rate before dividing. It never averages account percentages.
`buy_effect` and `sell_effect` explain the existing price effect, including
when their signs cancel. A side without a match has a null effect. Do not add
these two components to the gap a second time.

The **Closing equity gap** uses account currency and measures Shadow minus journal at the last shared close. Keep this amount separate from the difference in linked returns in percentage points. In `attribution`, the following components add up to `gap` before display rounding.

| Component | Calculation |
| --- | --- |
| `fees_saved` | Journal fees less Shadow fees, including any fee recorded against a journal dividend. |
| `price_effect` | Price difference on overlapping units as described above. With no matches the value is null and contributes nothing. |
| `unmatched_cash` | Shadow trade cash less journal trade cash, excluding the overlapping price effect. Sales add cash and purchases use cash. |
| `closing_positions` | Shadow closing market value less journal closing market value. Read this with unmatched cash. Buying extra shares reduces cash while increasing holdings. |
| `dividend_effect` | Gross Shadow entitlement on the ex-date less journal credits before fees. The two dates can differ. |
| `fractional_cash` | Cash actually settled in Shadow for fractional shares. |
| `unexplained` | Remaining gap after those six terms. May include rounding or differences in how the journal records corporate actions. |

The interval excludes the shared opening close and includes the last common close.

After a verified full withdrawal, Shadow and combined comparisons still
reconcile closing values and fills. Shadow reconstructs the journal balance
from recorded cash, quantities and archived closing prices. This keeps
rounding residue from appearing as a loss when cash and shares leave
together. Check the two dated return tables.
One side may retain capital while the other has none. A deposit after
a full loss also starts a fresh period. If either series restarts, the
full-window percentage-point difference is unavailable. API responses
include `real_periods` and `paper_periods` in this case. The Paper account
summary measures from its first confirmed close and lists interrupted
periods under `report.periods`. A negative opening balance or an unexplained
closing value without opening capital still stops the calculation.

A journal dividend can arrive after the last shares and cash leave the
account. Shadow checks that the session contains only dividend entries,
that the account holds no shares at the close and that the gross credits
less fees exactly match closing cash. The income appears on the journal
side only. For example, a journal dividend of USD 9 with a USD 1 fee
and no Shadow entitlement gives a Shadow minus journal gap of USD −8.
The unfunded day has no percentage return. The next session starts from
the actual balances on each side. In a combined comparison, each journal
must explain its own credit in its own currency before conversion at
the common closing rate. A credit on one account cannot explain a
balance on another account or on the simulated side.


Open **Dividend details** in an individual Shadow comparison to see the amounts
for the selected session or the full period. A dividend earned on the ex-date
increases net assets immediately. It becomes spendable only when paid. A
payment reduces the receivable without increasing income again. The journal
may record the credit on a later day.

In `attribution.dividends` and `session_gap.dividends`, subtract `journal` from
`earned` to obtain `dividend_effect`. The `paid` amount and closing
`outstanding` balance explain settlement and must not be added to the gap.
These details are omitted when all four amounts are zero. The comparison
checks recorded events against each closing balance. If a payment cannot
be matched by symbol, ex-date, currency and amount, the comparison stops at
the preceding verified close. Older ledgers that credited cash on the
ex-date count the dividend as both earned and paid that day.

The execution counts appear under `executions` and the monetary breakdown under `attribution` in `vibe-trading paper compare ACCOUNT_ID` and `paper_account(action="compare", account_id=...)`. A late transfer can pause comparison. The latest accepted import follows ledger write order even if the computer clock moves backwards.

**Inspect one trading day.** Under the Shadow account in Portfolio, select
the latest shared date to see its change in the equity gap. Open the account
in Paper trading for the full date selector. The signed amount beside each
date is the change since the preceding verified close, in the account currency.
The first opening gap is zero because the two ledgers start from the same
holdings and cash. On the selected date the execution counts and monetary
breakdown cover that day. The return chart remains cumulative.

The CLI and `GET /api/paper-accounts/{id}` include `curve[].session_gap`
in the comparison. `opening_gap + change = gap`. Add the daily fees saved,
matched price effect, unmatched trade cash, change in the position value
gap, dividend difference, fractional cash and unexplained amount to recover
`change` before display rounding. With no matching trades the price effect
is null. Equal transfers cancel out. A break ends the series at the last
verified close. Portfolio account summaries include only the latest
`latest_gap`, dated by `through`.

For the Agent and MCP, use `paper_account(action="compare", account_id=...)`
and pass `next_offset` as `offset` until it is null. Each page holds up to
ten closes in chronological order, starting with the newest page. The
top-level totals always cover the entire matched period. Use the CLI for
the complete strategy version history if a page reports `segments_omitted`.
Finish paging before modifying either ledger.

For two or more independent journal sources, open **Paper trading → Combine shadow accounts**. The comparison excludes repeated journal sources and correction forks. New Portfolio-checked openings also reject two journals matched to the same connected account, even across different snapshot dates. A local fingerprint binds the observed login to the connection at opening. For new live snapshots, Portfolio also keeps a database-local fingerprint of the broker, environment and observed login or grant. Two connection aliases with the same observed identity cannot contribute twice to a combined Shadow comparison. The stable fingerprints stay in the local Portfolio and Paper databases. The snapshot carries a separate check specific to that capture. If the stored key is missing or inconsistent, refresh before opening a new Shadow account. A conflicting opening record stops the combination.

Older openings can identify an exact repeated snapshot when its digest survives. Different grants can still represent the same account, particularly with Longbridge. Journal-only openings and older snapshots without a shared identity cannot establish overlap across connections. Choose independent sources to avoid counting the same assets twice.

Select the reporting currency and expand each source currency to see its contribution. Both columns are in the reporting currency. Each column reconciles opening value plus net transfers, local investment P/L and FX effect to closing value. Each common interval uses the preceding rate for transfers and local gains. The closing balance times the change in reporting currency per local unit gives the FX effect, including translation of that interval’s gains. The displayed FX dates are the first and last observations. Missing rates or unmatched transfers stop the calculation at the preceding verified close. No conversion order or transfer occurs.

Expand an account under **Account contributions over the shared period**
to see its opening balance, transfers, investment P/L, FX effect and closing
value for both the journal and Shadow. The account heading gives its
contribution to the closing equity gap in the reporting currency. If the
account uses another currency, expand that currency inside the account to
see the original amounts. For example, two USD accounts can show gains of
$10 and losses of $10 even when the total is zero.

**Individual coverage** describes the dates available to that account
alone. The amounts use the shorter shared period shown above the totals.
Check individual warnings even if the combined curve looks complete.
An unmatched transfer can end one account's coverage before the others.
With no shared interval, the account warnings remain visible and amounts
are unavailable.

The same `accounts` list appears in API, CLI and Agent results, in selection
order. Each entry identifies the local Shadow account and reports
`anchor`, `through`, `reason`, `stopped` and `currency`. Use `reporting` for the
common-period contribution. Use `native` when present for the same interval
in the account currency. Only the reporting amounts can be added across
currencies. The two views describe the same funds.

For each market, symbol and date in the shared interval, the combined view
checks frozen journal closes, prior prices used for transfers and recorded
Shadow closing lots before translating currencies. If prices disagree,
`reason` is `journal_conflicting_mark` and `conflict` identifies the market,
symbol and date. The curve ends at the preceding shared close. If the opening
prices disagree there is no combined anchor. Each account still shows its
own coverage. Compare the records for that date before reconciling a journal.

Read **Closing equity gap** below the totals or inside a source currency. The same details appear under `attribution.equity_gap` and `attribution.by_currency[code].equity_gap` for `paper combine`, the API and the Agent. The opening gap can be nonzero if one account started tracking earlier. Each shared interval includes all intervening trades, dividends and cash paid for fractional shares, even when one market was closed. Fully matched trades use exact gross amounts. Partial matches allocate gross amounts in proportion to matched units. Each account reconciles its unexplained amount in the original currency before converting all terms at the preceding common rate. The FX term measures the impact of the rate change on the closing gap.

Add `opening_gap`, `fees_saved`, `price_effect` when available, `unmatched_cash`, `position_change`, `dividend_effect`, `fractional_cash`, `fx_effect` and `unexplained` to reproduce `gap`. This is the closing equity difference in the reporting currency. The separate `difference_pp` is the difference in linked returns. A shared transfer is excluded from both accounts’ local investment gains.

Use `vibe-trading paper combine --account-ids ID1 ID2 --base-currency USD`, `paper_trade(action="combine", account_ids=[...], base_currency="USD")` or POST those fields to `/api/personal-strategies`. The response includes `attribution.real`, `attribution.paper` and `attribution.by_currency` when there is a complete interval. Check `reason` and `through` before using a partial result.

### Compare two valuations

In **Portfolio → Value change**, choose an earlier complete snapshot and expand **Position changes**. Asset history follows the selected sources and cash inclusion settings. The daily change uses the first earlier observation on the same local day. The comparison panel instead starts at the previous complete snapshot and follows the selected display currency. Both dates need a saved exchange rate for that currency. Switching currencies never fetches a new quote.

```bash
vibe-trading portfolio changes
vibe-trading portfolio changes --currency HKD --baseline-id <earlier-id> --snapshot-id <later-id>
```

The same comparison is available at `GET /api/portfolio/changes` with optional `baseline_id`, `snapshot_id` and `currency`. The API, CLI and Agent default to USD with the existing `_usd` amount fields. Other currencies use unsuffixed amounts such as `price` and `change`, with `reporting_currency` and both rates in units per USD. A position’s `currency` still identifies its quote unit. Ask the agent to compare holdings using `portfolio_summary(compare_from="previous", change_currency="HKD")` or supply the earlier ID. The agent gets change directions and up to 20 positions per page ranked by absolute value change. The local CLI, API and Web view include signed opening and closing quantities. The agent sees opening and closing sides (long, short or flat) without the quantities.

For MT5 and eToro, **Margin account equity change** compares reported equity at the opening and closing exchange rates. It can include transfers, fees, trading results and currency movements. The comparison adds this amount once under `margin_equity_usd` or `margin_equity`. It leaves that account’s price, FX, position size, cash and unexplained components blank. Other accounts keep their own breakdowns.

**Contract exposure changes** shows opening and closing gross and net amounts in the selected currency. The `contract_changes` rows are separate from the value calculation. Opposite tickets contribute to gross even if net is zero. MT5 symbols are grouped within each account and eToro uses its instrument ID. An absent contract counts as zero only on a complete, reconciled book. Missing notionals, inconsistent counts or a change of account prevent comparison. No pair of snapshots establishes a trade or a realized gain.

If the same listing is classified as both a stock and an ETF across the two snapshots, the comparison lists it in `classification_conflicts`. This skips weight, quantity and opposite-move research alerts for that listing only. The subscriptions stay active. The next pair of consistent snapshots can trigger research again.

When the conflict occurs within an account, its **Unexplained** column names the affected listings (`accounts[].unmatched_listings`). Their values remain in the account totals. The comparison omits their position rows because changing a classification can look like closing one position and opening another. If two accounts disagree but each reports a consistent classification over time, the separate account rows remain available.

Use **Opposite moves across accounts** to find a stock or ETF whose signed quantity increased in one account and decreased in another. For example, +5 to +10 and +1 to −4 leave the combined position unchanged. The filter requires a recognized listing, matching market, asset type and currency. It affects the position table only. The count (`opposing_instruments`) covers distinct matching instruments across the entire comparison, even when the agent reads one page. A flagged row (`opposing_change`) alone cannot establish a trade or transfer.

For a large `portfolio_summary` result, repeat the same arguments with
`page_cursor` set to the returned `next_page_cursor`. Stop when that field is
absent. Pin `snapshot_id` and `compare_from` before the first request when
inspecting a particular pair of observations. If the inputs or observations
change, discard partial results and start again without the cursor.

Each page can contain holdings, accounts, changes, proposal rows, journal
contributions or statement differences. Append each list separately.
Lists can finish on different pages and use different sort orders.
Match holdings by identifier and accounts by alias or journal version.
Totals, warnings and risk tool inputs cover the whole result on every page.
Never add the repeated totals or infer an empty portfolio from an empty
list on a later page. The analysis export and Agent warnings use the same
account aliases as the allocation table. Local source labels stay in the
owner's snapshot.

Expand **Value change by account** to reconcile opening and closing values in the selected currency for each source, including accounts with no position changes. Check each unexplained amount even when the combined difference is zero. Opposite amounts can cancel across accounts. The API and CLI return these rows under `accounts`. Aliases follow the ending snapshot’s account order. The Agent’s change rows omit opening and closing balances. The separate snapshot context still includes current account totals.

For a value change across accounts with different cash settings,
`cash_scope=partial` means the cash line includes only accounts with a separately reported cash balance
and cash enabled. Excluded accounts show a dash and return `cash_usd=null` or `cash=null` in other currencies.
When all sources exclude cash, the overall cash line is also blank and
`cash_scope=excluded`. A holdings-only read must reconcile to the positions.
Missing cash on a source that includes cash still makes the breakdown unavailable.
A change in quantity may reflect a transfer. It cannot establish a trade or a return.

When the listing and quote currency agree, the comparison recognizes equivalent stock and ETF codes such as `700.HK` and `HK.00700` within one account. It keeps different accounts, asset types and currencies separate. A mismatch between the position rows and the account’s recorded counts or priced total makes the comparison unavailable.

History excludes amounts from obsolete valuation versions. A successful observation under an older version can still establish whether the login and connection match. A changed or missing gateway identity blocks access to earlier valuations.

Snapshots retain the reference feed’s exchange rates separately from rounded monetary values. Before comparing ordinary holdings, the service checks each lot’s quantity, price and exchange rate against its recorded USD value. If they disagree, the comparison and related research alerts are withheld even when the account total matches. The account still shows reported net assets, but its invested value and exposure stay blank. Other reconciled accounts retain their individual risk figures. The Agent cannot use an inconsistent snapshot for portfolio analysis. Allocation proposals also require the reporting currency total to match the recorded USD value at the captured exchange rate. If an older snapshot lacks sufficient precision, refresh to collect a new pair of observations.

For units common to both observations, the calculation applies the price move at the opening FX rate and translates the closing mark at the new rate. Removed units use their opening value and added units use their closing value. Cash changes include the translation of cash balances into the reporting currency. Only the position exchange-rate effect appears in the exchange-rate column.

Expand **Value change by account** to see two components within cash when both snapshots disclose the same reporting currencies. The FX effect translates the opening amounts at closing rates and subtracts their opening value in that currency. The balance component converts the change in each reported amount at closing rates. The two components explain the cash change and are already included in it. A broker may report consolidated cash in one currency. This calculation cannot identify conversions within that balance. Missing or ambiguous disclosures, legacy snapshots, excluded cash, or amounts that do not reconcile to recorded cash leave the breakdown unavailable (`accounts[].cash_effects` is null). Any remaining difference appears separately. A balance change can include deposits, withdrawals, transfers or splits. Inferring trades or investment returns requires additional evidence. Incomplete accounts, missing marks, stale exchange rates and incompatible observations prevent comparison. Older snapshots that lack cash inclusion metadata cannot support this calculation.

### Attribute investment results from a journal

Open **Paper trading → Personal strategies → Import file** to upload one complete CSV or Excel export. The server stores the upload and may request prices for its instruments. Remove account identifiers before uploading. Supply the cash balance before the first trade, the last covered market session, any opening positions and all external cash or share movements. Enter withdrawals and outgoing shares as negative numbers. Use canonical share codes for transfers, and specify a board lot for each Hong Kong security. The import does not start tracking or send orders.

Enter one signed net cash movement per session in the journal currency.
For example, pass `--flows '{"2025-11-03":"250.00","2025-11-14":"-50.25"}'`
to record a deposit and a later withdrawal. Use the same object for
`flows` in the API or Agent tool. Use YYYY-MM-DD dates and amounts exact
to the cent. Combine movements on the same date before submitting.
Withdrawals apply at the open. Cash from a sale or dividend later in
the session cannot fund them. If the opening balance is insufficient,
check the effective booking date and previous closing cash before retrying.

For a generic CSV, use a single fee total or itemized columns. For example, the following excerpt records a purchase with two fee components and a subsequent dividend.

```csv
datetime,symbol,side,qty,price,amount,commission,platform fee
2025-11-03T10:00:00,AAPL.US,buy,10,50,500,1,2
2025-11-14T09:00:00,AAPL.US,dividend,0,0,7,0,0
```

Use `fee` or `fees` instead of the last two columns if your export already has a total. Enter explicit zeros for fee-free rows. Dividends require the cash credit before any fees recorded separately. A net amount with separate fees is ambiguous. For a previously imported file with omitted fees, select the original source, choose the correction option and reimport the complete export. The previous version remains available. To append new sessions, choose the extension option and include the entire original history unchanged.

#### Settle foreign amounts inside one journal

Each journal still uses one listing market and one cash ledger (USD for US,
CNY for mainland China, HKD for HKD counters). Use the ledger currency for
opening cash, cost basis, deposits and withdrawals. Supply the actual rate
applied by the broker on **each row** with foreign amounts. For example,
this US journal pays a USD 1 fee on the buy, then receives USD 10 gross.

```csv
datetime,symbol,side,qty,price,amount,commission,platform fee,price_currency,commission_currency,dividend_currency,fx_EUR,fx_HKD
2025-11-03,AAPL.US,buy,10,40,,4,0.50,EUR,HKD,,1.25,0.125
2025-11-14,AAPL.US,dividend,0,0,8,0,0,,,EUR,1.25,
```

The price is EUR 40 × 1.25 = USD 50 per share. Commission is HKD 4 × 0.125
= USD 0.50, plus the USD 0.50 platform fee. Dividend cash is EUR 8 × 1.25.
Use a positive decimal rate in ledger units per one unit of the named
currency. Each row supports one rate per foreign currency. Do not use this
format when a single row needs multiple rates for the same currency.

- Use `currency` for a row default. Override it with `price_currency`,
  `fee_currency` or `dividend_currency`. A component such as
  `commission_currency` or `platform_fee_currency` overrides `fee_currency`.
  Plain amounts default to the ledger currency. Prefer explicit ISO codes.
- Buys and sells use quantity times unit price. The `amount` field supplies
  dividend cash. Each fee component is converted before totaling.
- Missing rates and conflicting inline labels stop the import. The row
  number includes the header. Use the correction option to replace earlier
  versions that were imported without checking currency labels.
- The private version retains the applied rates and source amounts.
  Portfolio attribution checks the converted amounts again. The
  `converted_records` counts cover the selected period. One row can
  contribute to several currencies. Original records stay private.

This supports converted amounts in a single cash ledger. Independent
cash balances held in several currencies need separate ledgers. The
optional reporting translation below is a separate calculation.

The CLI equivalent is `vibe-trading paper import --journal-path uploads/activity.csv --cash 100000 --through 2025-12-31` using an allowed file path. The upload service returns a generated file handle. Use that handle in `journal_path` with `action="import"`, `cash` and `through` for the authenticated `POST /api/personal-strategies` or the Agent's `paper_trade` tool.

For an accepted version, choose **Backtest the latest holdout** to replay the frozen rule with simulated cash, then compare nearby holding periods. **Review** instead compares historical windows with matched inventory and flows. Neither starts forward tracking. The backtest is available through `vibe-trading paper backtest --source-id SOURCE --version VERSION --robustness`, or `action="backtest"` with the same identifiers and `robustness=true` via the personal strategies API or `paper_trade`.

Review calculates returns separately for the imported account and the simulation. If capital falls to zero, each affected column shows dates, time-weighted return and maximum drawdown by funded period. A new deposit starts a new period. The full-window return for that column is then null. Missing evidence or an unconfirmed simulated valuation still prevents comparison.

Open **Full report** or find the run in **Reports**. Choose **Link to project** to file it under a project or idea. For programmatic links, send the backtest result’s `run_id` and `report_sha256` together in the `runs` array of `POST /api/projects/links` with the destination `id`. The import’s own run ID identifies executable code only. The report includes the version, configuration, simulated equity, fills, skipped orders, corporate actions and validation results. The configuration can reveal starting capital and symbols. The original journal stays in the personal store. Earlier runs without cards need a fresh backtest.

In **Trades**, filter the simulated fills by symbol or side. The fee total
covers every matching fill, including those beyond the first page.
**Download filtered CSV** follows your sort order. **Download Trades CSV**
keeps every fill in ledger order, including those beyond the 500-row
preview. Both include session dates, prices, quantities and fees. These rows
come from the simulation’s `fills.jsonl`. The report does not import the
private account’s trade history.

The personal strategy dashboard uses the verified card for overall return
and drawdown. It plots net asset value in the market currency and fees
for the last 60 simulated fills. Individual fills carry no realized P&L.

When a personal backtest is published, opened or linked, the application
checks the seven core files, the configuration digest and the agreement
between the run card and the validation report. It matches the run ID,
market and dates to the directory, securities and trading calendar.
It recomputes return and drawdown from daily equity and starting cash,
checks trade count, fees and gross turnover against simulated fills,
and checks each skipped order against its budget and minimum purchase.

New reports include adjusted benchmark opens and closes in
`artifacts/equity.csv`. Quarterly results use the first session's open for
the initial benchmark value and the previous quarter's closing price for
each subsequent quarter. Portfolio returns start from the initial cash and
then the preceding quarter's closing equity.

For each nearby holding period tested, `artifacts/hold-N/` retains a
configuration and four ledger files. The comparison must use the same
benchmark prices, corporate actions and configuration apart from the
holding period. Its performance is checked against its own ledger.
Older three-column equity files still support portfolio return checks,
but lack the prices and comparison ledgers needed to independently verify
quarterly benchmark returns and holding-period variants. A conflicting
personal report returns HTTP 409 on detail, code and preview requests.
Restore the original files or rerun the backtest. Code-only imports can
still be inspected before a backtest exists.

These checks establish internal consistency. They do not replay market
data or prove the authenticity of an account statement. Keep the original
`report_sha256` to detect replacement of an entire internally consistent
report.

From the project’s report row choose **Paper trading**. Preview the symbols and execution assumptions, enter a label and simulated cash, then choose **Create account**. This form starts at the next eligible session and defaults to manual settlement. The new account starts without positions. Link it to the same project to see confirmed closes by strategy version. Historical validation sessions do not count as forward observations. For a strategy account, a closing balance dated ahead of the settlement clock is invalid. Portfolio withholds that valuation and risk breakdown. Paper stops reporting returns across the gap and Shadow comparisons end at the last verified close. The clock check uses the exchange’s actual closing time, including early closes. When you replace or detach a strategy, Paper and Portfolio retain missing closes from its verified attachment period. A missing close still interrupts the account return. Later manual trades do not need a strategy isolation stamp.

When you select a run without supplying a digest, Paper checks the files
listed in the current run card, including the equity curve if listed.
A missing or changed artifact blocks preview and binding. Legacy runs
without a manifest cannot establish the identity of historical outputs.
An automatic check also cannot detect a complete replacement of the card
and all its files before you select the run.

When switching strategies, Paper checks the proposed replacement before
settling the current account. If the strategy or report changes during
settlement, completed settlements remain on the original binding. Review
the new report before trying the switch again. An existing account can
continue settling from its frozen strategy independently of the source files.

Paper checks the most recent attachment or detachment event before
settling a strategy account. If a later detachment contradicts the active
account, or the stored run reference differs from its attachment, Paper
stops before simulating new orders. Project reviews mark the Paper link
unavailable and retain the original note. The backtest and experiment
remain independently checkable. Restore a consistent ledger from a trusted
backup before retrying. Older attachments without either report or run
reference fingerprints keep their existing version checks.

Open a simulation from Portfolio to inspect that account in Paper trading. If the linked account is hidden, turn on **Show hidden**. The page keeps the requested account selected when it becomes visible and never substitutes a different balance. Hover over a curve point to see its date, amount and currency. When the latest valuation is unavailable, the chart caption identifies the last confirmed value within the displayed history. The current net asset value remains blank.

Use `vibe-trading paper history ACCOUNT_ID --offset 0 --limit 100` or `GET /api/paper-accounts/{id}/history` for earlier closes. Pages run from newest to oldest. A pending valuation or an applied transfer awaiting its first close occupies one date, even if an older balance exists for that date. For an active strategy, the exchange calendar also preserves elapsed sessions with no valuation or missing isolation metadata. A session that has yet to close creates no gap just because the strategy prepared its next decision. A pending or invalid row carries a `gap` and null balances. Exclude hindsight rows and never calculate a return across a gap. After settlement, refresh from offset zero because the dates may have changed.

The Agent and MCP tool `paper_account(action="history", account_id=...)` normally returns a list. For an oversized page, read the complete entries in `rows` and pass `next_offset` as the next request’s `offset`. If a single close cannot fit, use the CLI.

For a pinned handoff, supply both `strategy_ref=RUN_ID` and `report_sha256=DIGEST` to `paper_trade` or `POST /api/paper-accounts` for `create` or `attach`. For example, use `vibe-trading paper create --label Trial --cash 100000 --base-currency USD --strategy-ref RUN_ID --report-sha256 DIGEST --manual`. Preview with `GET /api/paper-strategy?run_id=RUN_ID&report_sha256=DIGEST`. Restore the original report and strategy files if verification fails. A new backtest has a different ID and needs its own link.

Open **Portfolio → Journal attribution** and select a personal strategy import. The same panel in **Paper trading → Personal strategy** follows the selected version. It works even if the strategy failed its historical evaluation. The journal is a separate source of evidence. Selecting a broker snapshot does not bind it to a journal. Each report covers a single market and currency.

```bash
vibe-trading portfolio attribution --version <journal-version> --start 2025-12-01 --end 2025-12-31
```

Use the version from the personal strategy list. The optional endpoints must be recorded trading dates. The authenticated `GET /api/portfolio/attribution` accepts the same `version`, `start` and `end`. The agent can call `paper_account(action="strategies")` and then `portfolio_summary(journal_version=...)`. Agent output includes up to 20 instruments per page by absolute contribution and the count remaining. Full daily points and instrument rows remain available in the API and CLI.

Each journal must cover its own closing cash balance before currency conversion or aggregation. A zero balance is valid. If you see `unreconciled_cash`, check the opening balance, transfers, trade amounts and fees on the reported date. Cash must match the recorded decimal amount even below one cent. Gains on holdings and cash in another account cannot cover a shortfall.

The daily reconciliation checks the opening inventory and every earlier session leading to a selected period. Only the chosen sessions contribute to period results. The calculation starts with the preceding close or the supplied opening cash. With initial holdings the first close establishes a starting mark, so the first session is excluded. The price component equals the change in marked position value plus sales proceeds less purchases and signed security transfers. Splits change units. Dividends and fees use recorded amounts. The time-weighted curve links daily changes after adding opening cash flows and security transfers to the previous value. A zero-capital gap leaves the linked return unavailable. Before calculating a period, the report checks every holding against the close saved with that journal version and each security transfer against the preceding close. Missing price history or a mismatch in marks, cash, quantity, transfers or net assets stops the calculation. Reimport the original journal with its full price history to recover. Results reflect the supplied export and its stored prices. They cannot establish that every broker activity was included.

### Reading returns after a full withdrawal or loss

Portfolio reconciles stored values to the cent, then computes the capital
for each return from the cash ledger and quantities at their saved closing
prices. It carries decimal amounts through transfers and currency conversion
before display rounding. This keeps a complete withdrawal at zero even when
the saved total contains a floating-point rounding difference. A genuine
positive balance below one cent still counts as invested capital.

If the preceding balance plus transfers and the closing balance both
equal zero, the journal marks that session as unfunded. The net investment
P/L still covers the whole interval. Time-weighted return and maximum
drawdown appear separately for each continuous funded period, with a new
starting point and peak after each gap. A measured zero return on invested
capital remains a valid observation.

A dividend can arrive after a full withdrawal. When there are no trades
or closing positions and the credited dividends less fees explain the
entire closing balance, the journal counts the income in net P/L. The
session has no opening capital, so its return is unavailable. The next
session starts from the credited cash. For example, a HKD 10 dividend
with HKD 2 in fees leaves HKD 8. At USD 0.125 per HKD at the previous
close and USD 0.10 at this close, the report shows USD 1.25 in dividends,
USD 0.25 in fees and a USD 0.20 FX loss. The USD 0.80 balance is income
after fees and FX. It adds no deposit. Negative opening capital and
unexplained balances still stop the calculation. A buy or sell on a day
with zero opening capital after transfers also stops attribution, even
when the trades cancel out. Each account must pass this check before
aggregation, including sessions before the selected start or anchor.
For a journal with initial holdings, the first close establishes their
value and the check starts on the following session.

If positive opening capital falls to zero at the close, that funded period
ends with a 100% loss. A new deposit on the very next session starts a
separate return and drawdown period. In this case `zero_capital_sessions`
can be zero because both days started with capital. The combined period
still reports total investment P/L, while its overall return and drawdown
are unavailable.

This applies to native, translated and combined journals. A withdrawal in
one account does not interrupt the combined return while other capital
remains invested. Equal and opposite same-day transfers in the same
currency cancel at the combined level. Transfers on different dates or in
different currencies remain recorded at their respective amounts and rates.

For interrupted periods the API and CLI include `zero_capital_sessions`
and `return_periods`. Each row contains inclusive dates, session count and
`funded`. Only funded rows have `twr` and `max_drawdown`. The Agent shows
up to ten of the latest periods and reports any `omitted_earlier_periods`.
Prepend the periods from each subsequent page to restore chronological order.

### Translate a journal into another reporting currency

In **Journal attribution → Translate returns**, complete the two-column
template for the selected period. Put the journal currency first and a
different Portfolio display currency second. Use one unit of the journal
currency as the base. For example, this synthetic series expresses EUR per
USD for a two-session period starting on December 8.

```csv
USD,EUR
2026-12-07,0.90
2026-12-08,0.92
2026-12-09,0.91
```

Use the preceding close on the first rate row. When the period starts
with opening cash and no preceding close, use the literal key `opening`.
Enter one positive rate per session in order, with up to 12 decimal places.
A missing rate stops the conversion. The app cannot verify the rates
against an external source. Keep the original file for reproducibility.

For each session, the previous rate converts cash flows, securities
transfers, price gains, dividends and fees. The closing balance times
the change in rate gives the FX effect, including translation of that
day's gain. Net investment P/L includes this effect and excludes transfers.
Daily returns use the converted opening capital after transfers. The
statement comparison and the original instrument table stay in the
journal currency.

The table inside **Translate returns** shows each instrument in the
reporting currency, including positions sold during the selected period.
For each day, multiply each closing position value by the change in the
exchange rate. Add that FX effect to the instrument’s translated price
gain and dividends and subtract its translated fees. The same rate change
applies to closing cash, including proceeds from sales and dividend credits.
Add the instrument results and the cash FX row to reproduce net investment
P/L before rounding. The total FX effect already includes the cash row.

The response includes these rows in `positions`, ordered by absolute
`net`, with `fx_effect` per instrument. The separate `cash_fx` is available
for the whole period and for each day. These contributions use one journal balance after any transaction-level
conversions. Closing FX rates cannot replace execution-time rates.

```bash
vibe-trading portfolio attribution --version VERSION --start 2026-12-08 --end 2026-12-09 --fx-csv rates.csv
```

The CLI adds `translation` and can also compare a native statement with
`--statement`. Authenticated `POST /api/portfolio/attribution/fx` takes
`version`, `start`, `end` and `fx_csv` and returns the translation with its
daily curve. The Agent accepts the same CSV in
`portfolio_summary(journal_version=..., start=..., end=..., fx_csv=...)`
and omits daily rows by default. Set `include_curve=true` to page through
the native and translated observations together. On the Web, expand **Explain
this day** under the journal or its translation. Move the slider to inspect
the previous valuation, cash and securities transfers, price P/L, dividends,
fees and any exchange-rate effect. Opening value plus both transfers and net
investment P/L equals the closing balance before display rounding. Fees are
positive expenses in JSON and shown as deductions on screen.

Each currency ranks its own contributions, up to 20 per page, and
reports any remaining count in `omitted_positions`. The calculation does not store the CSV, contact
a broker or move funds.

### Combine independent journals

Open **Portfolio → Journal attribution → Combine journals**. Select 2–20
independent accounts, one version each. The calculation rejects repeated
sources and linked corrections. Check that separate imports do not cover
the same assets. The app cannot identify an account from unrelated exports.

The opening and ending dates must be closes in every selected journal.
Leave them blank for the widest shared interval. The opening balance already
includes that day's activity. From the next session onward, the curve includes
every date on which at least one market traded. The slider identifies closed
markets whose previous local balance was revalued at the new exchange rate.
Both single and combined reports check each journal against the exchange
calendar from its first recorded close through the requested end. This
includes the history used to establish the opening balance. A missing open
session or a holiday balance stops attribution even if the benchmark has
the same gap or extra date. Check the indicated market and local date
against the statement and benchmark, then import a corrected version.
Calendar dates outside published coverage use the Paper calendar's estimates.

When accounts use the same listing on the same date, the frozen closing
prices used for holdings and transfers must agree across journals. A mismatch
can turn an internal transfer into an apparent cash flow. Check the market,
symbol and date shown in the error, reconcile the original closing prices
and select corrected versions. For shares held overnight or transferred
in kind, split ratios must also agree. An omitted split counts as 1:1.
Purchases made after a split do not need a retroactive adjustment.
Execution prices and actual dividend credits can differ by account.

Choose a reporting currency and submit. When conversion is necessary, fill
the returned template with units of the first currency per unit of each
column currency. For instance, the following **illustrative** USD report
uses HKD balances during a US holiday.

```csv
USD,HKD
2025-07-03,0.125
2025-07-04,0.120
2025-07-07,0.125
```

Use the previous rate for net transfers, price changes, dividends and fees.
Each closing balance times the rate change explains the FX effect. Combined
time-weighted return uses each account’s previous balance plus its opening
transfers in native currency. Each amount is then converted at the previous
rate and added to the day’s starting capital. This keeps a large withdrawal
from distorting the return on a smaller remaining balance. The table shows
fees as deductions.

Portfolio and Shadow check transferred quantities, prior closing prices,
cash and the stored transfer total. If a check fails, compare the dated cash
and securities entries with the original statement and reimport the corrected
journal. Shadow checks each new journal version before queuing transfers.
At settlement it compares pending cash and securities with the saved version.
On a retry it also checks the original posting receipts to prevent duplicate
transfers.
No account is funded, converted or traded.

```sh
vibe-trading paper strategies
vibe-trading portfolio combine --versions VERSION_A VERSION_B --currency USD --anchor 2025-07-03 --through 2025-07-07
```

Append `--fx-csv rates.csv` after filling the template. Authenticated
`POST /api/portfolio/attribution/combine` takes `versions`, `currency` and
optional `anchor`, `through`, `fx_csv`. It returns `rates_required` with a
template or `ok` with account contributions, applied rates and the full curve.
For the Agent use `portfolio_summary(journal_versions=[...], reporting_currency="USD", anchor=..., end=..., fx_csv=...)`.
Set `include_curve=true` to receive the anchor and each following close with
the rates used for that date. The anchor has no session result. Later rows
include the same daily contributions as the combined chart. For a long `rates_required` template, append the dated rows in page order,
keeping the CSV header once. Start a fresh request without a cursor when
supplying the completed `fx_csv`. Use only supplied rates. Repeat unchanged arguments with `page_cursor`
until no `next_page_cursor` remains. Append curve pages in delivery order.
Full-period totals repeat on every page.
To reconcile one session, move the combined chart slider and choose **Explain this day**.
Use `--detail-date 2025-07-04` on the CLI or `detail_date` on the API or Agent.
The opening close and days when all markets were closed cannot be selected.
The **Contribution by instrument** table groups the same symbol within
the same market across accounts. The full report and `daily_detail` each
include `positions` and `cash_fx`. Add the instrument net amounts across all
pages, then add cash FX once to reconcile the investment result. Fees are
positive expenses in JSON. Transfers are excluded from price gains. If one
market is closed, its most recent holdings and cash still receive the
exchange-rate change. After a sale, the proceeds receive cash FX and the
instrument retains the trading gain or loss.

The optional `daily_detail` includes account contributions and totals. Check each
account’s native opening and closing balances against its source dates. On a holiday
these dates can coincide even though the reporting rates changed between
`previous_date` and `date`. A closed account then contributes only the FX effect.
Hover over a native amount to inspect its unrounded value. The reconciliation uses
unrounded values, so separately displayed amounts can differ by a cent.
Use the local CLI for data you do not want to share with a model.

### Check an independent statement

Open **Journal attribution → Compare statement** in Portfolio or Personal Strategy. Choose the journal version and period for the same account. Use the selected period's dates and currency only if they agree with the independent statement. Fill the blank rows from that statement, including explicit zeros. No broker connection is required. The comparison does not change the journal or save the submitted CSV. For sensitive data, use the local CLI and leave out names, account identifiers and order IDs.

You can also choose a normalized CSV file to preview in the browser. Choosing a file does not submit it. Review the contents, then select **Compare statement** to send the text to your configured API server. **Return to manual entry** restores the text you typed before opening the file. An empty, oversized or invalid UTF-8 file blocks submission until you replace it or return to manual entry.

Use a normalized UTF-8 CSV without a header. The required totals and quantities each take two columns. For example, this four-session statement ends with eight shares of AAPL.

```csv
start,2026-12-07
end,2026-12-10
currency,USD
opening,1000
cash_flow,100
asset_flow,50
dividends,12
fees,6
closing,1206
closing_cash,990
positions,1
qty.AAPL.US,8
```

Enter money to at most two decimal places without grouping separators. Use net deposits less withdrawals, net securities transfers at the prior close, gross dividend credits and positive fees. Count distinct closing symbols, combine lots and supply one positive whole quantity per symbol. For an empty portfolio use `positions,0` and omit quantity rows. The input limit is 131,072 characters. Repeated keys, missing totals, incompatible dates or currency, and incorrect position counts stop comparison.

```bash
vibe-trading portfolio attribution --version <journal-version> --start 2026-12-07 --end 2026-12-10 --statement statement.csv
```

To catch discrepancies that cancel out by period end, choose **Add blank rows** to append dates without copying journal amounts. Fill in closing value and closing cash in the statement currency on every trading day in the selected period. Use the same columns on all days. The short form is `daily,YYYY-MM-DD,closing,closing_cash`. The extended form adds net cash flows, net securities transfers, gross dividend credits and fees, in that order. For the example above, append these rows to check all six fields.

```csv
daily,2026-12-07,1019,499,0,0,0,1
daily,2026-12-08,1364,924,200,104,12,3
daily,2026-12-09,1260,990,-100,0,0,2
daily,2026-12-10,1206,990,0,-54,0,0
```

To check which securities you held even when daily balances agree, choose **Add holdings rows**. This inserts dates only. Enter the count of distinct symbols at each close, then one symbol and positive whole quantity per holding. Use post-split quantities. For the same example, append these rows.

```csv
holdings,2026-12-07,1,AAPL.US,10
holdings,2026-12-08,1,AAPL.US,8
holdings,2026-12-09,1,AAPL.US,10
holdings,2026-12-10,1,AAPL.US,8
```

For two holdings use a row such as `holdings,2026-12-07,2,AAPL.US,10,MSFT.US,3`. An empty account needs an explicit row such as `holdings,2026-12-07,0`. The holdings count may vary by day. Keep the separate period-end position count and quantities. You may supply daily balances, daily holdings or both. Each series you include must cover every session. A quantity difference is named like `daily.2026-12-09.qty.AAPL.US`. Each session contributes one count check plus one quantity check per distinct symbol on either side. Multiple discrepancies on the same date count as one differing session.

**Check individual market values.** Equal and opposite valuation errors can leave the total balance and quantities unchanged. Select **Add quantities and values** or replace every `holdings` row with a `valued` row. Enter the symbol, quantity and **total closing market value** for each holding in statement currency, rounded to cents. Use the independent statement, without copying values from the journal. The following rows illustrate a different account with two positions and then none.

```csv
valued,2026-12-07,2,AAPL.US,8,440.00,MSFT.US,2,100.00
valued,2026-12-08,0
```

Keep the period totals and final quantities. Daily balance rows remain optional. Use a single inventory format throughout the period. Missing, negative or more precise market values are rejected. A difference such as `daily.2026-12-07.market_value.AAPL.US` shows the journal value minus the statement value. A missing position on either side counts as zero for its quantity and value comparison. The CLI returns a nonzero exit code for any difference.

**Check purchases and sales independently.** Under **Compare statement**, choose
**Add trade rows** or include one `trades` row for every session. A round trip
can leave holdings and cash unchanged. Grouping buys separately from sells
lets you spot a missing round trip even when the closing totals agree.

```csv
trades,2026-12-07,2,AAPL.US,buy,4,108.00,1.00,AAPL.US,sell,4,110.00,1.00
trades,2026-12-08,0
```

After the date, enter the number of distinct symbol and side pairs. For each
pair, enter the symbol, `buy` or `sell`, positive whole units, positive gross
amount before fees, and nonnegative trading fees. Sum partial fills before
rounding the amounts to cents in the journal currency. Use the market session
date. Count each corrected fill once. Exclude transfers, splits, dividends
and dividend fees from these rows. Keep dividend fees in the overall fee totals.
Enter 0 groups only when you know no trades took place. A limited broker
history, including a recent IBKR session, cannot establish that an earlier
date had no trades.

The comparison checks the group count and all three figures for every pair
present on either side. For example, `daily.2026-12-07.sell.gross.AAPL.US`
compares the two gross sales amounts. This check does not import or modify
the personal strategy journal or connect to the broker.

**Check individual fills.** Use **Add fill rows** for a statement that lists
each execution separately. Keep the period totals and include one row per
session, even when the count is zero. You can also supply grouped `trades`
rows to reconcile both levels independently.

```csv
fills,2026-12-07,2,AAPL.US,buy,1,27.25,0.50,AAPL.US,buy,3,27.50,0.50
fills,2026-12-08,0
```

Each fill has a symbol, side, whole quantity, **unit price** and fee in
journal currency. Use up to eight decimal places for prices and fees.
The comparison checks how often each combination occurs on that date.
Changing the order of rows makes no difference. Two identical executions
count twice. A single averaged price can match the gross total and still
fail this check. Dividend rows are excluded. Execution IDs and intraday
times are outside this comparison. Use a complete independent statement
with actual fees. If the broker only supplies a day total or omits fees,
leave out this series instead of guessing the split or entering zero.

To check which security paid each dividend, add a `credits` row for every
session. After the date and payment count, repeat the symbol, gross
dividend amount and fee for each payment in journal currency. Use up to
eight decimal places. Keep identical payments and enter a count of zero
only when the statement confirms no payments. If only net amounts are
available, omit this optional series.

```csv
credits,2026-12-07,0
credits,2026-12-08,1,AAPL.US,12.00,1.00
```

The comparison counts matching entries regardless of order. Assigning
the same payment to a different symbol produces two differences even
when the total dividends and fees match. The `credit_count` field in
`statement.daily.fields` indicates that this check ran.

A missing, duplicate or extra session, inconsistent daily balance columns, negative dividends or negative fees stop the comparison. Split long statements into shorter periods with their own totals and ending positions if the input exceeds the size limit. With daily rows the `statement.daily` block includes the session count, checked fields, number of differing sessions and earliest difference. A field like `daily.2026-12-08.fees` identifies the date and amount type. Summary-only differences do not increase the count of differing sessions.

The CLI prints the attribution and a `statement` block. Differences are journal minus statement. The CLI exits unsuccessfully on differences or invalid input. A missing symbol on either side counts as zero units. Without daily rows the check covers period totals and end quantities only. A match by symbol and side cannot distinguish individual fills with identical aggregate quantities, amounts and fees or detect a different account with the same figures. Compare shorter periods to narrow down an unexplained difference.

Authenticated `POST /api/portfolio/attribution/statement` takes JSON with `version`, `start`, `end` and `statement_csv`, and returns the comparison alone. For data you choose to share with a model, `portfolio_summary` accepts `journal_version`, `start`, `end` and the same CSV text. It returns up to 20 differences per page and a count of those remaining.

### Check the local journal before comparing accounts

Personal strategy learning version 3 excludes sessions with neither cash
nor holdings after opening transfers from the training examples. A dividend
paid later that day can fund the next session. A purchase on the empty
account blocks publication even when a same-day sale cancels its effect on
cash, or when it occurs after the last completed evaluation quarter. The
import keeps the journal and reports `journal_nonpositive_capital` with
the first affected date. Check opening positions, cash and transfer dates,
then import a corrected version. Historical reviews of version 2 models
retain their original training sample rules.

Each new personal strategy import stores SHA-256 checksums for the journal
and compressed price history in the same database transaction. Shadow checks
the journal when it loads the real account. Portfolio attribution and strategy
replay check both parts. If you see `journal_evidence_unavailable`, keep the
existing database for diagnosis. Recover a known good backup or import the
original export into a separate clean workspace. Repeating an import with
the same version checks the existing journal and price data before publishing
the strategy. It leaves a missing or inconsistent history untouched.

The personal strategy list flags an unreadable version with
`error: journal_evidence_unavailable`. Other accounts keep their own balances.
An older version remains available for historical review, but cannot supply
a current opening balance when the latest version fails verification.
Use `vibe-trading paper strategies` to identify the affected version.

Shadow comparisons identify the strategy in `version` and the imported
account observations in `journal_version`. When tracking stops, combined
comparisons use the same frozen observations as the individual account.
When following corrections to detect duplicate sources, each intermediate
journal is checked against its available import checksum.

Older versions without checksums remain readable when their fields are
unambiguous. Repeated JSON fields, duplicate price columns, extra compressed
history and rows that disagree with their column count prevent replay.
Where the journal includes a holdings subtotal, attribution checks it against
the saved closing marks even before the selected period. A failed check
identifies the first conflicting session in the reconstructed ledger.

Checksums in the same local
database help detect accidental changes. They cannot authenticate a broker
export, detect removal of the checksums themselves, or replace an independent
statement comparison.

### Research a change in position quantity

In **Automation → Event rules**, select **Agent**, source `local` and
**Position quantity change**. Keep review mode to decide before the Agent
receives each observation. The CLI and `POST /api/inbox/rules` accept the same JSON.

```bash
vibe-trading inbox subscribe '{"symbol":"0700.HK","source":"local","topic":"portfolio_units","kind":"agent","objective":"Check public corporate actions and market context","threshold":1}'
```

On refresh, this rule compares signed units per account for one supported stock
or ETF. A position opening, closing or changing in any account can trigger it,
even with unchanged portfolio weight or offsetting moves elsewhere. A price
move alone cannot. The comparison requires comparable complete snapshots,
positive totals and a consistent asset type. The Agent receives the symbol,
date and a binary signal alongside your question. The signal reveals neither
the direction nor the number of units. A split can change units without a trade.
The rule is independent of weight and opposite-move subscriptions, with the same
budget, cooldown, pause and project filing controls. It starts no worker or broker
polling.

### Research opposite moves across accounts

In **Automation → Event rules**, select **Agent**, source `local` and **Opposite moves across accounts**. Choose a supported stock or ETF and enter a research question. Leave the mode on review to check each signal before sending it to the model.

```bash
vibe-trading inbox subscribe '{"symbol":"0700.HK","source":"local","topic":"portfolio_opposing","kind":"agent","objective":"Check public market context","threshold":1}'
```

The same JSON works at `POST /api/inbox/rules`. The rule checks the next refresh against the preceding comparable snapshot. It fires when signed units increase in one account and decrease in another for the same listing, even if net weight stays flat. The signal is binary (`abs_gte`, threshold 1). It has no percentage or account count. The worker receives the symbol, date and flag alongside your question. Avoid putting private details in the question. Two snapshots cannot establish a transfer or trade, or reveal activity that reversed between observations.

This subscription is independent of weight rules. It uses the same supported markets, source checks, cooldown, daily budget and pause controls described below. It never includes the weight breakdown. You can file the completed investigation in a project and verify both source snapshots. Subscribing does not start a worker or poll a broker.

### Research a change in portfolio weight

In the research inbox create a rule with source `local`, topic `portfolio_weight_pp`, a US equity symbol such as `AAPL.US`, and a threshold in percentage points. A weight moving from 10% to 13% changes by 3 points. For example, the following rule requests review before research starts.

```bash
vibe-trading inbox subscribe '{"source":"local","symbol":"AAPL.US","topic":"portfolio_weight_pp","threshold":3,"kind":"agent","objective":"Check recent filings and price moves. Explain uncertainty.","mode":"review"}'
```

For local Agent rules you can also use HKD counters such as `0700.HK` or mainland equities such as `600000.SH` and `000001.SZ`. Hong Kong codes with leading zeros are normalized. If a position changes to an unknown or non-equity category under the same ticker in that account, the Agent suppresses the possible exit. A similarly named fund in a different account does not suppress the stock alert. The worker selects the data source by market and uses the engine’s local currency. An unsupported counter, a mismatched quote currency or an unrecognized listing cannot generate an actionable weight change. Manual tasks and other event types still require US symbols.

The same rule can be submitted to `POST /api/inbox/rules`. A portfolio refresh evaluates active subscriptions using two comparable complete snapshots. Only changed weights produce observations. The research inbox applies its usual review mode, cooldown and daily budget. No broker polling is enabled by subscribing. By default the observation gives the Agent a symbol, a date and the weight change. It omits account labels, balances and share counts.

Each JSON field must appear only once. The inbox API rejects repeated fields
with HTTP 422 and the CLI exits with code 2 before saving the rule.

**If a rule cannot be verified**, the inbox shows its ID and hides its settings.
It skips the rule when evaluating signals. Other valid rules for the same
symbol continue independently. Pause the affected rule and create a new one
with the intended approval mode, budget and sharing settings. A damaged rule
cannot be resumed. Repeated fields in a saved signal also block approval.
You can still read an older conclusion in your own inbox if the original
signal has disappeared and the saved result passes its integrity checks.

Approving, retrying or steering a portfolio investigation rechecks the selected accounts and both observations locally. This includes follow-ups to completed research. If the evidence is unavailable, the API returns HTTP 409 with `weight_revoked` and the CLI exits with code 2. The inbox keeps the original ticket and discards the new instruction. You can still cancel pending work. Check the subscription and refresh the current accounts before starting a new investigation.

The weight denominator is the total for the selected sources. It can combine accounts and exclude cash. A weight change alone cannot establish a change in the owner's total wealth. An extraETF export can affect the denominator even when the watched stock is held at a broker. The worker checks that each import is still within your chosen age limit and its recorded metadata matches both snapshots. Expiry or a changed file digest cancels queued research. If detected at the final check, the worker discards the result and any pending follow-up. The historical snapshots remain available for review under the original account selection. Replace expired imports and refresh twice with the same selection to establish a new comparison.

To share the breakdown, select the checkbox under the research question or add `"include_weight_effects":true` to the local Agent rule. If replacing a rule, pause the original to avoid two tasks. Only the opted-in task and its follow-ups receive the four signed contributions. The shared event stays unchanged. The cross-session Agent inbox shows only status information for portfolio weight tasks. It omits the symbol, rule inputs, event, run reference and model narrative, which can repeat private amounts. Use the owner inbox to inspect the result. [Filing the breakdown in a project](research.md#research-projects) requires a separate choice by the owner. A completed report may include figures cited by the Agent. Review mode lets you inspect the figures before the worker sends them to the configured model.

If a stored portfolio signal has a missing value, malformed JSON or a number replaced with text or a boolean, the worker cancels the investigation before sending a model request. The inbox omits the invalid observation and its breakdown. Other chats receive only task status when a linked signal is missing. Check the original subscription and refresh the portfolio to capture a new change.

If a saved task no longer matches its original subscription or the stored breakdown is malformed, the owner inbox marks the item `evidence_unavailable`. The item retains its status and can still be cancelled when pending. Its figures and findings are withheld from display and filing. Other tasks remain readable. Check the subscription and start a new investigation from a fresh observation.

The inbox ranks the four contributions by absolute size and highlights the largest, including ties. Use the event value for the total change in percentage points. A negative contribution from the change in total portfolio value does not by itself mean the account lost money.

If only the net change is shared, a successful financial calculator response includes the signed change in percentage points and its equivalent in basis points. One percentage point equals 100 basis points. Neither figure identifies a transaction. A project note can check the two source snapshots even if you file only the total.

When a rule shares the breakdown and policy allows `financial_rigor`, the first model request offers the decimal calculator to reconcile the four contributions. Subsequent requests have the usual research tools allowed by policy. Check the Agent’s narrative against the measured values before filing. The worker rejects empty findings and recognized tool requests returned as prose. A completed investigation still needs review, particularly for explanations of trades or transfers that the two snapshots cannot establish.

Each local weight signal carries a fingerprint of both saved snapshots. A different opening observation, even with the same percentage-point change, invalidates the signal. The fingerprint stays out of the model prompt and project notes. Older signals without a matching fingerprint cannot launch new work or attach a breakdown. Refresh the selected accounts to generate a new observation when weights change.

When saving a result, the worker compares the signal in the queue with the
exact observation it just checked. A changed or missing signal cancels the
result and any late follow-up. For a filed investigation, Projects replays
the trigger from both archived snapshots, including the observation time,
date and any breakdown shared with the note. This check uses local history
without contacting the broker. A receipt can match its saved text while
the trigger disagrees with the snapshots. In that case the note remains
available and the next review cannot use it as a verified baseline.

Pausing a local portfolio weight rule cancels queued Agent investigations, follow-ups, data studies and backtests. Running investigations receive a stop request. The inbox immediately clears partial results. If the worker exits before acknowledging cancellation, the task appears as cancelled in history while the worker is offline. The next worker records the cancellation without running the task again. Pending reviews remain visible and require an active subscription before approval. Resuming does not restart cancelled work. Completed research stays in local history. A request already sent to the model cannot be recalled. A running data study or backtest may finish its current tool call. The inbox discards the result if the rule or scope is revoked. After the last model or tool call, the worker rechecks the saved account selection, both snapshots and the subscription before committing the result and any follow-up. A change that takes effect before that final check cancels the task. No follow-up is queued. This does not erase earlier local run files.

New completed investigations retain the full redacted answer. Project filing checks the saved answer against its receipt. A follow-up shares up to 3,000 characters of the previous answer with the model. Longer answers include the beginning and end with an omission marker so closing caveats remain visible. Earlier saved answers may have been cut at 6,000 characters. Their original receipts are unchanged.

If the inbox shows `tool_call_as_text`, the model wrote a tool request in its answer. The worker does not execute that text or file it as a finding. Check native tool calling in the model and chat template before retrying.

If the inbox shows `model_truncated`, the model stopped before completing its answer. The partial answer cannot be filed as a project note. Check the model server’s output limit before choosing **Retry** or running `vibe-trading inbox retry <ticket-id>`. Retry keeps the same question and starts a new attempt in a separate run directory. Earlier files stay intact even if the worker retries within the same second. A project note checks the market files from the successful attempt. For a narrower question, create a separate investigation. A retry waits in the queue until a worker is available.

The worker checks the rule, enabled accounts, cash settings, connection bindings and saved observations before dispatch, before each Agent model request and again before each tool call. If access changes while the model is responding, the worker discards the requested calls. It cannot recall requests already in flight. If it cannot reproduce the change and any shared breakdown, it cancels the investigation. This check uses local snapshots and never contacts a broker. For a follow-up, the worker also checks that every earlier answer belongs to the same subscription and observation. It verifies the saved digest of each earlier task and the exact excerpt passed to its successor. For daily market data and technical indicators it also checks the saved JSON and CSV files against their original digests. For backtests it verifies each parameter variant against the original report, including the saved performance metrics and every file listed in the report. This applies before accepting a follow-up and again before running it. A missing or changed record cancels the follow-up with `weight_revoked`. If the files are missing or changed when the worker saves a new portfolio finding, it discards the finding and any pending follow-up. Older findings without file digests remain available for inspection. Older follow-ups without a digest or rule link cannot run. Start a new investigation from a fresh observation instead.

Each new portfolio investigation and follow-up records a local checksum of the ticket, subscription settings, event key and task contents. A different rule for the same symbol cannot take over the task. The checksum detects inconsistent local records. It does not authenticate a database against someone who can rewrite it.

Earlier portfolio tickets without this checksum remain in history. They cannot be approved, retried, continued, sent as notifications or used to attach a new weight breakdown. Queued tasks without matching consent are cancelled when claimed. Cancel outdated pending reviews and refresh the portfolio for a new qualifying change. Existing notes and saved conclusions remain available.

The inbox checks the same chain before accepting new instructions, retrying work or preparing a notification. A completed answer stays in local history. These checks cannot withdraw an excerpt already sent to a model.

Price and currency effects use the quantity held at both dates. The position size effect includes transfers. Divide each dollar contribution by closing portfolio value and multiply by 100. The fourth effect is opening weight in percentage points multiplied by (opening portfolio value / closing portfolio value − 1). The breakdown is omitted if the sum differs from the observed change by more than 0.000001 percentage points. None of these figures proves a trade occurred.

### Portfolio connector compatibility

| Badge | Meaning |
|-------|---------|
| **Native adapter** | Dedicated portfolio normalization and valuation behavior exists for the connector. |
| **Contract-tested** | Recorded connector-shaped fixtures pass the common account/position contract, but this is not a promise that every broker account variant has been live-tested. |
| **Experimental** | The profile is structurally read-only and can be selected, but its currencies, account totals, or instrument semantics still need broker-specific verification. |

Every position row must provide a symbol and quantity. The settings API lists the display currencies under `display_currencies`. Portfolio history provides `converted_totals` for available non-USD, non-CNY rates alongside the original USD and CNY values. The Agent summary includes the display currency and dated FX observation. Convert pence (GBp) to pounds before importing GBP amounts. Reimport older GBP files because their original currency capitalization was lost. An unsupported position currency fails the source. IBKR TWS, Longbridge and Binance have native adapters. The separate IBKR official MCP mapping is experimental. Alpaca and OKX have common-contract coverage. OKX Portfolio requires a reconciled spot wallet without open margin or derivative positions.

**KIS domestic equities (experimental)**. Select `kis-live-sdk-readonly` for the domestic live account or `kis-paper-sdk` for the demo account. Compare the KRW figure with net assets on the domestic statement. Portfolio uses [KIS balance fields](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/inquire_balance/chk_inquire_balance.py) `nass_amt` for signed net assets, `dnca_tot_amt` for cash and `tot_evlu_amt` for gross valuation. Cash and positions are already reflected in net assets. Overseas accounts are outside this view. A KRX code alone cannot select the historical series for KOSPI or KOSDAQ.

The two reads must match the selected environment and use the same configured account and product. This checks local configuration consistency. Independent account confirmation and authenticated KIS responses remain unverified. Missing continuation data, a repeated cursor, missing net assets or an unavailable KRW rate exclude the source. After a failure, check the connection and rate availability, then refresh.

**Toss holdings (experimental)**. Select `toss-live-sdk-readonly` with cash excluded. If an existing source includes cash, turn that option off and refresh. The adapter uses the official OAuth endpoint and refuses redirects. Two reads must agree on the configured account and holdings. Quantity times last price must reconcile to the reported holdings total separately for KRW and USD. If a check fails, confirm the account selection and retry with current prices and FX rates.

The portfolio sum includes priced securities only for this source. Account history reports `invested` with `valuation_basis=holdings_only` on the account. Cash, buying power, NAV and ratios requiring NAV remain unavailable. A changed account starts a separate history. The configuration check cannot independently confirm account ownership.

When requesting order history, `closed_orders` includes orders without fills. With `execution_scope=toss_order_totals`, each execution row represents a positive cumulative filled quantity for one order, including open partial fills. Never add repeated observations of the same order as separate trades. A repeated cursor or duplicate order invalidates the read. Validation used [Toss OpenAPI examples](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json). Authenticated reads remain unverified. This adapter offers no Paper or live order submission.

**Upbit spot (experimental)**. Use `upbit-live-sdk-readonly` with asset read permission for one [Upbit pocket](https://docs.upbit.com/kr/reference/get-balance). Select the same pocket only once. Two keys for one pocket cannot be distinguished from two separate pockets by these reads. A key change starts a separate history. Upbit Paper profiles stay excluded from Portfolio.

The account and position reads must agree on the access key and all [available and locked balances](https://docs.upbit.com/kr/reference/available-withdrawal-information). With cash included, the estimate adds available and locked KRW to the value of all available and locked coins at direct KRW ticker prices. Locked assets contribute to value and may be unavailable to trade. This estimate requires an explicit KRW row, KRW cost units and a matching direct ticker for every nonzero coin. A missing quote, duplicate currency, unsupported precision or changing balance excludes the pocket. Check the pocket and retry once the balances settle. The estimate has yet to be checked against an authenticated account.

Upbit quotes, Portfolio valuations and local simulated fills require the
last trade time in milliseconds, no later than the local clock and less
than 24 hours old. This is the same outer limit used in the public check.
A last trade can still be hours old. Check its timestamp before interpreting
the price. Refresh older Upbit snapshots to use the updated valuation rules.

**Test data** in account comparison identifies an injected account, positions, quote or FX reader for a broker connection. These snapshots can be inspected locally and cannot trigger weight research. CLI and API account rows expose `read_origin` separately from the configured environment. Injected reads never establish private broker access.

KIS [daily orders](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/inquire_daily_ccld/chk_inquire_daily_ccld.py) can appear in both open orders and executions when a partial fill has shares outstanding. Execution quantity is cumulative per order. A cancellation without a fill contributes no execution. Live KIS remains read-only.

With `trading_orders(include_executions=True)` or `connector orders --include-executions`, `kis_order_totals` covers the current Korean calendar day across KRX, SOR and NXT. Count `filled_quantity` once per order. Use `avg_fill_price` when reported. The order price and the order timestamp (`order_date` in YYYYMMDD and `ordered_at` in Korean time) do not establish an execution price or time. If a venue fails, a page repeats an order within a venue, dates differ or the share counts conflict, check the broker statement and refresh. Public probes do not verify private order reads.

Trading 212 Practice and Live are read-only. The connector pins the corresponding demo or live HTTPS host and rejects redirects. Portfolio reads the [account summary](https://docs.trading212.com/api/accounts/getaccountsummary) once and checks the three cash components plus investments against the total to within 0.01 account currency units. If this fails, compare the summary in the broker app and refresh. An account change starts a separate series. Refresh after upgrading because snapshots from the legacy endpoints cannot establish account identity.

Portfolio adds up the [open positions](https://docs.trading212.com/api/positions/getpositions) using each position’s `walletImpact.currentValue` in the account currency. It checks the sum against `investments.currentValue` before converting currencies, even when cash is excluded. A difference over 0.01 account currency units, a currency mismatch or an empty list with nonzero investments excludes that account from totals. Prices may move between the two reads. Refresh both and check for missing positions if the difference persists. Refresh after upgrading to start a history with this check.

The instrument currency applies to the share price and the wallet currency applies to reported unrealized profit or loss. Both require available FX rates. Reference FX can differ from the broker conversion.

**Large Agent and MCP reads**

When `trading_positions` or `trading_orders` returns `next_page_cursor`, repeat the same request with that value as `page_cursor`. Keep the profile, connection, filters and broker cursor unchanged. Append each list separately using `page.offsets` and compare its length with `page.totals`. A shorter list may finish early. Stop when `next_page_cursor` is absent. Counts cover this broker response only. The response retains scope labels such as `paper_reads_unverified` and `execution_scope`.

Each page describes the original observation at `page.observed_at`. Continuing a read does not requery the broker. Omit the cursor for fresh data. Continuations are held in process memory after redaction, usable for up to five minutes, with a shared 16 MiB limit. If the process restarts, the session or saved binding changes, or the cursor expires or is evicted, discard the partial set and start again. For a single oversized record or an oversized book use the local connector CLI.

Trading 212 returns one [history page](https://docs.trading212.com/api/section/pagination/parameters)
per request. To read Practice fills, start with
`vibe-trading connector orders trading212-paper-sdk --connection-id <id> --include-executions`.
For a live read-only connection choose `trading212-live-sdk-readonly`. Repeat the same command
with the printed `--execution-cursor '…'` argument until the CLI shows **Last history page**.
Keep the quotes around the path. Each request also refreshes current open orders.

In Agent or MCP, call `trading_orders` with the same connection, `include_executions=true`
and the previous `next_page_path` as `execution_cursor`. Finish all local `page_cursor` continuations first. Only the last local page exposes the broker path. A page can contain cancelled
orders without trades and still have another page. Stop at a null path.
`executions_complete` marks the last page only. Each response contains that page’s
trades. Count each `fill_id` once using its signed `fill_quantity`. The order’s
cumulative `filled_quantity` can recur across pages. Only local HTTP replay has been verified.

Alpaca Portfolio uses signed account equity, including zero and negative values. If equity is absent, it uses the reported portfolio value. A missing currency, missing total or malformed equity fails the source. Excluding cash preserves debt. Older Alpaca snapshots could substitute the market value of positions for equity. They stay on disk, but are excluded from current views, comparisons and history. Refresh to start a new series.

For Alpaca, short positions carry a negative quantity whether the incoming quantity is signed or absolute. An unreadable position list or conflicting long quantity stops the read. Only closed orders with positive filled quantities appear in the optional execution summary. This includes partially filled cancellations and excludes unfilled cancellations. For historical data, use `1m`, `5m`, `15m`, `30m`, `1h`, `4h`, `1d`, `1w` or `1M`. Empty quotes, missing bars and unsupported intervals produce errors. SDK replay with local responses checks request routing and parsing only. Broker access and data subscriptions still require separate verification.

For Robinhood, pick an account from the broker's list with `vibe-trading connector select-account <id>` or the connection center. Each eligible equity position uses the more recent regular-hours or extended-hours trade and shows its quote time. An unusable quote leaves the row unpriced. Accounts with non-zero or unreported options, crypto, futures, event-contract, mutual-fund or fixed-income values fail the source because an equity-only view would be incomplete.

### AI-friendly connector onboarding

Built-in SDK connectors publish one machine-readable onboarding contract: authentication type, required credential fields, optional dependency, install command, and the read-only operation used for verification. `trading_connections` exposes the same contract to MCP clients, while the Portfolio connection center renders it as a generic form. The contract contains field names only — never credential values.

For a terminal-first setup, let the CLI collect secrets locally instead of putting them in a prompt or shell arguments:

```bash
vibe-trading connector setup okx-live-sdk-readonly \
  --connection-id main-okx \
  --label "Main OKX"
```

The CLI prompts in the local terminal, stores values under that connection id in the OS keyring, and runs the connector's read-only check. The equivalent Web flow is **Portfolio → Manage accounts → Open connection center → choose a template → save to keyring → test connection**. MCP read tools may use `connection_id`; the process resolves its credentials from the vault, so keys never travel through MCP. A legacy connection can use its connector file or environment when the optional keyring package is absent or a successful lookup finds no saved fields. A locked or malfunctioning vault stops the read. Unlock or repair the vault and retry. A connection explicitly bound to the vault always requires its saved credentials.

If a save is interrupted, re-enter all required fields together in the connection center or run `connector setup` again. The connection stays unavailable for reads until recovery. The form and CLI stop marking possibly mixed fields as saved. During an ordinary update, leaving a saved field blank keeps its existing value.

When a connection uses a local connector file, refreshing Portfolio records
a fingerprint of the file metadata. Replacing or editing that file can start
a new history window even if the account number stays the same. Refresh after
an edit. A change detected during a refresh prevents that snapshot from being
saved. Earlier snapshots remain in the local archive. Connections with credentials
saved in the OS keyring ignore changes to the fallback file.

Refresh Longbridge and any eToro connection that uses fallback credentials
after upgrading. Earlier snapshots stay in the archive. For these two
connectors, a change to the environment credentials loaded by the app
also changes which snapshots and read checks are visible. Restart the app
after changing credentials in your shell. Connections saved to the OS
keyring ignore changes to these environment values.

Longbridge checks the selected connection in its isolated reader before
reading balances and positions, before requesting quotes and before
returning results. If the selection changes, check the app’s environment
and refresh again. When two connections use the same access token,
Portfolio counts the first successful read once and flags the other
connection as a duplicate. When a refresh observes a different token,
earlier valuations are no longer available for reports, exports or Agent
analysis, even if that refresh fails to read the book or you switch back.
A temporary interruption with the same token preserves the history after
the next successful refresh. The [account balance response](https://open.longbridge.com/docs/api/account_balance)
does not provide an account number. Different tokens can still lead to the
same broker account. The [stock positions response](https://open.longbridge.com/docs/api/stock_positions)
identifies the account type only. When multiple Longbridge connections contribute
to the total, Portfolio warns about possible double counting. The warning also
appears when you reopen an older analysis. In **Manage accounts**, keep one
connection per account and refresh. A successful read of every connection
does not establish that the accounts are distinct.

For Alpaca, use a separate connection without saved keyring credentials for
TAP. With TAP enabled, a connection bound to the keyring refuses requests
before either transport can use the wrong account. To use the keyring
connection again, run it with TAP disabled. All TAP connections in one
process use the same configured proxy credential name.

Refresh Alpaca and Trading 212 after upgrading. Earlier snapshots stay
archived. Portfolio now reads the account and positions with one credential
configuration per refresh. A change of proxy URL, agent key or credential
name invalidates the current read evidence and history selection.

With Alpaca TAP, Portfolio checks the account number before and after
reading positions. If those numbers differ, review the proxy credential
and refresh. A confirmed account conflict excludes that source from totals
and separates its earlier history from later curves and reports, even when
the original login returns. A temporary outage alone does not split history.
For both Paper and live read-only connections, Portfolio compares any account
number echoed by the positions with the summary. Each environment uses a
separate digest. This catches a temporary proxy switch even if the account
switches back before the second summary. If positions carry no identity,
such a switch can still go undetected. Verify the account after a server-side
change. Refresh to start a new series. Older Alpaca snapshots remain on disk
but cannot establish this check for current analysis or connection evidence.

If the account summary identifies a different login and the next positions
or valuation step fails, Portfolio records a connection-specific digest of
that login. It uses the digest only to separate history. The failed reading
contributes no value and cannot authorize a report, a comparison or an Agent
investigation. After returning to the original account, refresh twice to
establish a new comparison. If the login stayed the same, a failed refresh
leaves a gap and the last successful date remains available.

For local IBKR and Futu connections, edit **Host / Port** in that connection's
card, then click **Test** to save the address and check it. The CLI equivalent
uses the same saved endpoint:

```bash
vibe-trading connector setup ibkr-paper-local --connection-id my-gateway --host 127.0.0.1 --port 4002 --skip-check
```

The address is scoped to that connection and is also used by agent reads with
its `connection_id`.

### When Paper reads can include real funds

Dhan, Longbridge, Shoonya, Upbit and Zerodha simulate orders locally. Their Paper connections can still read the account behind the configured credentials. Portfolio excludes these profiles from totals, history and change investigations. Previously selected connections remain visible but disabled. Remove the disabled row in **Manage accounts** and choose a Portfolio-eligible live read-only connection for real holdings. For simulation, use a local Paper ledger or an isolated broker sandbox.

Standalone broker reads remain available. Check `paper_reads_unverified` in connector responses or `vibe-trading connector list --evidence`. When true, the Paper label describes the order environment only. Neither a successful read nor a public quote verifies trading access.

### Choose an IBKR TWS or Gateway account

Save the endpoint on a local IBKR connection, then click **Choose account**.
Use one connection per managed account. If the gateway lists several accounts,
a connection test may ask for a selection. Select the account and test again.
The CLI can save the address first and then list accounts interactively.

```bash
vibe-trading connector setup ibkr-paper-local --connection-id my-gateway --host 127.0.0.1 --port 4002 --skip-check
vibe-trading connector select-account my-gateway
```

A stored selection takes precedence over the local IBKR configuration. Clear
it with `vibe-trading connector select-account my-gateway --clear`. Without an
explicit or configured selection the connector requires exactly one managed
account. A missing selected account stops the read. If you change logins,
refresh before relying on history. A failed identity check hides the old curve
until the same account is confirmed again.

This local reader recognizes numeric DU accounts for paper and numeric U
accounts for live read-only. Mixed, unknown or ambiguous account lists fail
closed. A portfolio refresh requires one base-currency NetLiquidation row
and a stock or ETF book. Account summary, positions, open orders and fills
are scoped to the same account. Missing contract identity or unsupported
instruments can prevent a refresh. A quote for a different contract cannot
price a holding. A read-only session requests open orders explicitly.
The connection check requires a successful response with one account matching
the configured selection and environment. A missing or conflicting account
returns an error in the CLI, connection settings and Agent.
These checks do not verify broker permissions or authorize trading.
The separate IBKR MCP profile does not use this gateway picker. Its summary
and positions requests take no account argument. Enable only one connection
to that remote book. A second alias is excluded from totals and marks the
refresh incomplete. Portfolio requires a base currency, finite net liquidation
and unique stock or ETF contracts with explicit currencies. Negative net
liquidation remains negative. If a response signals an error, truncation,
another page or a conflicting position count, Portfolio excludes the account.
Retry a full read-only refresh and compare it with the broker view. A complete
empty list is valid. The tool mapping alone cannot verify account access.

In `vibe-trading portfolio sources`, `experimental` identifies mappings
that still need verification. The credentials column shows local configuration
only. A configured connection may still fail a read.

After upgrading, refresh IBKR official MCP and Robinhood connections to
establish a baseline under the new page checks. Only compare subsequent
complete readings. Earlier successful readings remain in the local archive
but cannot supply current totals, report inputs or research comparisons.
The IBKR TWS history is unaffected by this change.

For IBKR and Robinhood MCP, the connection fingerprint includes the configured
server URL, cache directory and file metadata in the OAuth token collection.
The fingerprint check never reads token contents. A token renewal or a change
to a shared token collection can start a new history window. If this happens
during refresh, retry once authorization is stable. After reconnecting, verify
the account in the broker interface. An unchanged cache cannot prove that the
broker still serves the same account. [IBKR hides account IDs from AI integrations](https://www.interactivebrokers.com/support/faq/content/connecting-ibkr-account-ai-platform-1437187133).
When both TWS and MCP are enabled for live IBKR holdings, Portfolio reads
TWS only and marks the result incomplete. A failed TWS read never triggers
an automatic switch to MCP. In **Manage accounts**, keep one channel enabled
and refresh. You can keep several TWS connections to distinct accounts.
Older totals that combined TWS and MCP remain in the archive and are excluded
from the active curve and change analysis.

### Choose a Futu OpenD account

Use a positive whole share quantity and omit the cash amount when submitting
a Futu order. The SDK rejects a notional even when a quantity is present.
The live gate records the refusal before pricing or account reads. This
does not use a daily trade slot.

For Paper and live orders, OpenD can return an order ID before its order
lookup supplies the details. Vibe checks the returned code, side, whole-share
quantity, order type, time in force and limit price where applicable. The
order must be submitted, partially filled or fully filled. If the details
are unavailable or inconsistent, check the selected account's orders and
fills before taking any further action. The local test uses the Futu SDK
with simulated transport. It does not verify a live account.

Portfolio expects a single funds summary for the selected account. Zero and negative net assets are preserved. Refresh once after upgrading. Older OpenD observations remain archived but cannot join the current series because they could substitute holdings for net assets.

Expand **Cash and financing** or run `vibe-trading portfolio show` to see balances and withdrawable amounts in each currency OpenD reports. These amounts are already part of the consolidated balance. Missing values stay blank or show a dash. Negative balances retain their sign. The cash change breakdown requires matching native currencies and rates at both observations, with the converted amounts reconciling to both recorded cash totals. For example, CNH is distinct from CNY. Missing CNH rates leave the breakdown unavailable.

In the connection center, click **Choose account** on a Futu read-only connection.
The list comes from the saved OpenD gateway and shows accounts in the selected
environment only. Disabled accounts cannot be selected. For two accounts, create
two connections and select one account on each. The CLI uses the same list.

```bash
vibe-trading connector setup futu-paper-sdk --connection-id my-opend --skip-check
vibe-trading connector select-account my-opend
vibe-trading connector select-account my-opend --clear
```

The last command removes the connection-specific selection. Without a selection,
reads use the configured `futu.json` account ID if present, then allow automatic
selection only when exactly one account is available in that environment.
An unavailable configured ID fails the read. A health check also rejects a
response for another account, profile or OpenD trading environment.
You can also pass `--account` to
`connector setup` with checks enabled. Keep IDs as strings in API clients.

Portfolio excludes repeat reads of the same account from totals and marks the
snapshot incomplete. A change of account starts a separate history for comparison.
Refresh after switching OpenD logins. Once a refresh detects a different account
or cannot establish its identity, pinned valuations from the previous account
are unavailable. For both OpenD and IBKR, switching back to the original login
starts a new history window. Earlier snapshots and pending research stay
unavailable even if the intervening login was observed during a partial refresh.
A temporary connection failure alone allows history to resume once the same
account is confirmed. Queued weight investigations are cancelled at dispatch, and
ongoing investigations recheck before each model call and before accepting the
result. A request already sent cannot be recalled. The worker checks local
observations and does not contact OpenD to detect a switch between refreshes.

Account selection here grants no trading permissions. Trading profiles still use
their own configuration and live authorization. A new Futu live order requires
an explicit OpenD account ID in the mandate's `account_ref`. If the trading
configuration specifies an ID, it must match. Positions and funds must both
confirm that account in the REAL environment. A missing binding blocks the
order even if OpenD has only one available account.

Do not paste broker API keys into an AI chat. Let the AI choose the connector, install the declared dependency, and interpret diagnostics; enter secrets only in the local hidden terminal prompt or local connection form.

### Robinhood account selection

Select an account for each read-only Robinhood connection. During a refresh, the first successful read for a selected account contributes to the total. Portfolio skips subsequent connections to the same account, marks the snapshot incomplete and identifies the excluded connections. Select a different account or disable each duplicate, then refresh.

For a direct read, use `vibe-trading connector positions robinhood-live-mcp-readonly --connection-id NAME` or `trading_positions(connection_id="NAME")`. The same selection applies to account summaries. Named reads use the saved profile, reject conflicting account or profile arguments and never launch an interactive login. Without a saved connection, pass the account explicitly with `--account` or the tool’s `account` argument. Account summaries, positions and orders never fall back to the broker default. The read-only Robinhood profile has no order history operation, even if the server enables it. If authorization is missing, the CLI exits with a failure and shows the authorization command. If the binding changes during pagination, refresh the selection and start again. No partial book is returned.

Portfolio checks any account number returned in the portfolio summary, on a position or in a page envelope, including later pages. A mismatch excludes the entire source before quote requests. Some replies omit the account number. In that case the selection identifies the request scope only. Account identity has not been independently confirmed. The mapping is experimental and does not establish permission to trade.

For order records, use `vibe-trading connector orders robinhood-live-mcp --account ACCOUNT` or `trading_orders(connection="robinhood-live-mcp", account="ACCOUNT")`. Replace ACCOUNT with the selected account number. This read places no orders. The result carries `order_scope=broker_reported`. The list can contain different states. It does not establish which orders are open or provide an execution ledger. Omit `include_executions`.

A Robinhood positions or orders read stops after 100 pages, including the
first page. A repeated cursor, failed follow-up or explicitly partial reply
invalidates the read. Retry from the start. If the broker reports an expired
token, reconnect first. Portfolio excludes the affected source from totals.

Portfolio and live authorization reject incomplete Robinhood replies, including errors inside the balance or buying power. A buying power account number must match the selection when present, and its display currency must agree with the balance currency. Check the selected account and refresh if the read fails.

Robinhood valuations saved before these checks remain on disk. Refresh to establish a new baseline before comparing valuations or using the new snapshot for research.

### Alpaca public crypto market data

Use a slash-delimited USD pair on either read-only Alpaca profile. The
[latest quote](https://docs.alpaca.markets/us/reference/cryptolatestquotes-1)
contains bid, ask, sizes and the quote time. Check the UTC timestamp in
the CLI before using the quote. A timestamp up to 100 ms ahead of the
local clock triggers one fresh public read after the difference elapses.
A larger lead, a second future timestamp or a quote at least 24 hours
old fails the request. No order or account operation is retried.

[Crypto bars](https://docs.alpaca.markets/us/reference/cryptobars-1) are
returned oldest first, with UTC opening times in epoch milliseconds. Daily
history (`1d`) includes the current day (`closed_only=false`). For `1m`, `5m`,
`15m`, `30m`, `1h`, `4h`, `1w` and `1M`, history ends at the most recently
completed interval (`closed_only=true`). Weeks begin on Monday and months on
the first calendar day. The connector requires 1 to 1,000 consecutive bars.
A missing interval, short response or unexpected opening time fails the read.
Retry after publication or reduce the limit for pairs with shorter histories.

```bash
vibe-trading connector quote BTC/USD alpaca-paper-sdk
vibe-trading connector history BTC/USD alpaca-live-sdk-readonly --period 1d --limit 3
vibe-trading connector history BTC/USD alpaca-paper-sdk --period 1M --limit 3
```

For Agent tools use `trading_quote` or `trading_history` with the same
`connection` and `symbol`. Both profiles use the same public US crypto
feed without sending account credentials. Runtime shows the pair and
observation times under each profile. These checks establish no stock feed,
account, sandbox or trading access. Crypto pair orders are refused for both
Paper and live. With TAP enabled the connector declines these reads to keep
all outbound Alpaca traffic on the configured route.

### Tiger and Alpaca account identity

Portfolio uses the account number reported by Alpaca and checks that Tiger
returns the same account for balances and positions. Two connections to the
same account at one of these brokers contribute at most once. Check the failed
source and remove the duplicate before relying on totals. Refresh after upgrading
if an older snapshot lacks account identity. Changing the observed account
separates history and invalidates old research inputs as described above.

Refresh Tiger after upgrading. Earlier snapshots lack the current response
checks and are excluded from comparisons. Account, position and order reads
require an integer zero result code and reject contradictory failure flags.
The account check also requires a three-letter currency and a finite net
liquidation value. A zero balance is valid. The connection report omits the
account number, private key path and raw broker errors.
The adapter requests all position types and rejects a book containing instruments
outside its stock and ETF scope. It also rejects a truncated response with a
continuation token. Quote reads do not request a market data device transfer.
Check permissions in the broker app if quotes are unavailable. The local tests
exercise TigerOpen 3.9.5 with synthetic responses. Other SDK versions may have
different response handling and will fail if the adapter cannot check the book.

### Select the account for a live mandate

Review the proposal’s symbol list before confirming. The saved mandate
allows new orders only for those broker symbols, compared in uppercase.
Venue prefixes and contract suffixes matter. Narrow the list at approval
or request a fresh proposal to expand it. The Runtime page, CLI and
`GET /live/status` show the approved symbols. Older mandates without this
list remain visible. Renew them to start the runner or submit new orders.
Cancellation and the kill switch remain available.

For Alpaca, Tiger, Futu, MT5, OKX, Binance and eToro, open the proposal in Web or select a proposal
in the interactive CLI. Choose the account explicitly, even when there is
only one. Reopening the Web dialog refreshes the list and clears the choice.
The selector reads the local SDK configuration. Portfolio connections and
their credentials remain separate. Configure the corresponding live SDK
account first if the expected account is missing.

The authenticated `GET /live/accounts?broker=alpaca` response uses
`sdk_binding_available` for SDK choices. Keep `account_ref` as a string.
The flag means the account can be selected for a mandate. Broker permission
to submit an order remains unverified. Robinhood still requires its own
`agentic_allowed` permission. A human confirmation sends a literal JSON
boolean `true` for `consent_ack` to `POST /mandate/commit`. The server reads
the account choices again before saving. An old mandate without the correct
account must be renewed before a new order.

For SDK accounts, the server ignores MCP servers with the same broker name.
The SDK identity check alone does not verify current funding. Robinhood MCP
requires a fresh funding check for the selected account. Both paths enforce
the proposal limits and the order checks.

Send the selected profile number and lifetime (1–365 days) as JSON integers.
The daily trade cap also requires an integer. Select a different profile
through `selected_ordinal` instead of editing its number in `adjustments`.
Only one confirmation can consume a proposal. If saving fails after that
point, check the active mandate and request a new proposal before retrying.

Check **Funding used for leverage** separately from **Max total exposure**.
Funding is the denominator used in the mandate's leverage check. Exposure
limits the gross value after the order. For example, a proposed funding
basis of $500.25 and exposure limit of $900.75 remain separate after
confirmation. The Web confirmation and CLI show both values. Older proposals
without an explicit funding field may show a dash. Request a fresh proposal
to review both values. A fresh broker check cannot widen a proposal limit.

If a stored mandate has malformed limits, timestamps or a non-boolean
halt flag, the loader rejects it. Review and renew it through the consent
dialog. The runner and new orders require a supported mandate from the
instant of consent until just before expiry. If the consent time is in the
future, check the system clock. The halt sweep can still attempt cancellation
after expiry. It checks consent before each automatic exit and stops if the
mandate or bound account changes. Check remaining orders and positions in
the original account. Older mandates without a halt flag default to cancel-only.

Direct SDK cancellation remains available during a halt or after expiry.
When a mandate is on file, cancellation must use its account. Tiger passes
the account explicitly. Futu pins the OpenD account before unlocking.
MT5 checks the login and server, then rechecks the terminal at dispatch.
Alpaca checks the account number and credential route. Binance and OKX
compare the account identity with the selected spot account. eToro also
verifies the opening order. If the saved mandate is unreadable, the account
has changed or the broker cannot verify it, check outstanding orders
directly with the broker. A missing mandate still allows cancellation under
the connector's own account checks. Cancellation does not consume a daily
order slot or authorize a new order.

Live authorization proposals, committed mandates, daily counters, pending
actions, scheduled live jobs and reconciliation snapshots reject duplicate
JSON fields and non-finite numbers. If a proposal fails validation, generate
a new one and review its account and limits. For a damaged mandate, renew
authorization. For an unresolved order, preserve the pending record and
compare the broker's order and fill history with the audit before retrying.

The daily order limit rolls over at midnight UTC. Both the SDK and MCP
gates block new orders if the saved counter is unreadable, malformed or
dated in the future. Check the system clock and compare the broker's order
history with the live audit before repairing the counter. A missing counter
starts at zero, so deleting the file loses today's count.

The MCP gate checks that the remote tool can receive all approved order
arguments. It reserves a daily slot on disk before sending. A confirmed
rejection releases that slot. A timeout, interrupted process, missing order
ID or conflicting receipt can leave a slot occupied until rollover. An
unconfirmed submission may already be live. Check the selected account's
orders and fills before placing another order. Transport success alone
cannot confirm acceptance.

For Binance, eToro, Futu, MT5, OKX and Tiger, the SDK gate also reserves
a slot before dispatch. A failed final authorization check releases the
reservation. Once dispatch starts, the slot remains occupied for that UTC
day even if the connector reports an error. This conservative count can
exceed the number of orders the broker accepted. Risk-reducing actions
such as cancellation do not reserve a new slot. Alpaca retains its separate
pending-order recovery and counts confirmed submissions by action ID.

During a halt, the runner attempts each exact order ID once per sweep.
It skips automatic exits for repeated symbols, boxed holdings and conflicts
between direction and quantity. Other unambiguous positions remain eligible.
Check the live audit for incomplete sweeps. After an attempted write the
runner suppresses replay for that halt episode, even if confirmation is missing.

The sweep records cancellation only with a matching order ID and a canceled
state. A closing order needs an order ID, matching symbol and side, and an
accepted or filled state. Acceptance alone leaves the fill unconfirmed.
These checks are local. Robinhood's live write schemas remain unverified.
If the response is unrecognized, inspect orders and remaining positions
directly at the broker before deciding whether to act again.

For Robinhood the local commit policy requires a fresh USD portfolio reply.
It caps funding, order size and exposure at the lowest of total account
value, buying power and unleveraged buying power. If any figure is absent,
nonpositive or invalid, check the selected account and retry the read.
If the selected profile exceeds a cap, request a smaller proposal.
This conservative policy can reject a mandate when funds are already invested.
Existing mandates are not rewritten.

Duplicate account numbers or malformed deactivation flags make the account
list unusable. Conflicting account numbers in the balance, positions or open
orders invalidate the read. A runner also discards a reply if the mandate
account changes during the request. The order guard denies a new order
when the bound balance cannot be read. A missing account echo remains
unconfirmed. These checks have been exercised with local MCP fixtures.
They do not establish that a live broker will execute an order.

For Binance spot, select the masked [account UID](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/account)
and approve exact pairs such as `BTC-USDT`. A live account must report
`accountType=SPOT` and `canTrade=true`. This check cannot confirm that a
particular API key has order permission. Switching UID, changing free or
locked balances between checks, or losing trade eligibility stops dispatch.
Renew previous mandates without a matching account. USD-M observation stays
read-only and cannot serve as a spot order profile.

Binance spot quotes, candles and instrument searches request metadata for
the exact pair on the selected host. These reads use a fresh client without
credentials. The public probe loads CCXT before timing gateway requests.
A cold application process may still time out while importing the SDK.
Retry the same profile and interval after startup.

Portfolio and the live gate use Binance spot quotes and the public
[Coinbase Exchange USDT/USD ticker](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-ticker).
Only the fixed public USDT/USD pair goes to Coinbase. The ticker must be
no more than five minutes old. Missing or invalid reference prices prevent
valuation and new live submissions. Refresh old snapshots after upgrading.
The portfolio notice shows the reference price and time. Spot exposure by
currency shows the asset held, including USDT. The live gate treats USDT
as funding and includes other coins in its exposure limit. A cross-pair
sale can create exposure to the coin received.

The gate reserves the remaining value of priced open buys. Unbounded
orders or missing conversion pairs stop submission. The spot account
covers nonzero balances and identifiable Simple Earn Flexible holdings.
If Earn access is unavailable, only spot balances are returned. An incomplete
or ambiguous Earn page fails the read. Locked products, separate algorithmic
orders and activity in other wallets are outside this check. A trade or
transfer through another client can still race the final account check.
Check the broker order book before retrying an unconfirmed response.

For OKX, use a spot-mode account. The picker shows the end of the
[requesting account UID](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-account-configuration).
Each subaccount has its own identity. Consent binds the UID, HTTPS origin
and environment. The order gate compares the open-order, position and
balance reads with the selected account, then checks identity again before
dispatch. A saved `expected_uid` also pins private reads and demo orders.
Renew an older mandate before submitting new orders.

Portfolio and the live gate use the same
[USD balance details](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-balance).
Refresh older snapshots. Each currency must appear once. The sum of
`eqUsd` amounts must reconcile with `totalEq` within one cent. An empty
wallet cannot explain positive equity. Margin and derivative books are
unsupported. Portfolio shows each balance at its reported USD value.

Live spot checks treat USD, USDT and USDC as funding currencies. Use an
approved pair such as `BTC-USDT` with one of those quote currencies.
The gate requires positive quote holdings to convert USDT or USDC to
USD. A quantity order needs an OKX quote. A market order specifies its
[size unit](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order)
explicitly, using base currency for quantity and quote currency for amount.
Remaining buys on the standard [pending orders endpoint](https://www.okx.com/docs-v5/en/#order-book-trading-trade-get-order-list)
reserve exposure at their limit price. An unpriced buy, an incomplete
page or an ambiguous order blocks new submission. An outstanding sell
does not reduce measured exposure. This check cannot reserve untriggered
conditional orders on other endpoints or prevent changes from another
client between reads. Authenticated OKX reads and execution still require
broker verification.

Tiger checks the configured account against both account and position reads.
For Alpaca, account selection, mandate confirmation and new live orders
require a matching active USD account. The local gate checks three fields
from the [Alpaca account model](https://alpaca.markets/sdks/python/api_reference/trading/models.html#alpaca.trading.models.TradeAccount).
The original JSON must explicitly report `false` for `trading_blocked`,
`account_blocked` and `trade_suspended_by_user`. Missing fields, strings
and numbers cannot establish permission, including values the SDK might
convert to booleans. A transfer restriction alone does not block this check.
The SDK and TAP paths both apply these rules. If an account response
cannot establish eligibility, the account picker and commit endpoint
return HTTP 409 with code `alpaca_account_unavailable`. Check account status
in Alpaca before retrying. A readable balance alone does not establish
live eligibility. All Alpaca reads must be live. The Alpaca positions
response does not identify the account independently. Avoid switching
credentials during the request. Futu checks the selected OpenD ID on both
reads and pins it for submission. A conflicting environment marker, an
explicitly partial book or an error reported alongside success blocks new
SDK orders. If an Alpaca lookup contradicts the original account or reports
a partial result, the pending order stays unresolved. Check the original
account and broker order before retrying. Recovery never resubmits an
order. Existing cancellation controls remain in place.

### Pricing a live quantity order

The direct SDK gate requires a successful, complete quote for the requested
instrument. A missing or conflicting quote stops the check. Historical data
loaders cannot replace it. Check the symbol, broker feed and market access
before retrying. MT5 uses its contract sizing function for lots.

For a buy, the check takes the highest available positive last, ask or bid
and uses the close only if those fields have no price. A higher buy limit
also counts toward the order amount. Binance uses the same conservative
quote rule for spot conversions. The check estimates exposure and cannot
guarantee a fill price. A single-instrument eToro quote requires exactly
one matching instrument ID in the rate response.

Binance and OKX spot tickers used for sizing must carry an exchange time
in milliseconds. The gate checks their age when pricing and again before
submission, including the Binance USDT/USD conversion time. Missing times,
future times and prices older than five minutes block submission. Check the
local clock and refresh prices before retrying. This age limit applies only
to these spot pricing inputs.

### Outstanding orders and exposure

The gate reads outstanding commitments before positions under the broker lock.
For Alpaca, a simple US equity limit buy reserves its unfilled quantity times
its limit price. The reserve counts toward gross exposure even against an
existing short. Covered limit sells are checked separately below. Other
outstanding order types block a new order until reconciled. A full [500-order response](https://docs.alpaca.markets/us/reference/getallorders-1)
may be truncated and also blocks submission.

For Tiger and Futu, the gate adds the remaining shares of each verified US
stock limit buy times its USD limit price to gross exposure. These
commitments cannot offset an existing short. For example, buying five
shares at a limit of $100 with half a share filled reserves $450 for the
remaining 4.5 shares. An unpriced order, a duplicate ID, a failed read or
an account mismatch blocks new live orders. Check the broker terminal
before retrying. Cancellation remains available separately.

- Tiger reads the [quantity and fill scales](https://docs-en.itigerup.com/docs/appendix-object-detail)
  independently. A positive fill with no reported scale leaves the reserve
  unknown. Cash-sized orders, options and linked strategies are excluded.
- Futu requests refreshed positions and [orders](https://openapi.futunn.com/futu-api-doc/en/trade/get-order-list.html)
  from OpenD and checks the US market, USD currency and stock metadata.
  If the quote context cannot confirm the stock, the order stays visible
  with an unknown reserve. A US ticker prefix alone cannot identify a stock.

For Alpaca, Tiger and Futu, outstanding simple USD limit sells of US stocks
require one matching long position per symbol. With five shares and two
open sells of two shares each, a further sale can cover at most one share.
The new sale must specify a quantity and fit any reported available balance.
The gate checks that balance separately because it can already exclude
[frozen shares](https://openapi.futunn.com/futu-api-doc/en/trade/get-position-list.html).
Unfilled buys supply no shares and pending sells give no exposure relief.
A missing or ambiguous holding blocks submission. Other mandate limits
continue to apply.

Use `vibe-trading connector orders tiger-live-sdk-readonly` or
`vibe-trading connector orders futu-live-sdk-readonly` on a configured
account. The **Reserved USD** column shows a dash when unknown. The
**Sell left** column shows the remaining quantity for recognized sells.
The Agent tool `trading_orders` returns `reserved_usd` and `pending_sell_qty` respectively.
The estimate measures gross commitments. Broker cash holds can differ.
The Runtime evidence panel describes the rule without reading an account.
Local SDK replay has not established permission to read or trade.

The lock serializes this application's submissions. Broker processing delays,
conditional orders omitted from the response and submissions from another
client can still change the book. An order filling during these reads may
temporarily appear in both the open orders and positions.

### Check the order duration

In Trading status, open the broker evidence panel and select the exact
profile. The placement row lists durations the adapter accepts for limits.
The same list appears as `limit_time_in_force` in `vibe-trading connector
list --evidence`, `GET /api/connections/evidence` and the Agent's
`trading_connections` tool with `evidence_for`. An absent list means the
mapping has not been reviewed. Acceptance by an adapter cannot establish
account permissions, instrument support or execution.

| Adapter | Paper limit | Live limit |
| --- | --- | --- |
| [Binance spot](https://developers.binance.com/en/docs/products/spot/enums) and [OKX spot](https://www.okx.com/docs-v5/en/) | GTC, IOC, FOK | GTC, IOC, FOK |
| [eToro](https://api-portal.etoro.com/api-reference/trading--real/create-an-order) | IOC | IOC |
| [Futu](https://openapi.futunn.com/futu-api-doc/en/trade/place-order.html) | DAY | DAY |
| Tiger | DAY | DAY, GTC |
| Alpaca and MT5 | DAY, GTC | DAY, GTC |

Choose the intended duration explicitly. DAY expires at the end of the
trading day. GTC can remain open across days. IOC cancels any unfilled
remainder immediately. FOK requires an immediate complete fill.
For limits the default `day` fails where it is unsupported. A rejected
request must never be retried automatically with a different duration.
For market orders on Binance, OKX, MT5 and eToro, leave the duration at
its default. The adapter sends no market order duration to those venues.

### Check an Alpaca submission

For live orders through the SDK or TAP, the initial receipt and the recovery
lookup use the broker’s order fields. The client order ID, instrument, side,
size, order type, limit and time in force must match the saved request.
The order ID, submission time, status and filled quantity must be consistent.

A timeout or conflicting receipt produces `order_submit_unconfirmed` in
the audit and `outcome=unknown` in the tool response. New risk stays blocked
while recovery checks that client order ID. Inspect orders and fills on the
same account before taking further action. An exact rejection uses no daily
allowance. An accepted order counts once, even after recovery.

The pending record stores a digest of the original live account number.
Recovery checks that account before and after looking up the order, including
when the current mandate has expired or trading is halted. A later live order
request checks the original order again while it is working. This request
cannot submit a new order, even if the lookup finds a cancellation or fill.
After resolution, a separate request must pass all current authorization and
risk checks. A changed account, a conflicting order ID, decreasing cumulative
fills or a legacy marker without account evidence keeps recovery blocked.
For an older marker, reconcile the original account and order manually.
The app cannot infer which account owned it.

### Check a cancellation request

For Tiger, Futu, OKX, Alpaca, eToro and KIS demo open orders, a successful request
returns `cancel_state=requested` and `cancellation_confirmed=false`.
Live audit records show `order_cancel_requested`. Alpaca callers that
previously used `cancelled=true` should check the final order status at
the broker. A fill can occur while cancellation is pending.

Binance spot checks the order ID, trading pair and CCXT status `canceled`.
MT5 checks the completed removal and the ticket in the echoed request.
These adapters return `cancel_state=confirmed` and `cancellation_confirmed=true`
on a match. Live SDK audit records show `order_cancelled` only for a matching
confirmation. An incomplete success receipt, conflicting order ID or transport
exception leaves the outcome unknown. Check fills even after a confirmed
cancellation because part of the order may already have traded.

For KIS, choose `kis-paper-trade` for demo orders. Both read profiles refuse
writes. Use the six-digit KRX code and whole shares. Automatic branch lookup
requires a single matching open order. If you supply a symbol, it must match
that order. The adapter checks the order number and forwarding branch in
the [order](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/order_cash/chk_order_cash.py)
and [cancellation](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/order_rvsecncl/chk_order_rvsecncl.py)
responses. Keep the original `order_id` separate from `cancel_request_id`.
After token expiry, only reads retry automatically. Check the demo order
list before resubmitting an unconfirmed request. These checks have been
exercised with local responses. Authenticated demo execution remains unverified.

Tiger sends the configured account and global `id` once. It never retries
with the account-local `order_id`. Futu matches one receipt by exact
order ID and trading environment. OKX checks the matching order ID and
result code. Alpaca and eToro acknowledge a DELETE request. Alpaca through
TAP requires a forwarded HTTP 204. An ambiguous result marked
`cancel_state=unknown` appears as `order_cancel_unconfirmed` in live audit.
Check the same account's order and fill history before retrying.
The Runtime evidence panel and `connector list --evidence` describe
these adapter checks without certifying private broker access.

### Changes during a live order check

The SDK and MCP gates recheck the mandate, its expiry and the halt flag after
account reads and any advisory review, just before handing off a new order.
The same check covers other SDK actions that increase risk. Changing accounts,
replacing limits or revoking consent during those checks blocks the pending
request. Review the refusal in the live audit log before starting a new request.
A halt cannot recall a request already handed to a connector. Existing
risk-reducing cancellation paths remain available.

## Inspect a broker profile

Opening or refreshing Runtime reads local status. `GET /live/status`
never initiates an SDK connection. **Verify connection** and **Retry**
can use configured credentials or a running local gateway such as Futu
OpenD and may read account data. The explicit
`POST /live/connectors/{profile_id}/verify` returns status metadata only.
After 15 seconds the next status request shows the profile awaiting
verification again. A successful check grants no trading permission.

A local configuration reload or a detected change to the profile's settings
file invalidates the cached result. When a newer check supersedes one in
progress, or the settings change during a check, the older request returns
HTTP 409. Refresh status and verify the current settings. Changes behind
a gateway or in an external vault may be invisible to this check.

In Portfolio → Manage accounts → Connection Center, **Test connection**
checks the saved connection. Editing credentials hides the previous result.
Save the new values before testing or clear the fields to check the stored
credentials. The CLI and `trading_check` use the same scope
when you supply the connection ID. For
`POST /api/connections/{connection_id}/check`, inspect `report.status` and
`report.connection_state`. HTTP 200 means the check ran. A failure can
still appear in the report. The API and agent omit account balances, broker
messages and gateway addresses. If the saved account, endpoint or credential
revision changes during the check, reload the connection and retry after
HTTP 409. A detected settings reload or replacement of the local SDK or
IBKR configuration file during the check also invalidates the result.
A response that reports success alongside an error, conflicting SDK
installation flags or an unknown connection state fails verification.
An SDK account check also requires a nonempty account response without an
error. The CLI lists declared capabilities from the selected profile.
Before labeling a response with the requested profile, the SDK, IBKR local
and local plugin paths check any returned profile ID, connector, environment
and transport for conflicts. A mismatch discards the account, position or
order data. Check the saved connection and selected environment before
retrying. Local simulated pending orders stay in the Paper ledger.
No check verifies order access.

To check a saved gateway, omit temporary endpoint and account options.
For example, changing the OpenD port for one check tests that temporary
target. The CLI labels the override, and `trading_check` returns
`check_scope: "override"` without a saved connection ID. An existing
account binding can still reject a conflicting override.

For Tiger and Toss connections with saved credentials, pass the profile
and `--connection-id` to `connector check`, `account`, `positions` or
`orders`. Leave Tiger's `--account` and Toss's `--client-id` unset. These
fields come from the connection's credentials. The same rule applies to
the corresponding Agent and MCP reads.

For Zerodha, save the Kite API key and access token in the OS credential
vault for each read-only connection. The check tests local SDK availability
and required fields without signing in. A token can be expired even after
this check succeeds. Kite reads reject HTTP errors, redirects and partial
responses before the SDK extracts the data. A successful empty net book
means the broker returned no net positions. It says nothing about delivery
holdings. Missing optional amounts, including cost and P&L, appear as null.
Execution reconciliation requires a filled quantity for each order.
Zerodha Paper reads can reach the real account.
Local simulation grants no live execution rights.

**INR reporting and account coverage**. You can display eligible accounts in
rupees. Dhan, Shoonya and Zerodha expose fund limits and net positions
without a reconciled delivery book and account value. OpenAlgo and mStock
also lack a mapped net account value. Portfolio keeps existing selections
disabled. The read-only connections remain available in Connection center
for separate queries. Do not add net positions to holdings or use available
margin as cash. For a holdings-only view, import an extraETF Investments
export with explicit currencies.

| Successful status | What the adapter checked |
| --- | --- |
| `setup_checked` | Shoonya and Zerodha checked local configuration and dependencies only. |
| `positions_checked` | mStock read both holdings and net positions, or OpenAlgo returned a positions book consistent with live mode. |
| `sandbox_positions_checked` | OpenAlgo returned analyzer positions only. Live account access remains unverified. |
| `account_checked` | Alpaca, Binance, Dhan, KIS, MT5, OKX, Tiger, Toss, Trading 212 and Upbit completed the adapter's account check. |
| `connected` | eToro, Futu and Longbridge completed their connection checks. |

Shoonya and Zerodha stop before login. Both require confirmation that the SDK
is installed. Zerodha also confirms that the credentials are configured.
Only mStock and OpenAlgo can report a successful positions check. An SDK
connection or account check fails if a supplied account reports an error or
the read verification flag explicitly indicates failure or has an invalid type.

When an SDK response reports a partial result, an outstanding page token or
conflicting account or environment markers, refresh the complete book for
the selected account. The live order gate checks individual positions and
open orders before submission. Alpaca checks raw rows before SDK conversion
and compares any echoed live account number with the authorized account
using a digest. An absent account number on a row adds no identity evidence.

mStock keeps holdings and net positions separate because the two books can overlap.
Empty lists are valid. Explicit errors, partial results, pending pages or empty
record objects invalidate the read. Check the broker session and retry both books.

OpenAlgo order reads cover the current day. The Runtime evidence panel and
`execution_scope=openalgo_today` describe this window. Check the CLI source label or
`openalgo_mode` before using a report. Analyzer activity belongs to the
sandbox. Under the pinned contract, live books omit the top-level mode
and Analyzer books carry `mode=analyze`. Any additional mode flags on the
book or its rows must agree. The connection check also compares the
Analyzer state and any mode flags in the ping response with the positions response. Explicit errors, partial
results and outstanding pages prevent a successful check. Keep the server
mode unchanged and retry the full read if the mode cannot be confirmed.

The [order book](https://docs.openalgo.in/api-documentation/v1/accounts-api/orderbook)
includes working stops awaiting their trigger. Unknown statuses, repeated
order IDs and incompatible open counts fail the read. Check the gateway
and refresh before relying on an empty book. With `--include-executions`,
the [trade book](https://docs.openalgo.in/api-documentation/v1/accounts-api/tradebook)
can show several fills with the same order ID. The connector retains each
fill even when the broker supplies no trade ID.

These labels describe the requested check for one profile. The capabilities
shown alongside it come from the registry. **Unexpired mandates** counts
mandates whose reported expiry is still in the future. A token or a completed
read alone contributes zero. A halted mandate can still have time remaining.
Check the runner, halt state and limits separately. An unreadable expiry is
treated as expired. Renew the mandate before starting the runner.

The service refuses writes on read-only profiles before broker dispatch.
Tiger, Alpaca, Futu, Binance, OKX, eToro and MT5 also reject the
`live-readonly` profile inside their order adapters. A legacy config
field such as `readonly=false` cannot grant trading permission. Use the
registered profile and the existing live authorization flow.

Open **Runtime → Broker capability evidence** or run `vibe-trading connector list --evidence`. The same data is available from authenticated `GET /api/connections/evidence`. The agent and MCP can inspect one exact profile with `trading_connections(evidence_for="ibkr-paper-local")`.

Refresh keeps the selected profile. If it disappears, choose a new profile before continuing. **Other bar intervals** counts intervals with a saved public observation. **Matching adapter and client** counts only intervals where both the adapter source and client version still match. Both counts exclude the daily bar. Neither count confirms current account or order permissions.

**Agent and MCP pagination**. The `profiles` list now contains one page. Check `total_profiles` and use the first page’s `profile_ids` index when present. Request setup details directly with `trading_connections(profile_id="okx-live-sdk-readonly")`. Use `evidence_for` separately to inspect operations and dated observations. For either listing, pass `next_page_cursor` back as `page_cursor` with the same lookup until the cursor is absent. On a paged evidence response, append only `evidence.portfolio_reads`. The operation list repeats on each page. If the selected profile, directory or requested evidence changes, restart the affected lookup without a cursor.

- **Local dependency** shows the primary package from the connector setup contract and its version in the running backend. Missing or unreadable metadata is reported separately. Installed packages can still fail to import or need other dependencies. Remote MCP profiles have no local broker SDK check. **Suggested read check** identifies a declared operation. Opening this panel never runs it.
- **Declared** comes from that profile alone. A local handler or remote MCP tool name identifies a code path. The inspection never calls that function or connects to a broker. A cancellation mapping may exist even when the profile has no separate cancellation declaration.
- **Public market data check** records a past credential-free request through that exact profile. The included observations cover Alpaca BTC/USD, Binance and OKX BTC-USDT, Upbit KRW-BTC, public NSE and BSE equity directories from Dhan, mStock, Shoonya and Zerodha, and both KIS directories for KOSPI and KOSDAQ. The KIS lookup requires 005930.KS to match native code 005930 and ISIN KR7005930003. The Zerodha check requires RELIANCE.NS to match Kite instrument token 738561 and exchange token 2885. The Shoonya check requires RELIANCE.NS to resolve to the NSE EQ trading symbol RELIANCE-EQ and instrument token 2885. The mStock check requires NSE series EQ, symbol RELIANCE and unique token 2885. The Dhan check requires RELIANCE.NS to resolve to 2885 in NSE_EQ. This lookup uses requests independently of the optional dhanhq account SDK. The quote check requires a matching ticker and a finite positive last price, except for Alpaca crypto where it checks the bid, ask and sizes and rejects a crossed market. The daily check requires three consecutive 24-hour bars with consistent positive prices and nonnegative volume. The Binance and OKX directory checks require an active BTC-USDT spot listing with matching base, quote and venue identifiers. Only read-only profiles have public test results. These calls can reach public endpoints shared by multiple profiles. They cannot confirm a private account, sandbox isolation, current uptime, feed freshness or order access. The report records the client version and time of the request without storing prices.
- **Multiple markets** appear as separate dated checks under the same search operation. The API, CLI and Agent keep the primary example in `public_read` and any other checked listing in `additional_public_reads`. KIS checks `247540.KQ` against ISIN `KR7247540008`. The BSE checks use `500325.BO`, including exchange token 500325 and Kite instrument token 128083204 on Zerodha. A missing or duplicated receipt for one listing cannot establish coverage for that listing. Other valid receipts remain visible.
- A dated Portfolio read describes the latest saved refresh for an enabled connection with the same ID, creation time, profile, account selection and endpoint. Only snapshots recorded with the connector account and position readers qualify. A successful observation must match the current snapshot and broker valuation versions. The saved refresh time, connection, broker, profile, position count, priced and unpriced counts and priced USD subtotal must agree with the stored position list. When Portfolio has saved a separate live login receipt, the snapshot and receipt must agree. If either half is missing or changed, refresh that connection to restore its dated read and Shadow comparison. Other accounts remain independently reviewable. Older snapshots without either record cannot establish cross-connection identity. Missing prices can still accompany a successful holdings read. The observation does not verify quotes or order access. Refresh older accounts that lack these fields. Repeated JSON fields in a registry, settings file or snapshot prevent that document from establishing access. Imported or injected reads are excluded. A missing connection or duplicate ID in the registry, source list or snapshot excludes that connection. Other unambiguous connections keep their observations. An unreadable registry prevents checking any connection. If the newest snapshot is incompatible, refresh again to collect current evidence. No earlier success is substituted. A failed refresh can include a valuation failure. Portfolio rejects account and holdings responses that report an error, partial data or an outstanding page even when the transport reports success. A mismatched TWS quote symbol or currency leaves the holding unpriced. Refresh to check previously saved observations under these rules. A missing record means no matching observation. Changing credentials outside the app or switching the account behind an unchanged gateway may be undetectable.
- A remote MCP connection check only establishes local authorization state. The inspector leaves broker verification false, including for quotes, order placement and cancellation. It grants no permissions and bypasses no mandate, limits, kill switch or audit checks.

**Shadow opening check.** Select a live source in Portfolio and choose **Track a shadow account** to request a comparison against a saved personal strategy journal. The link requires a current account binding, identifiable settled cash in a single supported currency and a match between cash plus priced holdings and the saved USD account total. The selected account’s cash and each stock or ETF must be reproducible from the snapshot’s FX rates. Each holding must belong to that connection and resolve to a distinct supported symbol in the same currency as the cash balance. Portfolio can display a balance using cached rates during an outage, but Shadow requires a fresh observation. Refresh after the rate service recovers or if the converted amounts disagree in either direction. For `paper track`, supply both `--snapshot-id` and `--portfolio-source`. The Agent and API use `snapshot_id` and `portfolio_source`. Use a snapshot captured after the journal's closing session. Holdings and available cash must agree with the journal. A Paper account, injected test data or file import cannot verify a live opening. If verification fails, refresh the selected source and check the journal.

In `paper compare`, `opening_basis` distinguishes `portfolio_snapshot` (cash and holdings matched at creation), `journal` (journal only) and `unknown` (legacy or conflicting evidence). The first segment records the opening journal version and, when checked, the capture time. The Portfolio summary omits the source digest and account identifiers from the comparison. Each account in a combined report retains its own opening basis. A later strategy switch leaves the opening record unchanged. Use `activity_source` to interpret subsequent trades, which come from the journal.

The opening check grants no execution rights. Later comparisons use journal updates. Reuse the original request ID and snapshot/source pair when retrying. Changing or dropping that pair conflicts with the existing request. Journal-only tracking remains available by omitting both fields on a new request.

The total and each account card show the source of funds. The snapshot API and Agent summary return `environments` and `includes_test_data` for successful accounts across all pages. Failed sources contribute neither a balance nor a label to the total. Check `read_origin` alongside `environment` in the positions CSV. An injected balance is test data even if its connector profile says live.

Portfolio rejects enabled broker Paper sources alongside live accounts or imported holdings at save and refresh. If an older selection mixes them, disable one group and save before refreshing. Snapshots with conflicting broker or environment labels are excluded from analysis and history. Some profiles rely on the operator’s environment selection. In particular, simulated orders can coexist with real account reads. Confirm the intended account at the broker. Local Paper and Shadow valuations remain separate comparison rows. Changing the selected account, gateway address or saved credentials starts a separate history, even when switching back. A label edit or blank credential form keeps the same history. If a change occurs during refresh, repeat the refresh. The app discards the mixed observation before publishing weight changes.

After saving credentials through the connection form or CLI, an unavailable vault stops that connection from using fallback credentials. Unlock the vault and retry. If a save was interrupted, re-enter the complete set of credentials. A legacy connection without a recorded vault binding can still use its original configuration. Snapshots without matching binding metadata are excluded from that curve.

**Checked at** (`at`) is the time the public probe received the response. The separate `market_at` field records the timestamp returned by the ticker (Upbit uses the last trade time), or the opening time of the newest daily candle. The panel shows both in the viewer’s time zone. A directory lookup carries only `at`.

Binance, OKX and Upbit history check every candle against the requested period. Binance and Upbit use UTC. OKX uses UTC+8 for the selected sessions. Daily candles open at local midnight, weekly candles on Monday and monthly candles on the first day of the month. Upbit minute candles must also carry the requested numeric unit. A conflicting row rejects the response. Gaps are allowed, and matching timestamps alone cannot prove the aggregation interval.

For a full [OKX candle](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-candlesticks), `confirm` is the ninth field. A string `"0"` means the candle is forming and `"1"` means it is complete. With only six to eight fields, the connector retains OHLCV and returns null for both `confirm` and `volume_ccy`. Treat these candles as unconfirmed. The public check requires all nine fields and compares the returned confirmation and currency volume with the original response.

For these three connectors, compare `returned_count` with `requested_limit` in `trading_history` before using the sample. The CLI prints both counts. For example, a request for up to three monthly candles may return just one from a sandbox. The count includes any candle still forming and does not establish uninterrupted coverage.

These crypto probes accept ticker timestamps within the preceding 24 hours and require the latest daily candle to contain the check time. OKX uses the adapter’s `1D` session starting at 16:00 UTC. Binance and Upbit use midnight UTC. The newest candle is still forming. A recorded timestamp cannot certify current quotes or authorize trading.

Binance spot, OKX and Upbit also check ticker time on each ordinary quote
read. A missing, malformed, future or day-old timestamp makes the quote
unavailable. The live Binance and OKX order checks keep their stricter
five-minute limit on every required spot quote. Upbit orders remain
local simulations.

Portfolio records the Binance spot ticker and Upbit trade time in
`price_as_of` on priced holdings and in the CSV. For Binance, the conversion
from USDT to USD has its own timestamp. In `portfolio_summary`, look for
`holdings[].spot_times` to see which broker and pricing step each time
belongs to. The snapshot's `as_of` is the refresh time. It cannot tell
you when an individual coin last traded. Refresh older Binance and Upbit
snapshots to capture the new evidence. OKX holdings use the account's
reported USD equity per currency, independently of the public ticker.

The source comparison covers the installed service dispatch and evidence files, KIS, mStock, Zerodha and Shoonya directory parsers, KIS ISIN validation, shared crypto price checks, profile definitions, SDK adapter and Binance shaping code. A difference anywhere in those files can change the fingerprint, including unrelated edits. The SDK comparison uses the installed package version. A missing package, a version difference and a source difference are shown separately. Matching files and versions do not guarantee a working connection.

### Look up a public listing

Open **Runtime → Broker capability evidence** and choose a read-only Binance, OKX, Upbit, KIS, Zerodha, Shoonya, mStock or Dhan
profile. Enter the exact code and press **Check public listing**. The
lookup checks the public directory for that profile. Opening
the panel, selecting a profile and editing the code do not run the lookup.
The result clears when you edit the code or change profiles. It does not
replace the bundled observations or grant any permissions.

- Binance and OKX use base currency first. Enter `BTC-USDT`. The lookup
  uses a credential-free spot configuration, independently of stored
  settings such as Binance USD-M. Binance displays the exchange identifier
  `BTCUSDT`. OKX uses `BTC-USDT` directly. An active entry describes the
  public catalog only. It does not establish whether you may trade.
- Upbit uses quote currency first. Enter `KRW-BTC` for BTC quoted in KRW.
  The [Korean pair directory](https://docs.upbit.com/kr/reference/list-trading-pairs)
  provides warning and caution flags. The interface displays any set flags.
  Absence of a flag cannot establish trading eligibility or safety.
- KIS accepts six-digit stock codes in the
  [KOSPI](https://github.com/koreainvestment/open-trading-api/blob/main/stocks_info/kis_kospi_code_mst.py)
  and [KOSDAQ](https://github.com/koreainvestment/open-trading-api/blob/main/stocks_info/kis_kosdaq_code_mst.py)
  directories. Use `005930.KS` or `247540.KQ`, retaining leading zeros.
  The Agent can call `search_symbol(query="005930.KS")` with a KIS read-only
  profile selected. The lookup returns only stock records (ST), including
  the native code, name and checksum-validated ISIN. A missing match does
  not trigger another venue or provider. Both profiles use the same public
  master. A match does not establish trading status, account connectivity,
  market data permissions or order access.
- Zerodha reads the exchange-specific [Kite instrument directory](https://kite.trade/docs/connect/v3/market-quotes/).
  Try `vibe-trading connector lookup zerodha-paper-sdk RELIANCE.NS` or
  `vibe-trading connector lookup zerodha-live-sdk-readonly 500325.BO`.
  The Agent can use `search_symbol(query="RELIANCE.BO")` with either read-only
  profile. The lookup matches exact EQ trading symbols or a BSE exchange code.
  Indices are excluded. Keep the Kite instrument token separate from the
  exchange code. Both profiles use the same public directory. This confirms
  neither account access nor a sandbox. The directory supplies no live prices.
- Shoonya uses its [public symbol masters](https://github.com/Shoonya-Dev/ShoonyaApi-py#scripmasters).
  Enter `RELIANCE.NS` for NSE series EQ. For BSE groups A and B use
  a ticker such as `RELIANCE.BO` or the BSE code `500325.BO`. The result
  includes the venue, series, instrument token and native trading symbol.
  When a Shoonya read-only profile is selected, the Agent can use
  `search_symbol(query="RELIANCE.NS")`. A failed search does not substitute
  a different exchange or provider. This lookup uses requests without
  Shoonya login or the optional private SDK. It does not check market
  data access, tradability or historical instrument continuity.
- mStock uses the [Type B instrument master](https://tradingapi.miraeassetmaps.in/docs/v1/typeB/market-quote-and-instrument/).
  Choose `mstock-live-rest-readonly` and enter `RELIANCE.NS` for NSE series EQ
  or `500325.BO` for BSE (groups A and B only). With that profile selected,
  `search_symbol(query="RELIANCE.NS")` uses the same directory. A duplicate
  ticker or token for the requested venue blocks the result. The first lookup
  downloads the full file. Once both exchanges have been scanned, the
  gateway can reuse a compact index for its fresh TTL (60 seconds by
  default). Duplicate symbols and tokens remain detectable. Expired and
  checksum-mismatched entries trigger another download. A directory entry cannot identify
  a private holding with a missing exchange or confirm account access.
- For Dhan, `RELIANCE.NS` identifies the NSE listing. Use `500325.BO` for the
  BSE code. Check the exchange segment together with the security ID.
  An empty result means no unique match.

```bash
vibe-trading connector lookup binance-paper-sdk BTC-USDT
vibe-trading connector lookup okx-live-sdk-readonly BTC-USDT
vibe-trading connector lookup upbit-live-sdk-readonly KRW-BTC
vibe-trading connector lookup kis-paper-sdk 005930.KS
vibe-trading connector lookup kis-live-sdk-readonly 247540.KQ
vibe-trading connector lookup mstock-live-rest-readonly RELIANCE.NS
vibe-trading connector lookup dhan-paper-sdk RELIANCE.NS
vibe-trading connector lookup shoonya-live-sdk-readonly RELIANCE.NS
vibe-trading connector lookup shoonya-paper-sdk 500325.BO
```

The CLI and authenticated `POST /api/connections/public-listing` accept
only the fifteen read-only SDK profiles from these eight connectors. The request
body contains `profile_id` and `symbol`. Each eligible profile in the
evidence response includes a `public_listing_example`. With a Binance or
OKX read-only profile selected, `search_symbol(query="BTC-USDT")` checks
that profile only. An empty result or failure cannot substitute another
exchange. The Agent can also use `search_symbol(query="KRW-BTC")` with an Upbit profile selected. Check the
candidate's source and exchange. A missing Upbit KRW pair cannot fall back
to a similar symbol on a different exchange. No private key is required.

For public SDK quotes, history and instrument searches, the service checks the original response and individual rows before adding the selected profile label. Conflicting environment markers, reported errors and explicit incomplete results produce `market_read_inconsistent`. Check the selected profile and retry the same listing and interval. A shorter series can still be returned when the connector reports its actual count. It cannot pass the three-bar check.

To repeat the public checks from a source checkout or unpacked source distribution, install the optional OKX dependency with `python -m pip install -e ".[okx]"` and run `PYTHONPATH=agent python tools/check_public_broker_reads.py`. The script uses a temporary home, disables gateway memory and disk caching, checks seventeen read-only profiles across nine connectors (including the two Alpaca profiles for quotes and bars), and prints JSON metadata. It exits unsuccessfully if any check fails. It never updates the bundled observations automatically. If the selected adapter source changes during a check, the command withholds the report. Wait for the edit to finish and rerun the command.

For Alpaca, Binance, OKX and Upbit, run `PYTHONPATH=agent python tools/check_public_broker_reads.py --periods` to check each candle interval. The probe checks three consecutive bars against the exchange calendar. It reads decimal numbers directly from the HTTP response and compares each open, high, low, close and volume with the adapter output. Rounding that changes a value fails the check, even when both numbers map to the same binary float. Expand **Checked bar open times** to inspect all three timestamps. The API, CLI and Agent expose the same UTC timestamps in `bar_opens`. Loading the evidence checks the three opens again against the requested interval and the original observation time. A missing or misaligned window cannot establish a successful check. Alpaca intervals other than daily must end at the last completed bar. All other checks require the current open bar. It deliberately fails on a short history or a missing interval even if an ordinary chart could show partial data. A failed check omits that receipt and makes the command exit unsuccessfully. By default the JSON output contains only successful observations. Add `--failures-only` to emit a separate list of failed read attempts with the client version, adapter digest, time and a bounded error label. Both modes return a failure exit code if any check fails. A missing client produces a local diagnostic only.

**Runtime → Broker capability evidence** shows the latest bundled failure alongside any earlier successful check for that exact profile, operation, listing and bar interval. Refresh reads the bundled records without contacting the broker. The CLI, Agent and API expose `public_failures` on operations and `failure` on individual history intervals. A newer successful check in the bundle clears that warning only for its own scope. Neither a failure nor a missing check counts as verified access. The interval totals exclude earlier successes followed by a failure. When a bar count check fails, compare `endpoint_count` (bars in the public response) with `adapter_count` (bars returned by the connector). Equal short counts mean the response itself was short. A mismatch means the number changed during processing. Older records may lack these counts.

Use the following command to collect successes and failures from the same run. It checks each profile, operation, listing and interval once, including daily bars only once.

```sh
VIBE_GATEWAY_SOURCE_TIMEOUT=25 VIBE_GATEWAY_REQUEST_TIMEOUT=30 PYTHONPATH=agent python tools/check_public_broker_reads.py --report
```

The JSON report splits the `expected` checks into `reads`, `failures` and `unavailable`. The last list identifies local client packages whose versions could not be read. Either kind of gap produces a nonzero exit code. To narrow the report, add `--profile` for one profile or `--periods` for historical bars only. A public check provides no evidence of access to private balances or orders.

To retry a single interval, use the exact read-only profile and interval.

```sh
PYTHONPATH=agent python tools/check_public_broker_reads.py --report --periods --profile binance-paper-sdk --interval 1M
```

To check public listings, run `PYTHONPATH=agent python tools/check_public_broker_reads.py --report --listings-only`. Add `--profile dhan-paper-sdk` to check the NSE and BSE listings separately for one profile. The checker compares each lookup with a unique record from the same HTTPS response. It checks spot pair identity and status or warning flags, Indian equity identifiers and series where available, and Korean stock codes, names and ISINs. The original directory stays in memory. If mStock times out, see the process-specific timeout example below.

To verify just the public quotes, run `PYTHONPATH=agent python tools/check_public_broker_reads.py --report --quotes-only`. Add `--profile okx-paper-sdk` to check a single profile. The checker compares the requested pair, timestamp and each mapped quote field against the final HTTP response. For example, Upbit uses the last trade time and Alpaca supplies bid and ask prices and sizes. A mismatch produces a failed check. A matching response can also fail if the bid exceeds the ask, the reported trade price lies outside its range, or volume is negative. Price and volume strings retain their decimal precision for these comparisons. These checks apply to the fields the adapter receives. An SDK that has already rounded a value can lose precision before validation. The report stores metadata only. Quotes establish no access to account data or order placement.

For Alpaca, Binance, OKX and Upbit, the checker compares each candle in the HTTP response with the connector output by opening time, price and volume. It rejects missing or duplicate timestamps and changed values. When both lists are available, failure reports include `endpoint_count` and `adapter_count`. A short response with equal counts and matching values points to limited data at the endpoint. A different count requires checking the adapter.

An HTTP failure such as `http_status=502` reports only the status code. Response bodies and redirect URLs stay out of diagnostics. The diagnostic `history_count=1/3` means the venue returned one of the three requested bars. Retry when more history is available. A `history_count_mismatch` means the row counts differ or the adapter’s count fields disagree with the request or the returned rows. Check the adapter before relying on the result. Both cases omit the receipt. Use `--profile` alone to rerun that profile’s standard public checks.

In Trading status, expand **Other bar intervals** under the selected profile’s history operation. The count covers recorded checks beyond daily bars. Expand it to compare the timestamp, adapter and client version for each interval. In `connector list --evidence`, the API and the Agent, daily evidence remains in `public_read`. Each `history_periods` entry has a case-sensitive `period` and a `read` receipt, or null when no valid receipt is available. For example, `1m` is one minute and `1M` is one month. On December 16, 2026 (Singapore time), the Binance paper BTC-USDT monthly request returned only one bar. Its live read-only counterpart returned three. Neither result establishes private access.

The standalone check inspects the HTTPS GET request at the Requests or
HTTPX transport, including the host, endpoint and expected query. Requests
must have an empty body and use only the permitted HTTP headers. Each check
starts with a fresh endpoint and requires a new response. On failure, stderr
identifies the profile, operation, symbol, stage and exception type. The stages
are client setup, request, returned payload and market clock. It checks
the OKX simulation header and separates Binance Spot Test Network from
production. SDK initialization alone cannot pass a check. The requested
endpoint must return HTTP 200 and the connector must return the expected
instrument or market data. Dhan may redirect once to its matching NSE or
BSE equity file. A signed download URL stays in memory and is excluded
from the receipt. Public market data can be shared across environments.
These checks do not establish account identity or order permissions.

The mStock directory was about 30 MB in the December 2026 check. If the download exceeds the default six-second source budget, wait for the original download to finish and retry. A successful download can populate the shared gateway cache even after the caller times out. CLI shutdown may wait for that worker. A concurrent retry during refresh can still report unavailable. With caching disabled or a small entry budget, use longer limits for the specific process. These settings affect all sources in that process. The same settings can be applied when starting the API server.

```bash
VIBE_GATEWAY_SOURCE_TIMEOUT=25 VIBE_GATEWAY_REQUEST_TIMEOUT=30 vibe-trading connector lookup mstock-live-rest-readonly RELIANCE.NS
VIBE_GATEWAY_SOURCE_TIMEOUT=25 VIBE_GATEWAY_REQUEST_TIMEOUT=30 PYTHONPATH=agent python tools/check_public_broker_reads.py
```

### Read open orders and recent activity

Run `vibe-trading connector orders binance-paper-sdk --connection-id <id> --symbol BTC-USDT --include-executions` for a configured testnet connection. The Agent and MCP equivalent is `trading_orders(connection="binance-paper-sdk", connection_id="<id>", symbol="BTC-USDT", include_executions=true)`. This requests private data. Inspecting capability evidence alone sends no such request.

Binance spot requires one pair for recent fills. The pair also limits the open orders returned. Omit both the symbol and execution flag to see all open spot orders. Empty order and trade lists are independent. A missing or malformed response fails the read. A single recent page cannot establish complete account history. Other connectors may report closed orders with cumulative filled quantities instead of individual trades. Preserve that distinction when comparing a statement with a strategy.

For OKX demo, use `vibe-trading connector orders okx-paper-sdk --connection-id <id> --include-executions`
or `trading_orders(connection="okx-paper-sdk", connection_id="<id>", include_executions=true)`.
[OKX recent fills](https://www.okx.com/docs-v5/en/#order-book-trading-trade-get-transaction-details-last-3-days)
cover a rolling three-day window. Each row carries its bill ID, instrument type and
signed fee in the reported currency. Results are sorted newest first by execution
time (`time`). The separate `record_time` is the system timestamp. Both use UTC
milliseconds. The reader follows the last bill ID after a full 100-row page.
A repeated bill, a failed page or 100 consecutive full pages stops the read with
an error. Use a broker statement for older activity or a complete reconciliation.

For Upbit, use `vibe-trading connector orders upbit-live-sdk-readonly --connection-id <id> --include-executions` or `trading_orders(connection="upbit-live-sdk-readonly", connection_id="<id>", include_executions=true)`. This reads private orders for the selected pocket. Paper profiles can read the same real orders. Upbit live order placement remains disabled.

The connector pages through [waiting and reserved orders](https://docs.upbit.com/kr/reference/list-open-orders). With executions requested, it also queries [closed orders](https://docs.upbit.com/kr/reference/list-closed-orders) created in the preceding seven days. The response identifies the closed-order creation window in milliseconds. A full closed page triggers a split into shorter intervals. Malformed pages, duplicate order IDs or exhausted limits fail the inquiry. The exchange can change between pages, so use the exchange statement for reconciliation.

`execution_unit=cumulative_per_order` means one total per order with positive executed quantity. An open partial fill can appear in both lists. A cancelled order can have a positive executed quantity. Never sum repeated snapshots or use `created_at` as a fill time. For a market buy, `requested_funds` is the budget in the quote currency. `executed_funds` and `fee` are reported separately when available. Individual fills and a full trade history require separate evidence.

### Where Paper orders go

Binance spot Paper uses the Spot Test Network at `https://testnet.binance.vision`. Remove custom `testnet_host` values before connecting. After CCXT selects the environment, the adapter checks its public and private route map before any request. It restricts spot clients to spot markets and drops derivatives routes. Live spot uses `https://api.binance.com`. USD-M account observation retains its separate read-only client. Offline request construction checks destination selection without establishing that the broker accepts an order.

OKX ticker and candle requests run without account credentials even when the connection has saved keys. Account and trading clients check that the SDK sends the selected environment header to the configured HTTPS origin. The Paper flag is `1` and live is `0`. Per-call host arguments cannot redirect the client. A matching flag does not confirm the account identity or permissions.

With a Dhan profile selected, ask the Agent to run `search_symbol(query="RELIANCE.NS")` or `search_symbol(query="500325.BO")`. An exact match from the [NSE](https://api.dhan.co/v2/instrument/NSE_EQ) or [BSE](https://api.dhan.co/v2/instrument/BSE_EQ) directory includes both `security_id` and `exchange_segment`. A result from another source cannot establish the Dhan ID. Only use NSE_EQ IDs with the shared Dhan quote and history tools. Directory results do not establish whether the security is currently tradable.

For Dhan, `vibe-trading connector orders dhan-live-sdk-readonly --include-executions`
and `trading_orders(connection="dhan-live-sdk-readonly", include_executions=true)`
request the configured account’s orders and individual fills for today.
The same private reads apply to `dhan-paper-sdk`. The separate
`dhan-paper-trade` order view shows local pending receipts only.
The trade book can include partial fills on working or cancelled orders.
Use exchange segment, order ID and trade ID together to distinguish fills.
The books are requested in sequence. Refresh if the trade book reports
less executed quantity than the earlier order snapshot. A failed read
does not establish that there were no fills.

For Dhan account reads, install `python -m pip install -e ".[dhan]"` from the checkout. The adapter targets DhanHQ 2.3.0. Pass a numeric NSE equity security ID as the symbol for quote and history reads. Day positions exclude the separate holdings book. Paper reads use the configured broker account and the simulated receipts do not appear in the broker’s order book. The SDK request and response tests use local HTTP replay. Account access, data entitlements and live responses remain unverified.

The India broker history loader selects the first configured and importable adapter in the order Zerodha, Shoonya, Dhan. With Shoonya the loader downloads one public symbol directory per requested exchange per batch. It resolves the native trading symbol for daily history and the exchange token for intraday history. For example, `RELIANCE.NS` maps to `RELIANCE-EQ` for daily history. Missing or ambiguous listings produce no history. The request covers the selected dates in Asia/Kolkata, subject to broker retention and the loader’s 2,000-bar limit. The connector sorts bars before taking the latest observations. It skips all-zero intraday intervals and rejects malformed prices. It uses interval volume and never substitutes cumulative volume. See the [Shoonya history examples](https://github.com/Shoonya-Dev/ShoonyaApi-py#get_time_price_series).

When it selects Dhan it fetches the [public instrument directory](https://images.dhan.co/api-data/api-scrip-master.csv) in memory once per batch. It requires a unique equity ID on the requested exchange. For example, `RELIANCE.NS` goes to NSE and `500325.BO` goes to BSE. Missing or ambiguous matches produce no bars. Daily timestamps use the local exchange date. Current instrument mappings alone cannot establish historical symbol continuity.

Zerodha [historical candles](https://kite.trade/docs/connect/v3/historical/) use Indian local time for request boundaries. Intraday pages continue at the next second and daily pages at the next date. A malformed candle invalidates the read. The offline Kite Connect 5.2.2 transport test checks request formatting and response parsing. Account access and history entitlements remain unverified.

To retrieve today’s individual fills, run
`vibe-trading connector orders zerodha-live-sdk-readonly --include-executions`
or `vibe-trading connector orders shoonya-live-sdk-readonly --include-executions`.
The Agent accepts `trading_orders(connection="shoonya-live-sdk-readonly", include_executions=true)`
and the equivalent Zerodha profile. These requests use the configured broker account.
The read-only Paper profiles can also reach real account data.
The `*-paper-trade` order views use local receipts exclusively.

[Kite trades](https://kite.trade/docs/connect/v3/orders/#retrieving-all-trades)
and [Shoonya’s trade book](https://github.com/Shoonya-Dev/ShoonyaApi-py#get_trade_book)
can contain several fills per order, including orders still working or later
cancelled. The order book is requested first. A subsequent trade can appear
before the order status catches up. Refresh both books if the reported fills
are missing, duplicated or inconsistent with the order. Timestamps retain
the broker’s format and may lack a time zone.

For Shoonya and Zerodha use the optional extras `.[shoonya]` and `.[zerodha]`. Shoonya quote and intraday requests require exchange tokens. Daily requests use trading symbols. Shoonya reuses sessions only for the same profile, user and credential material. Shoonya requires a matching login ID and rejects redirects, HTTP errors and incomplete books. A failed book response discards the cached session. Missing net quantities invalidate the read. Unreported optional amounts appear as null, while an explicit zero remains zero. To reconcile executions every order must report a filled quantity. Zerodha positions require a net position list. Both connectors distinguish an empty list from a missing or malformed book. The account status check inspects local configuration and dependencies only. Private reads and broker permissions require separate verification. Paper orders produce local receipts. Account, position and read-only order queries can access the configured real account.

Inspect `local_orders` on the selected profile. Longbridge, Dhan, Shoonya, Zerodha and Upbit simulate Paper writes locally. The broker sandbox entries in the table describe the intended route. They do not establish that credentials or permissions work. A caller cannot change the selected SDK profile or environment through request overrides. A mismatch between the resolved environment and the selected write profile stops dispatch before the connector call.

**Incomplete stock quotes.** Longbridge stock positions require a single
positive quote for the requested listing. A failed batch supplies no prices.
A missing or duplicate quote leaves that stock unpriced while the broker’s
balance, fund NAVs and other valid quotes remain available.

When any account lacks a price for a listing, the allocation chart can still
show the priced portion. A note below the chart identifies those holdings.
The combined row carries `valuation_incomplete`. In the CSV export, an
unpriced position keeps its quantity and cost. Its `priced` flag is false
and its price, USD and CNY values and unrealized P/L are blank.
The CLI, Portfolio analysis and the Agent leave the listing’s full value, weight and
unrealized profit or loss blank. Risk X-ray excludes that listing and
normalizes weights across the remaining eligible equities. Check the
individual account rows and refresh after restoring quote access.

**Longbridge HK and SG holdings.** The connector reads the [stock book](https://open.longbridge.com/docs/api/stock_positions) and [fund book](https://open.longbridge.com/docs/api/fund_positions) separately. Both reads must succeed, including when one book is empty. A missing book or invalid account balance excludes the source. The US account API is not mapped. A fund uses its full counter ID and the broker’s dated NAV per unit. A zero NAV leaves it unpriced. The CLI, CSV, dashboard and Agent retain the valuation time separately from the snapshot time. Funds stay out of equity quote requests and equity risk analysis. The Longbridge 5.7.0 test replays synthetic HTTP responses locally and does not verify private access.

**Longbridge order history.** On the two read-only profiles, `longbridge_today`
covers open orders from [today’s orders](https://open.longbridge.com/docs/trade/order/today_orders)
and optional [individual fills](https://open.longbridge.com/docs/trade/execution/today_executions)
for the broker day. The token can select a live account even on
`longbridge-paper-sdk`. Check the account before reading. Use
`vibe-trading connector orders longbridge-live-sdk-readonly --include-executions`
or `trading_orders` with `include_executions=true`. A failed or malformed
execution response fails the requested read. Check SDK access and retry, or
omit the flag to inspect open orders alone. An empty list leaves prior days
unverified. The local simulation profile uses its own pending receipts.

**Local orders.** In connector evidence, `local_pending_orders` identifies the
Dhan, Shoonya, Zerodha and Longbridge Paper trade profiles. Run
`vibe-trading connector orders dhan-paper-trade` or use `trading_orders` on
the same profile. Each order has a unique local ID. Use `trading_cancel_order`
with that ID, profile and runtime. Receipts persist until cancelled. They
never expire automatically, match, create fills or update cash and positions.
Old receipts marked as simulated fills have no pending record. For broker
orders use the read-only profile. Upbit simulates an immediate fill or
refuses the request. Its simulator cannot cancel orders and its order
queries read the configured broker account.

**Longbridge migration.** A token alone cannot establish a sandbox account in this adapter. The old `longbridge-paper-trade` path could reach the account behind that token. It now records local pending requests only. Use `vibe-trading connector orders longbridge-paper-trade` to inspect them. There is no matching engine, expiry processing, fill, or balance adjustment. Cancellation removes only an outstanding local receipt in the same runtime. To check broker orders placed before the change, use the corresponding read-only profile or the broker directly. Local cancellation cannot cancel those orders. Use the Paper ledger for strategy simulation and settlement.

The eToro live profile no longer advertises pending close cancellation or stop edits. Existing live attempts still reach the audited refusal path. The demo profile retains both capabilities.

### Check the requested bar interval

Run `vibe-trading connector history 700.HK longbridge-live-sdk-readonly --period 4h --limit 10` with a configured read-only connection. In Agent and MCP, use `trading_history` with the same symbol, profile and period. The CLI shows the time supplied by the adapter, including numeric timestamps, and preserves a reported zero volume.

- Longbridge requires native `Min_240` for four-hour bars and `NoAdjust` for raw prices. An SDK missing either requested enum returns an error. The separate backtest loader has its own supported intervals.
- MT5 distinguishes minutes (`1m`) from months (`1M`). Unsupported periods and terminal read failures return errors. A successful read can contain zero rows.
- [eToro candle history](https://api-portal.etoro.com/api-reference/market-data/get-instrument-candle-history) supports `1m`, `5m`, `10m`, `15m`, `30m`, `1h`, `4h`, `1d` and `1w`. Monthly requests are rejected. A conflicting response interval or instrument ID invalidates the whole result. Timestamps must include an offset and be unique. The adapter checks the OHLC range and rejects negative volume. Missing volume remains unknown.

These checks cover local adapter behavior. Account data entitlements still require a successful read for that account.

## Full broker permissions

<!-- BEGIN GENERATED broker-capability-matrix -->

Declared built-in profiles, generated from `agent/src/trading/profiles.py`.
Each row keeps its own environment and permissions; a paper order capability
never grants live trading. These are declarations, not successful runtime or
broker verification. Local plugins and user connection settings are excluded.

The quote column shows the declared transport, not a verified endpoint or
pricing coverage. Order kinds (market, limit, etc.) are not declared in the
registry and are therefore not inferred here. The placement column reports
the declared mandate requirement only; it does not attest to cancellation,
flattening, copy-trading, or other runtime guard coverage. Paper placement can
use a broker sandbox or local simulation. See each profile's notes and the
[broker bring-up checklist](../CONTRIBUTING.md#broker-bring-up-checklist).

| Profile | Connector | Environment | Transport | Mode | Read capabilities | Quote path (declared) | Other capabilities | Placement requirement (declared) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `alpaca-live-sdk-readonly` | alpaca | live | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `alpaca-live-trade` | alpaca | live | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place.requires_mandate` | mandate required |
| `alpaca-paper-sdk` | alpaca | paper | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `alpaca-paper-trade` | alpaca | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | broker sandbox (declared) |
| `binance-live-sdk-readonly` | binance | live | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `binance-live-trade` | binance | live | broker_sdk | write-enabled | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place.requires_mandate` | mandate required |
| `binance-paper-sdk` | binance | paper | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `binance-paper-trade` | binance | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | broker sandbox (declared) |
| `dhan-live-sdk-readonly` | dhan | live | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `dhan-paper-sdk` | dhan | paper | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `dhan-paper-trade` | dhan | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | local simulation |
| `etoro-live-sdk-readonly` | etoro | live | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `etoro-live-trade` | etoro | live | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `copy.close`, `copy.poll`, `copy.precheck`, `copy.start`, `orders.cancel`, `orders.place.requires_mandate`, `positions.close` | mandate required |
| `etoro-paper-sdk` | etoro | paper | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `etoro-paper-trade` | etoro | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.cancel`, `orders.cancel_close`, `orders.place`, `positions.close`, `positions.edit` | broker sandbox (declared) |
| `futu-live-sdk-readonly` | futu | live | broker_sdk | read-only | `acc_cash_flow.read`, `account.read`, `capital_distribution.read`, `capital_flow.read`, `earnings_calendar.read`, `financials.read`, `history.read`, `history_deals.read`, `orders.read`, `positions.read`, `quotes.read`, `rehab.read` | broker_sdk | none declared | disabled (read-only) |
| `futu-live-trade` | futu | live | broker_sdk | write-enabled | `acc_cash_flow.read`, `account.read`, `capital_distribution.read`, `capital_flow.read`, `earnings_calendar.read`, `financials.read`, `history.read`, `history_deals.read`, `orders.read`, `positions.read`, `quotes.read`, `rehab.read` | broker_sdk | `orders.place.requires_mandate` | mandate required |
| `futu-paper-sdk` | futu | paper | broker_sdk | read-only | `acc_cash_flow.read`, `account.read`, `capital_distribution.read`, `capital_flow.read`, `earnings_calendar.read`, `financials.read`, `history.read`, `history_deals.read`, `orders.read`, `positions.read`, `quotes.read`, `rehab.read` | broker_sdk | none declared | disabled (read-only) |
| `futu-paper-trade` | futu | paper | broker_sdk | write-enabled | `acc_cash_flow.read`, `account.read`, `capital_distribution.read`, `capital_flow.read`, `earnings_calendar.read`, `financials.read`, `history.read`, `history_deals.read`, `orders.read`, `positions.read`, `quotes.read`, `rehab.read` | broker_sdk | `orders.place` | broker sandbox (declared) |
| `ibkr-live-local-readonly` | ibkr | live | local_tws | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | local_tws | none declared | disabled (read-only) |
| `ibkr-live-official-mcp-readonly` | ibkr | live | remote_mcp | read-only | `account.read`, `positions.read` | none declared | none declared | disabled (read-only) |
| `ibkr-paper-local` | ibkr | paper | local_tws | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | local_tws | none declared | disabled (read-only) |
| `kis-live-sdk-readonly` | kis | live | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `kis-paper-sdk` | kis | paper | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `kis-paper-trade` | kis | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | broker sandbox (declared) |
| `longbridge-live-sdk-readonly` | longbridge | live | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `longbridge-paper-sdk` | longbridge | paper | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `longbridge-paper-trade` | longbridge | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | local simulation |
| `mstock-live-rest-readonly` | mstock | live | broker_sdk | read-only | `instruments.search`, `positions.read` | none declared | none declared | disabled (read-only) |
| `mt5-live-sdk-readonly` | mt5 | live | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `mt5-live-trade` | mt5 | live | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place.requires_mandate` | mandate required |
| `mt5-paper-sdk` | mt5 | paper | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `mt5-paper-trade` | mt5 | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | broker sandbox (declared) |
| `okx-live-sdk-readonly` | okx | live | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `okx-live-trade` | okx | live | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place.requires_mandate` | mandate required |
| `okx-paper-sdk` | okx | paper | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `okx-paper-trade` | okx | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | broker sandbox (declared) |
| `openalgo-live-rest-readonly` | openalgo | live | broker_sdk | read-only | `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `robinhood-live-mcp` | robinhood | live | remote_mcp | write-enabled | `account.read`, `orders.read`, `positions.read`, `quotes.read` | remote_mcp | `orders.place.requires_mandate`, `runner.manage.requires_mandate` | mandate required |
| `robinhood-live-mcp-readonly` | robinhood | live | remote_mcp | read-only | `account.read`, `positions.read`, `quotes.read` | remote_mcp | none declared | disabled (read-only) |
| `scalable-live-mcp-readonly` | scalable | live | remote_mcp | read-only | `quotes.read` | remote_mcp | none declared | disabled (read-only) |
| `shoonya-live-sdk-readonly` | shoonya | live | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `shoonya-paper-sdk` | shoonya | paper | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `shoonya-paper-trade` | shoonya | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | local simulation |
| `tiger-live-sdk-readonly` | tiger | live | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `tiger-live-trade` | tiger | live | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place.requires_mandate` | mandate required |
| `tiger-paper-sdk` | tiger | paper | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `tiger-paper-trade` | tiger | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | broker sandbox (declared) |
| `toss-live-sdk-readonly` | toss | live | broker_sdk | read-only | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `trading212-live-sdk-readonly` | trading212 | live | broker_sdk | read-only | `account.read`, `instruments.read`, `order_history.read`, `orders.read`, `positions.read` | none declared | none declared | disabled (read-only) |
| `trading212-paper-sdk` | trading212 | paper | broker_sdk | read-only | `account.read`, `instruments.read`, `order_history.read`, `orders.read`, `positions.read` | none declared | none declared | disabled (read-only) |
| `upbit-live-sdk-readonly` | upbit | live | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `upbit-paper-sdk` | upbit | paper | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `upbit-paper-trade` | upbit | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | local simulation |
| `zerodha-live-sdk-readonly` | zerodha | live | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `zerodha-paper-sdk` | zerodha | paper | broker_sdk | read-only | `account.read`, `history.read`, `instruments.search`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | none declared | disabled (read-only) |
| `zerodha-paper-trade` | zerodha | paper | broker_sdk | write-enabled | `account.read`, `history.read`, `orders.read`, `positions.read`, `quotes.read` | broker_sdk | `orders.place` | local simulation |

<!-- END GENERATED broker-capability-matrix -->

### Local read-only connectors

Read-only connectors you install yourself stay outside the checkout, in `~/.vibe-trading/connectors/<name>/`: a `connector.json` manifest plus an `adapter.py` implementing `check_status` / `get_account_snapshot` / `get_positions`. A manifest declaring any write capability is rejected.

```bash
vibe-trading connector init my-broker --destination /tmp
vibe-trading connector validate /tmp/my-broker
vibe-trading connector install /tmp/my-broker
```

Their credentials go to the OS keyring (macOS Keychain, Windows Credential Manager, Linux Secret Service) with `pip install "vibe-trading-ai[keyring]"`, never into the config files. Nothing on this path can place or cancel an order.

### MetaTrader 5 (Exness and other MT5 brokers)

Connects to a **locally running MT5 terminal** through the official `MetaTrader5` package (**Windows only**):

```bash
pip install "vibe-trading-ai[mt5]"
```

Configure `~/.vibe-trading/mt5.json` (create it yourself; `chmod 600` where supported):

```json
{
  "login": 12345678,
  "password": "...",
  "server": "Exness-MT5Trial8",
  "symbol_suffix": "m",
  "max_order_volume": 1.0,
  "max_order_notional_usd": 10000
}
```

For broker-confirmed `search_symbol` results, set `terminal_path` in this file
to the selected terminal executable. Symbol search reads only `symbol_info`
and `symbols_get`, passes no login credentials, and does not read account or
position data or alter Market Watch. Without an explicit path it returns no
MT5 candidate.

If several broker aliases match, specify the exact native symbol (for example,
`EURUSDm`) or configure `symbol_suffix`; search never chooses an alias arbitrarily
or substitutes a web-search result. Backtest sandboxes receive only a validated
`terminal_path`, positive finite `timeout` and short plain-token
`symbol_suffix`, not account credentials. The backtest loader uses
`symbol_suffix` only to pick the exact match among same-base broker symbols
(for example `XAUUSDm` over `XAUUSD247m`); with no configured suffix, or no
exact match, it still refuses the ambiguous request.

Then:

```bash
vibe-trading connector use mt5-paper-sdk
vibe-trading connector check
vibe-trading connector account
vibe-trading connector quote EURUSD
vibe-trading connector history EURUSD
```

| Profile | Account | Orders |
|---------|---------|--------|
| `mt5-paper-sdk` | demo | read-only |
| `mt5-live-sdk-readonly` | real | read-only |
| `mt5-paper-trade` | demo | direct placement (connector per-order size guards apply) |
| `mt5-live-trade` | real | mandate + kill-switch gated |

MT5 Paper requires a demo account. The connector compares the terminal’s
[account information](https://www.mql5.com/en/docs/python_metatrader5/mt5accountinfo_py)
with the configured mode, login and server on each account session and again
before sending a request. Live consent binds all three. Changing servers or
logins requires a fresh mandate. Include the terminal symbol suffix in the
approved list, for example `EURUSDm` when that is the listed contract.

Portfolio uses terminal equity in the deposit currency, including zero or
negative equity. Refresh older snapshots to establish the account identity.
Account comparison divides absolute USD contract notionals by positive equity,
counting both sides of a hedge. Expand gross exposure to inspect long and
short weights. Missing contract values suppress the ratio. Currency exposure,
invested cash and spot attribution remain unavailable on these margin books.
A contract is marked unpriced for spot valuation so its notional cannot be
added to equity.

MT5 sizes orders in lots. The connector applies `max_order_volume` and
`max_order_notional_usd` in both environments. The live gate measures USD
exposure using contract specifications and refuses unpriced orders. It
counts opposing tickets separately unless the terminal confirms retail
netting. Only a market order with an explicit lot quantity can offset an
existing ticket in the exposure check. Account equity can be denominated
in another currency.

Inspect pending orders with `vibe-trading connector orders mt5-live-sdk-readonly`
or `trading_orders(connection="mt5-live-sdk-readonly")`. The selected
terminal must be configured. [MT5 order properties](https://www.mql5.com/en/docs/constants/tradingconstants/orderproperties)
supply the remaining lots (`volume_current`) and order price (`price_open`).
Both buy and sell limits reserve gross exposure separately, including in
netting accounts. The estimate (`reserved_usd`) counts only unfilled lots.
It is neither margin nor a guarantee of execution price.

For contracts quoted in USD, the larger of the current midpoint and the
limit price determines the estimate for both outstanding and proposed
limits. For USD base pairs, use the contract units directly. For crosses,
convert the base units through a direct or inverse USD pair. If the amount
is unknown, the CLI displays a dash. Unpriced orders, unsupported types
such as stops, duplicate tickets and unverifiable accounts block a new live
submission. The Runtime evidence panel describes this rule without
connecting to a terminal.

Use `trading_cancel_order` only for a [pending order](https://www.mql5.com/en/docs/python_metatrader5/mt5ordersget_py).
In both demo and live profiles, an empty or ambiguous lookup stops the
request. Cancellation never submits a deal against a position with the
same ticket. If the order filled, manage the resulting position directly
in your MT5 terminal. The internal position-close helper is demo-only.
The read-only live configuration refuses placement, cancellation and
closing before terminal initialization. The kill switch blocks new live orders while
audited cancellation stays available.

A successful removal requires [TRADE_RETCODE_DONE](https://www.mql5.com/en/docs/constants/errorswarnings/enum_trade_return_codes)
and a matching [request echo](https://www.mql5.com/en/docs/python_metatrader5/mt5ordersend_py)
for the removal action and pending ticket. A missing or inconsistent reply
returns `cancel_state=unknown` and records `order_cancel_unconfirmed` on
live profiles. Check the terminal before retrying. Connector tests use
a substitute terminal. Private reads and execution on Windows remain unverified.

The `mt5` market-data loader — the head of the forex fallback chain — shares this same `mt5.json`. With no such file it attaches read-only to the most recently used terminal that is already logged in.

---

## 🔌 eToro Public API Connector

Connects to [eToro's Public API](https://builders.etoro.com/) for demo and real accounts via API key pair (`x-api-key` + `x-user-key`). Use [separate user keys for demo and real accounts](https://api-portal.etoro.com/getting-started/authentication). The profile determines the trading path. Switching a profile does not replace the configured key.

The connection check first reads the [authenticated profile](https://api-portal.etoro.com/api-reference/identity/get-authenticated-user-profile). It checks for a positive account ID and an applicable portfolio scope for the selected environment before requesting the portfolio. A missing account response or conflicting IDs in direct positions, orders or the aggregate snapshot fail the check. A successful check does not grant order access.

Configure `~/.vibe-trading/etoro.json` (create it yourself; `chmod 600` where supported):

```json
{
  "api_key": "YOUR_PUBLIC_API_KEY",
  "user_key": "YOUR_USER_KEY",
  "profile": "paper"
}
```

Alternatively set `ETORO_API_KEY` and `ETORO_USER_KEY` in `~/.vibe-trading/.env`.

Then:

```bash
vibe-trading connector use etoro-paper-sdk
vibe-trading connector check
vibe-trading connector account
vibe-trading connector positions
vibe-trading connector quote BTC
```

| Profile | Account | Orders |
|---------|---------|--------|
| `etoro-paper-sdk` | demo | read-only |
| `etoro-live-sdk-readonly` | real | read-only |
| `etoro-paper-trade` | demo | direct placement on demo paths |
| `etoro-live-trade` | real | mandate + kill-switch gated |

Symbol lookup uses eToro's `internalSymbolFull` search (e.g. `BTC` → instrument id `100000`). Use the `etoro_search_instruments` agent tool to resolve tickers before trading.

Account, position and order reads each check the authenticated profile before requesting private data. A Portfolio refresh checks identity separately for the account and positions, even when there are no holdings. Conflicting accounts interrupt the history. After switching keys, refresh before comparing balances. Refresh also replaces older eToro valuations that predate these identity checks.

For live orders and copy increases, the identity from each positions and
balance read must match the authorized real account, even for an empty
portfolio. Account selection and the final permission check reject failed
or partial identity responses, contradictory IDs and malformed scope lists.
If a check fails, verify the selected account and key permissions. Renew
the mandate if the intended account has changed.

For Portfolio, enable cash inclusion and select a direct USD account.
The [aggregate snapshot](https://api-portal.etoro.com/api-reference/trading--real/get-aggregated-portfolio-snapshot)
supplies account equity and signed exposure by instrument. The connector
checks the account ID, direction and units against both position reads.
Account comparison shows gross and net exposure relative to equity.
Exposure does not add to the balance. Cash and per-unit prices remain
unavailable in that view. Refresh after upgrading to replace old valuations.

When an eToro or MT5 account contributes equity, Portfolio displays a dash
for total cash. The snapshot returns null for `valuation.cash_usd`. The
allocation chart uses `valuation.identified_cash_usd` for the cash subtotal
from other accounts. This subtotal cannot be used as available trading funds.

Missing position or order lists cause a read error. Explicitly empty lists
are valid. Copied portfolios, offsetting positions in the same instrument
and unmatched totals cannot establish gross exposure here and are excluded
from Portfolio. Review them in eToro. Both demo and live profiles remain
experimental. The HTTP client checks the route against the selected
environment and refuses redirects. Only GET requests can retry automatically.

For live orders and copy increases, select the real account during authorization.
The picker and dispatch gate check the [authenticated profile](https://api-portal.etoro.com/api-reference/identity/get-authenticated-user-profile)
for a positive integer `realCid`, a separate demo identity and an explicit
`etoro-public:real:write` or `etoro-public:trade.real:write` scope. A key without this evidence cannot be selected.
The current adapter cannot verify USD exposure for open positions, pending
entries or copied portfolios. Before a new order or a copy increase, both
[portfolio breakdown](https://api-portal.etoro.com/api-reference/trading--real/get-portfolio-breakdown)
reads must show explicitly empty positions, mirrors and all standard order
lists, including closing orders. Any pending or delayed lists returned must
also be empty. The [aggregate snapshot](https://api-portal.etoro.com/api-reference/trading--real/get-aggregated-portfolio-snapshot)
must identify the authorized real CID in USD and show no instrument or copy
allocations. If the reads disagree, review the broker account before retrying.
This limits subsequent orders and copy increases. Authenticated reads and
execution still need broker verification.

Use `vibe-trading connector orders etoro-paper-sdk --include-executions`
for a demo read or select `etoro-live-sdk-readonly` for an authorized real
account. The [portfolio](https://api-portal.etoro.com/api-reference/trading--demo/get-demo-portfolio-breakdown)
read lists direct orders by ID, instrument and source list. Copy portfolios
require separate reconciliation. The SDK keeps `orders` as an alias for
`open_orders` and omits raw broker rows and customer IDs.

The optional [demo](https://api-portal.etoro.com/api-reference/trading--demo/list-trading-history)
and [real](https://api-portal.etoro.com/api-reference/trading--real/list-trading-history)
history requests use the UTC date six days ago as `minDate` and request
one page of 20 closed trades. The Agent's `trading_orders` tool returns
`execution_scope=etoro_closed_trades`, `history_min_date`, `history_page_only=true`
and `history`. Individual fills and complete account returns cannot be inferred
from this preview. If history fails, retry without `--include-executions`
to read open orders alone.

The [real](https://api-portal.etoro.com/api-reference/trading--real/create-an-order)
and [demo](https://api-portal.etoro.com/api-reference/trading--demo/create-an-order)
adapters require explicit `time_in_force="ioc"` for a limit. They send
`orderType="limitIOC"` and a positive `limitRate`. A market-if-touched
order executes at the market price after its trigger, so it cannot
preserve a limit. Omit `limit_price` for a market order.
Treat a positive order ID as a submission receipt only. The connector
returns `execution_confirmed=false`. If the ID is missing, malformed or
associated with a different request, the outcome is unknown. Reconcile
the request ID with the broker before retrying.

For `etoro_close_position`, omit `units_to_close` only for a full close.
An explicit null, blank or boolean is refused. A partial close requires
a positive quantity within the current position. The service checks for
one matching position and instrument. For live accounts it rechecks write
permission and the account identity after the position lookup. A halt
does not prevent a verified close. If a mandate is on file, the account
must match it. If the close receipt is missing or contradictory, check
the position and orders in eToro before taking any further action.

For live eToro cancellations, refresh open orders and use the exact order
ID. Only a unique direct opening order in the current account is eligible.
If supplied, the symbol must resolve to the same instrument. A halt still
allows this check and cancellation. For a partial portfolio, a copy allocation
that prevents direct order verification, or an ambiguous order type, check
the order directly in eToro. A `requested` result does not confirm cancellation.
For an `unknown` result, check both orders and fills before retrying.

For a live copy reduction, close or detach, the current portfolio must
identify exactly one matching copy relationship. The service rechecks
the account and write permission before submission, including during a
halt. Use `Close` or `Detach` explicitly. A blank action is refused.
A token acknowledges submission only. When polling, check `copy_state`.
Only `succeeded` confirms success. A `completed` result alone leaves
the outcome unconfirmed. If the receipt is missing or inconsistent,
check the operation in eToro before retrying.

Safety boundary: demo and real are path-separated and key-bound (`paper_guard: path_separated_key_bound`). Live risk-increasing actions (open and copy-start/increase) require an authorized mandate, a clear halt state, and a verified USD account for copy-notional enforcement. Validated full and partial position closes, open-order cancellation, and copy close remain available when halted and are audit-logged. Cancelling a pending close or editing position stops is paper-only: the live path fails closed because those operations can increase exposure or transfer extra margin without enough API data to quantify the incremental USD risk. Copy amounts are denominated in the eToro account currency, and every copy start/adjust requires a caller-supplied 1-35 character URL-safe reference id for polling. eToro-specific write tools (`etoro_close_position`, `etoro_copy_*`, etc.) are agent tools only — not exposed via MCP or CLI. Rollback: revert the connector commit(s) or disable profiles; halt blocks new live risk-increasing actions.

### Trading connectors: fastest path

For users who cannot wait for IBKR OAuth client approval, connect to a local
TWS or IB Gateway session. Credentials stay inside IBKR's desktop app; Vibe-
Trading uses the saved gateway address, which defaults to `127.0.0.1`. The
read-only client uses positive session IDs to avoid automatic order binding.

Install the optional SDK:

```bash
pip install "vibe-trading-ai[ibkr]"
```

Open TWS paper trading or IB Gateway paper, enable API socket clients, then run:

```bash
vibe-trading connector list
vibe-trading connector use ibkr-paper-local
vibe-trading connector configure ibkr-paper-local --yes
vibe-trading connector check
vibe-trading connector account
vibe-trading connector positions
vibe-trading connector orders
vibe-trading connector quote AAPL
vibe-trading connector history AAPL --duration "30 D" --bar-size "1 day"
```

Default local ports:

| App | Paper | Live read-only |
|-----|-------|----------------|
| TWS | `7497` | `7496` |
| IB Gateway | `4002` | `4001` |

The agent exposes connector-scoped tools named `trading_connections`,
`trading_select_connection`, `trading_check`, `trading_account`,
`trading_positions`, `trading_orders`, `trading_quote`, and `trading_history`.
Live-broker raw MCP tools are not registered directly as `mcp_<broker>_*`.
For a selected local account, `vibe-trading connector orders ibkr-paper-local --connection-id <id> --include-executions`
and `trading_orders` with `include_executions=true` return recent fills.
[IBKR execution details](https://www.interactivebrokers.com/docs/tws-api/doc/order-management/execution-details)
cover the TWS Trade Log window or the current trading day on IB Gateway.
Each partial fill keeps its own ID. For corrections that share the same ID
before the final dot, the highest numeric revision returned wins. Earlier
IDs appear under `superseded_exec_ids`. A conflicting duplicate, missing fill
details or a price still under revision fails the read. Reconcile with the TWS
Trade Log and retry. No IBKR order-placement tool is registered.

### Live runner model spending

Model calls are billed even when a mandate permits only one trade or the agent
places no orders. The runner checks safety every minute, but defaults to a model
decision every **15 minutes**, at most **26 decisions / 1,000,000 reported tokens
per UTC day**. Each decision starts a fresh conversation and reconstructs broker
state under the existing mandate gate.

Configure cadence, a once-daily wall-clock time/timezone, and daily budgets in
**Runtime → Model schedule and spending limits**, or the chat runner panel.
Stop the runner before editing. The CLI uses the same authenticated API:

```bash
vibe-trading connector runner-settings --profile robinhood-live-mcp
vibe-trading connector runner-settings --profile robinhood-live-mcp --file runner-settings.json
```

The JSON accepts `interval_seconds`, optional `daily_at` (`HH:MM`) and `timezone`
(IANA, default `America/New_York`), `max_daily_turns`, `max_daily_tokens`, and
optional `max_daily_cost_usd`, `input_usd_per_million`, `output_usd_per_million`.
Both prices are required for a dollar limit. Use the highest applicable input or
cache-write price; estimates ignore cache discounts and auxiliary model calls.
Daily projections need measured usage and configured prices; unknown costs stay
unknown. The same settings are exposed by `GET` / `PUT /live/runner/settings?broker=robinhood`.

Spending history survives restarts. Limits are checked **after each provider
response**, so a response can overshoot a token or estimated-dollar budget.
Exhaustion or missing usage trips the existing kill switch and cancels the active
decision before its tool calls. Existing halt/cancel/flatten behavior applies;
inspect the broker and usage before resuming. An unfinished decision after a
crash is blocked for inspection, never silently counted as free.

### 🔐 TAP Mode — full credential isolation & human-approved writes

**Opt-in, off by default.** If the `TAP_*` variables below are unset, the
connector behaves exactly as before (direct broker SDK) — nothing changes.

[TAP](https://tap.human.tech) (Tool Authorization Protocol) is a credential
proxy: the agent never holds the raw broker API secret, and consequential writes
are gated on **human approval**. With TAP mode on, each eligible Alpaca call — order
placement, cancel, and the reads (account/positions/orders/quote/bars) — is sent
to the TAP proxy's `/forward` endpoint instead of the broker SDK; TAP injects the
real key server-side, then forwards upstream.

- The agent process holds **no Alpaca key at all** — and doesn't even need
  `alpaca-py` — because the whole egress goes through TAP. The secret is
  referenced by name (`<CREDENTIAL:alpaca.key_id>`) and TAP substitutes it.
- Configure TAP to require human approval for writes. The live connector
  requires a forwarded approval response for order and cancellation receipts.
  Each live order has a unique client order ID saved before submission.
- **Reads auto-approve.** Account/positions/orders/quote/bars are GETs that TAP
  forwards without a human step — this is credential *isolation* (no key in the
  process), not a gate, so there's ~zero added friction.
- `allowed_hosts` on the TAP credential pins where the key may be sent, so a
  tampered target is rejected (403) before injection.

**Enable it:**

1. In the TAP dashboard, create a **multi-secret** credential named `alpaca`
   holding your Alpaca key pair as fields `key_id` and `secret_key`, assigned to
   your agent, with allowed hosts `paper-api.alpaca.markets` (or the live host
   `api.alpaca.markets`) **and** `data.alpaca.markets` (the market-data host used
   by quote/bars). Use **separate TAP credentials for paper and live** (e.g.
   `alpaca-paper` / `alpaca-live`, selected via `TAP_ALPACA_CREDENTIAL`), each
   with `allowed_hosts` pinned to its own API host — TAP then structurally
   refuses to send the paper key to the live host and vice versa, keeping the
   paper/live separation crisp end to end.
2. Add to `agent/.env`:

| Variable | Required | Description |
|----------|:--------:|-------------|
| `TAP_PROXY_URL` | Yes | TAP proxy base URL (e.g. `https://proxy.tap.human.tech`) |
| `TAP_AGENT_KEY` | Yes | Your TAP agent API key (secret) |
| `TAP_ALPACA_CREDENTIAL` | No | TAP credential name for Alpaca (default `alpaca`) |
| `TAP_APPROVAL_TIMEOUT` | No | Seconds to wait for a human decision (default `300`) |

`TAP_PROXY_URL` must use `https://`. Plain `http://` is accepted only for
`localhost`, `127.0.0.1` and `[::1]`; any other value stops TAP requests instead
of falling back to the direct broker path. Set these in `~/.vibe-trading/.env`,
`agent/.env` or the process environment. TAP's own lookup skips a `.env` in the
working directory, but the app's startup loader still reads that file when
neither of the other two exists, so do not run Vibe-Trading from a folder you do
not trust.

Approve or deny writes in your TAP channel. A confirmed denial records a
rejection and releases the pending live order only after the audit is saved.
The gate checks the Alpaca credential route before reading open orders,
positions and account details, then again before submission. A detected
change stops submission. During recovery a mismatch leaves the order
unresolved. These checks cannot detect a change behind the same proxy
alias or a switch reversed entirely between checks.

The live SDK gate rejects conflicting account, profile, transport or
environment markers before submitting an order. A read-only profile can
supply a read but cannot confirm a write. Conflicting submission or
cancellation receipts leave the outcome unknown. Check the original
account’s orders and fills before retrying. Alpaca keeps the pending
action until matching evidence is available.

TAP requests never follow HTTP redirects. Configure `TAP_PROXY_URL` with
the final proxy base URL. If a redirect interrupts submission or polling,
check the original order in TAP and Alpaca before retrying.

An approval can arrive just as polling times out. The order may already be
at Alpaca. Check the original account’s orders and fills. An unsuccessful
poll, a conflicting transaction ID or an ambiguous decision leaves the
submission unconfirmed. The gate keeps the pending record for recovery.
Do not assume a timed-out cancellation stopped an order.

**Scope:** covers Alpaca **order placement, cancel, and all five reads** — the
full connector egress, so the process holds no key on any path. HMAC-signed
brokers (Binance/OKX) are follow-ups (client-side signing doesn't fit pure egress
injection). The hooks are additive — they live inside the Alpaca connector and
leave the live mandate gate unchanged.
