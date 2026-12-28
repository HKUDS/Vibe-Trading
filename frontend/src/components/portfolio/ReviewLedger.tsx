import { useTranslation } from "react-i18next";
import { list, obj, type Data, type Field } from "../projects/researchInputs";

const labels: Record<string, string> = {
  opening_cash_usd: "paper.opening",
  closing_cash_usd: "portfolio.attribution.closing_cash",
  closing_nav_usd: "casebook.ledgerNav",
  restore: "casebook.previousModel",
  changes: "casebook.deltaFields",
  input_change: "casebook.inputDelta",
  version_change: "casebook.modelDelta",
  cash_gap: "casebook.cashDifference",
  conversions: "casebook.conversion",
  blocked: "casebook.heldBack",
  fx: "casebook.quoteUnit",
  symbol: "paper.symbol",
  id: "paper.symbol",
  currency: "casebook.currency",
  source: "casebook.source",
  at: "portfolioReview.timestamp",
  as_of: "portfolioReview.timestamp",
  available_at: "casebook.available_at",
  cash: "portfolio.allocation.cash",
  price: "paper.price",
  fee: "paper.fee",
  quantity: "paper.quantity",
  reason: "portfolioReview.explanation",
  benchmark: "casebook.benchmark",
  start: "casebook.start",
  end: "casebook.end",
  side: "paper.side",
  status: "casebook.status",
  state: "casebook.status",
  stage: "casebook.stage",
  day: "paper.date",
  date: "paper.date",
  listing: "paper.symbol",
  positions: "paper.positions",
  qty: "paper.quantity",
  flow: "casebook.bookedFlow",
  suggest: "casebook.chartSuggest",
  weight: "portfolio.holdings.colWeight",
  account: "casebook.account",
  declared: "runtime.declared",
  checked: "runtime.checkedAt",
  fees: "portfolio.attribution.fees",
  rule: "casebook.rule",
  target: "thesisTrade.target",
  nav: "paper.nav",
  nav_usd: "paper.nav",
  cash_usd: "portfolio.allocation.cash",
  premium: "portfolioReview.premium",
  bid: "options.chain.bid",
  ask: "options.chain.ask",
  spread: "options.chain.spread",
  shares: "options.builder.underlyingQty",
  strike: "options.builder.strike",
  contracts: "options.builder.qty",
  multiplier: "options.builder.multiplier",
  before: "casebook.beforeValue",
  after: "casebook.afterValue",
  delta: "portfolio.rebalance.change",
  loss_reduction_ratio: "casebook.lossReduction",
  net: "portfolio.attribution.net",
  definition: "casebook.definition",
  members: "casebook.members",
  outcome: "casebook.result",
  revision: "casebook.revision",
  limits: "runtime.limits",
  fills: "thesisTrade.fills",
  timezone: "casebook.zone",
  unit: "casebook.unit",
  kind: "casebook.kind",
  periods: "casebook.periods",
  holdings: "portfolio.holdings.title",
  bars: "casebook.bars",
  low: "casebook.low",
  high: "casebook.high",
  close: "casebook.close",
  version: "portfolio.attribution.sourceVersion",
  conditions: "casebook.condition",
  orders: "paper.orders",
  drawdown: "thesisTrade.draw",
  decided: "casebook.decided",
  flags: "casebook.review",
  observed: "casebook.observed",
  violations: "casebook.constraints",
  conflicts: "casebook.gap",
  differences: "portfolio.rebalance.change",
  max_weight: "thesisTrade.cap",
  min_cash: "casebook.minimum_cash",
  fee_bps: "casebook.cost_bps",
  feeRatio: "portfolioReview.expense",
  usd: "portfolio.holdings.colValue",
  mode: "casebook.mode",
  buy: "paper.buy",
  sell: "paper.sell",
  call: "options.builder.call",
  put: "options.builder.put",
  backtest: "casebook.backtest",
  shadow: "casebook.shadow",
  paper: "casebook.paper",
  holdout: "casebook.holdout",
  filled: "portfolioReview.ordersFilled",
  exposure_usd: "portfolio.holdings.colValue",
  unknown: "casebook.unknown",
  matched: "portfolio.attribution.matched",
  unpriced: "portfolio.holdings.unpriced",
  incomplete: "casebook.incomplete",
  triggered: "casebook.triggered",
  drawdownFlag: "thesisTrade.drawdown",
  stages: "casebook.stages",
  bookLink: "casebook.book",
  session: "portfolioReview.session",
  partial: "casebook.partial",
};
const contextual: Record<string, Record<string, string>> = {
  panel: { member: "asOfMembership", exit_return: "leavingReturn", symbols: "universe", gaps: "missingInputs", missing_rate: "panelMissing", clock: "eventClock", historical: "membership", current: "biased",
    fundamental: "panelFacts", estimate: "forecastValue" },
  units: { fundamental: "panelFacts", estimate: "forecastValue" },
  formulas: { operator: "factorOp", field: "factorField", scale: "factorScalar" },
  editionAudit: { prior: "beforeValue", previous: "priorVersion", value: "afterValue" },
  relative: { basket: "replayBasket", fees_usd: "ledgerFees", flow_usd: "ledgerFlow", nav_usd: "ledgerNav",
    peer_return: "peerTotal", market_model: "realizedFactors", sector_tags: "peerGroups", beta: "beta", sector: "asOfSector",
    variance_share: "varianceShare", specific_share: "residualRisk", effect: "returnEffect", factor: "factorTag",
    realized_daily_risk: "activeDailyRisk", benchmark_gap: "peerGap", specific: "factorRemainder",
    long_symbol: "longLeg", short_symbol: "shortLeg",
  },
  reaction: {
    clock: "eventClock", frequency: "barFrequency", samples: "eventSamples", distribution: "eventDistribution",
    overlap: "overlapDays", partial: "duringSession", entry: "firstEntry", car: "eventCar", abnormal: "abnormalReturns",
    caar: "eventCaar", p_value: "eventP", daily: "dailyBars", intraday: "intradayBars", reaction: "responseBar",
  },
  recall: {
    samples: "judgments", failures: "failedJudgments", historical_only: "pastContext", claim: "pastClaim",
    matched: "termFound", idea: "claimOwner",
  },
  impact: { matched: "triggeredCheck", claim: "pastClaim", idea: "claimOwner" },
  theme: {
    day: "rosterEffectiveDay", member: "asOfMembership", incomplete: "screenIncomplete",
    values: "screenValues", missing: "screenMissing", failed: "screenFailed",
    included: "screenIn", excluded: "screenOut", removed: "screenRemoved",
  },
  inverse: {
    driver: "solveFor", low: "searchMin", high: "searchMax", error: "priceResidual",
    value: "solutionRate", solved: "priceMatched", no_bracket: "noBracket", multiple: "severalSolutions",
    gaps: "excludedPoints",
  },
  candidateLots: {
    gaps: "missingInputs", ideal: "idealShares", quantity: "roundedShares", amount_usd: "orderNotional",
    shortfall: "unallocated", remaining: "cashLeft", lot: "sharesPerLot",
  },
  news: { observed: "observedEdition" },
  capCheck: { unknown: "unreportedWeight" },
  sheetImport: { forecast: "sheetForecast", actual: "sheetActual", mappings: "mappedCells",
    sheet: "workbookTab", roll: "sheetForecast" },
  roll: { confirm_scope: "confirmScope", cells: "forecastCells", scope: "actual_scope" },
  sleeves: {
    valid_until: "termEnd", conflicts: "targetConflict", expired: "versionExpired",
    absolute: "budgetAbsolute", increment: "budgetDelta", revoked: "budgetRevoked", unused: "budgetUnused",
  },
  factorCoverage: {
    roster_day: "rosterEffectiveDay", known_on: "rosterKnownOn", known_at: "rosterKnownAt",
    members: "signalMembers", missing: "missingPrices", unavailable: "missingFactorInputs",
    unknown_membership: "unknownMembership", coverage: "priceCoverage",
  },
  factorSearch: {
    total_return: "devReturn", turnover: "devTurnover",
    score: "scoreDelta", training_through: "devTrain", validation_start: "devStart", validation_end: "devEnd",
    scale: "factorScalar", field: "factorField", operator: "factorOp", holdout_start: "factorTestStart",
    selected: "factorChosen", context: "factorContext", rank_correlation: "rankAssociation",
    budget_exhausted: "factorBudgetStop", spec: "formula",
  },
  panelPaper: {
    previous: "prevReplay", settled: "paperDone", historical_replay: "probeReplay", compared: "comparedDays",
    trial: "panelTrial", through: "basketThrough", replay: "probeReplay", bind: "paperBind",
    advance: "paperAdvance", probe_panel: "probeCalendar",
  },
  batch: {
    failures: "failedCells",
    fee_multiplier: "costMultiple",
    worst: "worstCell",
    no_trades: "noFills",
    measured: "measuredCell",
    historical_membership_required: "historicalListNeeded",
    us_daily_required: "needDailyUS",
    outside_strategy_universe: "outsideUniverse",
    "select one US daily listing and historical membership": "checkEligibility",
  },
  rule: {
    event_mode: "eventHandling",
    pulse: "pulseEvent",
    state: "stateEvent",
    parts: "inputParts",
    exclude: "omitMissing",
    pause: "pauseMissing",
    missing: "onMissing",
    consecutive: "sessionStreak",
    within: "alertWindow",
    below: "closeUnder",
    freshness: "quoteHours",
    require_held: "needsPosition",
    closes: "priceSeries",
  },
  sequence: {
    streak: "sessionStreak",
    waiting: "watching",
    held: "needsPosition",
    hit: "matched",
    unknown: "missing",
    tickets: "inboxItems",
  },
  workflow: {
    summary: "flowHash",
    stages: "runStages",
    desk_version: "revision",
    prior: "priorSource",
    changed: "stepChanges",
    verified: "option_verified",
    needs_review: "docReview",
    tickets: "inboxItems",
  },
  feed: {
    directory: "projectImports", metrics: "metric", through: "dataCutoff",
    freshness: "quoteTTL", history: "historyRef",
    fundamental: "panelFacts",
    estimate: "forecastValue",
    pre_estimate: "beforeRelease",
    cursor: "dataCutoff",
    hold: "keepPositions",
    changed: "deltaFields",
    gaps: "missingInputs",
  },
  feature: {
    feature: "modelFeature",
    scale: "featureStd",
    mean: "featureMean",
    coefficient: "featureCoeff",
    input: "featureValue",
    contribution: "featureEffect",
  },
  branch: {
    path: "replaySide",
    selection: "selectDiff",
    sizing: "sizeDiff",
    exit: "exitDiff",
    funding: "fundingDiff",
    execution: "fillDiff",
    aligned: "alignedTrade",
    unknown: "unknownTest",
    hold: "holdSessions",
    weight: "singleWeight",
    stop: "stopPrice",
    control: "asRecorded",
    scenario: "localScenario",
    unit_gap: "unitDifference",
    position_match: "stillMatches",
    cash_gap: "cashDifference",
  },
  inquiry: {
    period: "period_end",
    issue: "missingInputs",
    pending: "pending",
    reconstruction: "reconstruction",
    gaps: "missingInputs",
    prior_mean: "priorMean",
    mean: "meanValue",
    missing: "docMissing",
    claim: "forecastA",
    alternative: "forecastB",
    material: "needSource",
    tolerance: "testWidth",
    scope: "expandScope",
    statement: "pinDependency",
    case_ref: "thesis",
    plan: "openPlan",
    rationale: "reason",
    preservedStatus: "unchangedFact",
    reviewStatus: "correctionReview",
    unknownStatus: "unknownTest",
    claimResult: "matchedClaim",
    alternativeResult: "matchedRival",
    neitherResult: "unmatchedTest",
    unknownResult: "unknownTest",
    prior_samples: "priorCount",
    distance: "separation",
    repeated: "testedBefore",
    review: "review",
  },
  joint: {
    equity: "jointStocks", equity_fx_included: "jointStocksFx", options: "jointOptions",
    margin: "modeledOptionMargin", worthless: "expiredWorthless",
  },
  options: {
    worthless: "expiredWorthless", unverified_contract: "contractNotVerified", option_margin: "modeledOptionMargin",
  },
  capabilities: {
    broker: "accountProvider", profile: "accountProfileName", environment: "accountEnvironment",
    read_origin: "accountReadSource", observed: "observedRights", limit: "dailyTrades", used: "usedTrades",
    remaining: "remainingTrades", utc_day: "quotaDate", unverified: "accessUnverified",
    local_paper: "localLedger", paper: "paperEnv",
  },
  pointPanel: {
    delist: "historyDelisted", reference_source: "source", last_day: "lastQuoteDay", last_close: "lastQuote",
    cash: "cashTerms", execution: "fillDiff",
    member: "asOfMembership", estimate: "asOfEstimate", exit_return: "leavingReturn",
    fundamental: "announcedValue", gaps: "missingMetrics", sector: "asOfSector",
  },
  simulation: {
    ambiguous_bar: "ambiguousSequence", incomplete_detail: "barMismatch",
    single: "oneBuy",
    bought: "unitsBought",
    sold: "unitsSold",
    trigger: "protectTrigger",
    trigger_at: "protectTime",
    detail_source: "detailFeed",
    stop: "stopPrice",
    take: "takePrice",
  },
  ownership: {
    sec_accession: "secNumber", replaces: "priorSec", accession: "secNumber", buys: "insiderBought", sells: "insiderSold",
    eligible: "activeEdition", kind: "secInstrument", code: "secCode", owners: "secOwner", action: "tradeAction",
    recorded: "secRecorded", nonDerivative: "ordinarySecurity", derivative: "derivativeSecurity", grant: "secGrant",
    gift: "secGift", withholding: "secWithholding", exercise: "secExercise",
  },
  rolling: {
    scope: "rollingScope", tickets: "rollingTasks", local_paper: "localLedger", historical_replay: "probeReplay",
    expired: "versionExpired", failed: "retrainFailed", missing_training_data: "shortLabels", finished: "dueTrain",
    completed: "trainedAt", available_samples: "matureCount", required_samples: "needCount", rechecked: "verifiedVersion",
    allowed: "pauseAllowed", target: "targetWeight", reasons: "remainingPause", paper: "paperOnly", trained: "refitted",
    backfill: "backfilled", shift: "maxShift", drift: "featureDrift",
  },
  relations: { issue: "missingInputs", unknown_validity: "noTerm", active: "inForce" },
  active_risk: { sectors: "sectorMap", sector_weights: "sectorMix", sector_cap: "sectorLimit", tracking_cap: "trackingLimit" },
  sectorRecord: { weights: "sectorMix", cash: "fundCash", unknown: "unclassified", kind: "secInstrument",
    equity: "ordinarySecurity", equity_etf: "stockETF" },
  recoverTrial: {
    export: "exportTrial",
    inspect: "inspectTrial",
    ready: "trialReady",
    matched: "trialMatch",
    missing: "trialMissing",
    different: "trialDiff",
  },
  annotation: {
    suggest: "chartSuggest",
    point: "chartPoint",
    hits: "chartHits",
    threshold: "chartThreshold",
    text: "annotation",
    at: "chartPoint",
    action: "status",
  },
  watch: { paper: "paperPin" },
  events: { pay: "paymentDate", ex: "exDividend" },
  preflight: { last: "lastBacktest", fields: "fieldList" },
  pauseOutcome: { allowed: "pauseAllowed", reasons: "remainingPause" },
  pauseWeight: { allowed: "pauseAllowed", reasons: "remainingPause", target: "targetWeight", current: "weight" },
  stream: { previous: "priorTranscript" },
  passages: {
    replaces: "priorSegment", occurred_date: "spokenDate", published_date: "releaseCalendar",
    verified: "option_verified",
    occurred: "callTime",
    time_issue: "clockGap",
    partial: "draftText",
    final: "finalText",
    correction: "correctionText",
  },
  receipts: { receipt: "receiptKey" },
  pause: {
    losses: "pauseLosses",
    cooldown: "pausePeriods",
    allowed: "pauseAllowed",
    target: "targetWeight",
  },
  attributionReview: {
    through: "basketThrough",
    original: "asRecorded",
    manual: "posthocWeight",
    hold: "keepPositions",
    sizing: "sizeDiff",
    timing: "timingDiff",
    execution: "fillDiff",
    scenario_version: "flowHash",
    matched: "controlMatch",
    count: "comparedDays",
    target: "targetWeight",
    proposed: "targetWeight",
    expected: "asRecorded",
    actual: "posthocWeight",
    gaps: "missingInputs",
  },
  basket: {
    idea: "claimOwner",
    dividend: "basketPaidToday", paid_usd: "receivedAmount", receivable_usd: "receivable", remaining_receivable_usd: "receivable",
    sources: "sleeveSplits",
    requested: "sleeveRequests", net: "netShares", filled: "marketShares", allocation: "sleeveSplits",
    internal: "crossShares", external: "marketShares", remaining: "unfilledShares",
    rounding: "roundingCash", consideration: "bookedCash",
    participation: "volumeCap",
    scope: "accountScope",
    compare: "basketCompare",
    margin: "basketMargin",
    through: "basketThrough",
    lag: "basketLag",
    basket: "replayBasket",
  },
  history: {
    security: "historyIdentity", cost_basis: "historyBasis", basis: "historyBasis",
    listings: "historyListing", actions: "historyEvent", event: "historyEvent", action: "historyEvent",
    rename: "historyRenamed", exchange: "historyExchange", spinoff: "historySplitOff",
    delist: "historyDelisted", after: "historyAfter", before: "historyBefore", through: "historyUntil",
    timestamp: "historyUntil",
  },
  execution: { reference: "independentReplay", restart_from: "restartPrefix", decisions: "dailyDecisions", basket: "replayBasket", through: "basketThrough" },
  journal: {
    exit_effect: "exitDiffUsd", exit_day: "scheduledExit", frozen_at: "freezeExit", entry_day: "entryOpen", sessions: "holdSessions",
    planned_exit_day: "scheduledExit", actual_exit_on: "replayExit", fee_schedule: "ledgerFees", no_rule: "noExitRule", basket: "replayBasket" },
  flows: {
    quantity: "flowQuantity", amount_usd: "plannedUsd", actual_usd: "paidUsd", actual_day: "actualOn",
    listings: "flowAssets",
    trades: "flowTrades",
    entries: "flowLinked",
    holdings: "flowBalance",
    flow_basis: "flowBasis",
    quote_basis: "flowAssumption",
    constant_snapshot: "flowFrozen",
    planned_projection: "flowForecast",
    pending_withdrawal: "flowOutstanding",
    once: "oneTime",
    staged: "inStages",
    receipt: "receiptKey",
    due: "settlementDay",
    fee: "currentFee",
    fees: "totalFees",
  },
  transfers: {
    received: "receivedQty",
    partial: "transferPartial",
    origin: "account",
    statements: "statementRows",
  },
  income: {
    account: "incomeAccount", id: "flowRef", horizon: "incomeDays", scope_note: "incomeScope",
    event: "incomeEvent", events: "incomeEvents", receipts: "incomeReceipts", kind: "incomeKind",
    eligible: "incomeUnits", unit_amount: "unitIncome", amount_usd: "incomeChange", at: "paidDate",
    planned: "payState",
    settled: "cashReceived",
    receipt: "receiptKey",
    ex: "exDividend",
    through: "cashEnd",
    periods: "cashPeriods",
    captured: "snapshotDay",
    received: "receivedAmount",
    pay: "paymentDate",
    late: "docLate",
    payment_date: "paymentDate",
    before_pay_date: "earlyCredit",
  },
  futures: {
    action: "tradeAction",
    pnl: "netPnl",
    quantity: "futLots",
    margin: "futCollateral",
    continuous: "futProduct",
    stale_seconds: "futAge",
    spread: "futSpread",
    open: "openPosition",
    close: "closePosition",
    target: "futLots",
  },
  legs: { quantity: "legQuantity" },
  package: {
    missing: "missingLegs", paid: "packagePaid", unhedged: "openLegs", seconds: "exposureTime",
    missing_or_limit: "missingOrLimit", net_limit: "netDebitLimit",
    quantity: "legQuantity",
    filled: "packageFilled",
    stock_sell: "sellShares",
  },
};
export function useLabels(scope = "") {
  const { t, i18n } = useTranslation();
  return (name: string): string => {
    if (scope === "divergence" || scope === "execution") {
      const field = ({
        gross: "casebook.tradeCashBeforeFees", inputs: "casebook.inputHash", limits: "casebook.riskState",
        fills: "paper.fills", residual: "paper.residual", decision: "casebook.modelDecision", gaps: "casebook.missingInputs",
        key: "casebook.executionKey", differences: "casebook.executionFields", stage: "projects.stage",
        quantity: "portfolio.attribution.qty", fill: "projects.paperChanges.fills", filled: "casebook.filled",
        signal: "projects.col_signal", order: "projects.paperChanges.orders",
      } as Record<string, string>)[name];
      if (field) return String(t(field, { defaultValue: name }));
    }
    if (name === "expiry") return String(t("runtime.expiry"));
    if (scope === "options" && name === "case") return String(t("researchLab.scenario"));
    if (scope === "attributionReview" && name === "residual") return String(t("paper.residual"));
    if (scope === "formulas" && name === "scale") return String(t("casebook.factorScalar"));
    if (scope === "batch" && name === "failed") return String(t("researchLab.failed"));
    if (name === "contract") return String(t("casebook.futContract"));
    if (["rolling", "sequence", "workflow", "feed"].includes(scope) && name === "pause") return String(t("automation.pause"));
    if (name === "paper_account") return String(t("casebook.paperBook"));
    if (name === "holdings_as_of") return String(t("casebook.as_of"));
    if (scope === "annotation") {
      const field = (
        {
          equity: "alphaRun.equity",
          save: "projects.save",
          pause: "automation.pause",
          raw: "thesisTrade.raw",
          adjustment: "portfolioReview.adjustment",
        } as Record<string, string>
      )[name];
      if (field) return String(t(field, { defaultValue: name }));
    }
    const key = contextual[scope]?.[name];
    if (key) return String(t("casebook." + key, { defaultValue: name }));
    const path =
      labels[name] ?? (i18n.exists?.("portfolioReview." + name) ? "portfolioReview." : "casebook.") + name;
    return String(t(path, { defaultValue: name.replace(/_/g, " ") }));
  };
}
export const pctKeys = new Set(
  "loss_reduction_ratio weight share contribution cap allocation active_return selection portfolio_return interaction volatility basket coverage cash_weight feeRatio target current turnover deviation tracking_difference tracking_error spread premium nav_return market_return benchmark_return total_return drawdown shock".split(
    " ",
  ),
);
export function useFormat(scope = "") {
  const { i18n, t } = useTranslation();
  const name = useLabels(scope);
  return function format(k: string, value: Field | undefined): string {
    if (value == null || value === "") return "—";
    if (Array.isArray(value)) return value.map((v) => format(k, v)).join(" · ") || "—";
    if (scope === "theme" && (k === "missing" || k === "failed") && value === "member") return name("member");
    if (scope === "panel" && k === "missing_rate" && typeof value === "object")
      return Object.entries(value).map(([metric, v]) =>
        name(metric) + " " + (typeof v === "number" ? format("weight", v) : "—")).join(" · ") || "—";
    if (scope === "pointPanel" && k === "execution" && value === "requires_native_action_replay") return name("actionPrereq");
    if (scope === "pointPanel" && k === "status" && typeof value === "string") return name(value);
    if (scope === "relative" && k === "factor" && value === "benchmark") return name("benchmark");
    if (typeof value === "object" && k === "reasons" && scope.startsWith("pause"))
      return Object.entries(value).map(([field, v]) => name(field === "losses" ? "lossTrigger" : field) + " " +
        format("count", v)).join(" · ") || "—";
    if (typeof value === "object")
      return (
        Object.entries(value)
          .map(([field, v]) =>
            name(scope === "flows" && k === "entries" && field === "id" ? "flowRef" : field) + " " + format(field, v))
          .join(" · ") || "—"
      );
    if (typeof value === "boolean") return t(value ? "casebook.option_yes" : "casebook.option_no");
    if (scope === "capabilities" && ((k === "broker" && value === "local_paper") ||
        (k === "environment" && value === "paper"))) return name(value);
    if (scope === "reaction" && ["clock", "frequency"].includes(k) && typeof value === "string") return name(value);
    if (scope === "sleeves" && k === "mode" && typeof value === "string") return name(value);
    if (scope === "history" && k === "event" && typeof value === "string") return name(value);
    if (scope === "journal" && k === "source" && value === "project_basket") return name("basket");
    if (scope === "journal" && k === "fee_residual" && typeof value === "number" && Math.abs(value) < 1e-10)
      return "0";
    if (scope === "inverse" && k === "driver" && typeof value === "string") return name(value);
    if (scope === "inverse" && k === "error" && typeof value === "number" && value && Math.abs(value) < 0.00001)
      return value.toExponential(3);
    if (typeof value === "number")
      return new Intl.NumberFormat(i18n.language, {
        style: (scope === "inverse" && ["low", "high", "value", "gaps"].includes(k)) ||
          (scope === "basket" && k === "participation") || (scope === "pointPanel" && k === "exit_return") ||
          (scope === "reaction" && ["car", "abnormal", "distribution", "caar"].includes(k)) ||
          (scope === "capCheck" && k === "unknown") ||
          (scope === "relative" && ["ledger_residual", "peer_return", "benchmark_gap", "variance_share", "effect",
            "specific_share", "specific", "realized_daily_risk"].includes(k)) || (scope === "sleeves" && k === "unused") || (scope === "factorSearch" && k === "score") ||
          (!["futures", "feature"].includes(scope) && pctKeys.has(k)) ||
          (scope === "attributionReview" && ["originalTarget", "proposed"].includes(k)) ? "percent" : "decimal",
        maximumFractionDigits:
          scope === "plan" && ["stress", "delta", "loss_reduction_ratio"].includes(k) ? 2 : 5,
      }).format(value);
    if (scope === "divergence" && (k === "changes" || k === "gaps" || (k === "limits" && value === "decision")))
      return name(value);
    if (scope === "relative" && ["corporate_action_coverage_not_established",
      "residual_includes_trading_costs_income_and_unexplained_timing", "not_sector_or_factor_attribution",
      "benchmark_constituents_not_looked_through", "CASH_AND_RIGHTS", "basket"].includes(value)) return name(value);
    if (scope === "execution" && k === "differences") return name(value);
    if (scope === "plan" && k === "violations") {
      const issue = /^([^ ]+) (target_gap|undisclosed|cap_exceeded)$/.exec(value);
      if (issue) return issue[1] + " · " + name(issue[2]);
    }
    if (scope === "flows" && ["flow_basis", "quote_basis"].includes(k))
      return name(value === "receipt" ? "flowSettled" : value);
    if (scope === "sheetImport" && (k === "status" || k === "unit")) return name(value);
    if (scope === "rolling" && k === "scope") return name(value);
    if (scope === "basket" && value === "paused") return name(value);
    if (k === "gaps" && (value === "short_stock" || value.endsWith(" short_stock")))
      return value.replace(/short_stock$/, t("casebook.deliveryShort"));
    if ((scope === "ownership" && k === "kind") || (scope === "relations" && k === "issue") ||
        (scope === "sectorRecord" && k === "kind") || (scope === "rolling" && k === "reason") ||
        (["guidance", "consensus"].includes(scope) && k === "actual_issue")) return name(value);
    if (scope === "consensus" && k === "reason") return name(value);
    if (scope === "passages" && ["time_issue", "reader_check", "role"].includes(k)) return name(value);
    if (scope === "inquiry" && ["issue", "gaps"].includes(k)) return name(value);
    if (scope === "panelPaper" && k === "scope") return name(value);
    if ((scope === "pointPanel" || scope === "feed") && k === "gaps") return name(value);
    if (scope === "simulation" && ["trigger", "gap"].includes(k)) return name(value);
    if (scope === "annotation" && k === "adjustment") return name(value);
    if (value === "undisclosed" && ["reason", "issue", "violations"].includes(k))
      return t("portfolioReview.undisclosed");
    if (k === "reason" && value === "sector coverage incomplete; keep cash or unknown residual explicit, never normalize")
      return name("unpricedSector");
    if (scope === "quotes") {
      if (k === "unit" && value === "share") return name("quoteUnitShare");
      if (k === "adjustment" && value === "raw") return t("thesisTrade.raw");
      if ((k === "session" && value === "close") || k === "conflicts") return name(value);
    }
    if (k === "scope" && value === "local_panel") return name(value);
    if (k === "plan" && value === "target") return t("thesisTrade.target");
    if (k === "plan" && value === "alternative") return t("casebook.altPlan");
    if (k === "origin" && scope === "transfers") return value;
    return [
      "status",
      "plan",
      "reason",
      "state",
      "outcome",
      "action",
      "stage",
      "next",
      "side",
      "origin",
      "delivery",
      "violations",
      "recovery",
    ].includes(k)
      ? name(value)
      : value;
  };
}
function panelCitation(value: string) {
  const [href] = value.split(/\s+/);
  const filing = /^https:\/\/www\.sec\.gov\/Archives\/edgar\/data\/\d+\/\d{18}\/[\w.-]+\.html?$/i;
  const notice = /^https:\/\/(?:www\.)?nasdaqtrader\.com\/TraderNews\.aspx\?id=ECA\d{4}-\d+$/i;
  if (!filing.test(href) && !notice.test(href)) return value;
  return <><a href={href} target="_blank" rel="noopener noreferrer" className="underline">{href}</a>
    {value.slice(href.length)}</>;
}

export function Ledger({ rows, columns, scope = "", panelSources = false }: {
  rows: Data[]; columns: string; scope?: string; panelSources?: boolean;
}) {
  const keys = columns.split(" ").filter((k) => rows.some((r) => k in r));
  const name = useLabels(scope),
    format = useFormat(scope);
  if (!rows.length) return null;
  return (
    <div className="max-h-[30rem] overflow-auto">
      <table className="w-full min-w-max text-start text-sm tabular-nums">
        <thead className="sticky top-0 bg-muted">
          <tr>
            {keys.map((k) => (
              <th key={k} className="px-3 py-2 text-start font-medium">
                {name(
                  k === "plan"
                    ? "scenario"
                    : !["pause", "pauseWeight", "rolling"].includes(scope) && (k === "target" || k === "current") && rows.some((r) => "allowed" in r)
                      ? k + "_qty"
                      : k,
                )}
                {["usd", "exposure_usd"].includes(k) ? " (USD)" : ""}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b last:border-none">
              {keys.map((k) => (
                <td
                  key={k}
                  className={
                    "max-w-64 px-3 py-2 align-top [overflow-wrap:anywhere] " +
                    ((k === "reason" ||
                      k === "violations" ||
                      k === "gaps" ||
                      (k === "state" && r[k] !== "matched")) &&
                    format(k, r[k]) !== "—"
                      ? "text-warning"
                      : "")
                  }
                >
                  <bdi title={k === "price" && r.display_price != null ? String(r.price) : undefined}>
                    {panelSources && k === "source" && typeof r[k] === "string" ? panelCitation(String(r[k])) : format(
                      ["pauseWeight", "rolling"].includes(scope) && k === "allowed" ? "weight" : !["pauseWeight", "rolling"].includes(scope) && (k === "target" || k === "current") && ("allowed" in r || "available" in r)
                        ? "quantity"
                        : k,
                      k === "price" ? (r.display_price ?? r.price) : r[k],
                    )}
                  </bdi>
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Results({
  tab,
  report,
  apply,
  stageBudget,
  relative,
}: {
  tab: string;
  report: Data;
  apply: (r: Data) => void;
  stageBudget: (r: Data) => void;
  relative: (r: Data) => void;
}) {
  const { t } = useTranslation();
  const label = useLabels(tab),
    fmt = useFormat(tab);
  const data = obj(report[tab === "plan" ? "allocation" : tab]);
  const rows = list(data.rows);
  const intro = (text: string) => <p className="text-sm text-muted-foreground">{text}</p>;
  const items = (fields: string, record = data) => (
    <div className="flex flex-wrap gap-x-6 gap-y-2">
      {fields.split(" ").map((k) => (
        <div className="min-w-0" key={k}>
          <div className="text-xs text-muted-foreground">{label(k)}</div>
          <bdi className="break-words font-medium tabular-nums">{fmt(k, record[k])}</bdi>
        </div>
      ))}
    </div>
  );
  const project = (idea: Field, revision?: Field) =>
    "/projects/" +
    encodeURIComponent(String(data.project)) +
    "?idea=" +
    encodeURIComponent(String(idea)) +
    (revision ? "&trial=" + encodeURIComponent(String(revision)) : "");
  const basketSource = () => {
    const evidence = obj(data.basket_evidence);
    if (!evidence.project || !evidence.basket) return null;
    const { idea, revision } = obj(evidence.basket);
    const refs = [revision, evidence.panel, ...(Array.isArray(evidence.rules) ? evidence.rules : [])];
    const names = ["basket", "panel", ...refs.slice(2).map(() => "rule")];
    for (const [kind, source] of [["independentReplay", evidence.reference],
      ["restartPrefix", obj(evidence.restart_check).prefix]] as const) {
      if (obj(source).revision) {
        refs.push(obj(source).revision);
        names.push(kind);
      }
    }
    return (
      <div className="space-y-2">
        {intro(t("casebook.basketEvidence"))}
        {items("account start end original_orders original_fills", evidence)}
        {!!evidence.first_capacity_gap && <>
          {intro(label("volumeBasis"))}
          <Ledger scope="basket" rows={[obj(evidence.first_capacity_gap)]}
            columns="day symbol requested filled remaining volume participation fee" />
        </>}
        {!!evidence.independent && <>
          {intro(label("independentReplay"))}
          {items("account status first", obj(evidence.independent))}
          <details>
            <summary>{label("decisions")}</summary>
            <Ledger rows={list(evidence.decisions)} columns="day changes gaps cash_gap orders" scope="divergence" />
          </details>
        </>}
        {!!evidence.restart_check && <>
          {intro(label("restartPrefix"))}
          {items("status through positions", obj(evidence.restart_check))}
          <Ledger rows={[{...obj(evidence.restart_check), original_orders: obj(evidence.restart_check).orders_preserved,
            original_fills: obj(evidence.restart_check).fills_preserved}]} columns="before after original_orders original_fills" />
        </>}
        <div className="flex flex-wrap gap-2">
          {refs.map((pin, index) => (
            <a className="break-all underline" key={index} href={"/projects/" +
              encodeURIComponent(String(evidence.project)) + "?" +
              new URLSearchParams({ idea: String(idea), revision: String(pin) })}>
              {label(names[index])} · {String(pin)} ↗
            </a>
          ))}
        </div>
      </div>
    );
  };
  const out = () => {
    switch (tab) {
      case "book":
        return (
          <>
            {items("coverage covered_usd cash_usd nav_usd")}
            {typeof data.coverage === "number" && (
              <div className="flex h-3 overflow-hidden rounded-sm bg-muted" aria-hidden>
                <div className="bg-primary" style={{ width: 100 * data.coverage + "%" }} />
                <div className="bg-primary/30" style={{ width: Number(data.cash_weight) * 100 + "%" }} />
              </div>
            )}
            {intro(label("basis"))}
            {!!list(data.issues).length && <p className="text-warning">{fmt("issues", data.issues)}</p>}
            <Ledger rows={rows} columns="id usd weight basket exposure_usd reason source at" />
            <h4 className="font-medium">{label("lookthrough")}</h4>
            <Ledger
              rows={list(data.lookthrough).map((r) => ({
                ...r,
                contributions: list(r.contributions)
                  .map((c) =>
                    [c.fund ?? label("direct"), c.as_of, fmt("weight", c.weight)].filter(Boolean).join(" "),
                  )
                  .join(" + "),
              }))}
              columns="id usd weight contributions"
            />
            <Ledger rows={list(data.residual)} columns="fund id usd reason source as_of available_at" />
          </>
        );
      case "relative":
        return (
          <>
            {items("scope source start end currency benchmark uncovered")}
            {items("portfolio_return benchmark_return active_return")}
            {!!data.peer_view && <h4>{label("nameBridge")}</h4>}
            {items("allocation selection interaction")}
            {data.scope === "basket" && <>
              <a className="break-all underline" href={"/projects/" + encodeURIComponent(String(data.project)) + "?" +
                new URLSearchParams({idea: String(obj(data.basket).idea), revision: String(obj(data.basket).revision)})}>
                {label("basket")} · {String(obj(data.basket).revision)} ↗
              </a>
              {items("account version benchmark_source ledger_residual fees_usd")}
            </>}
            <Ledger scope="relative" rows={data.peer_view ? list(data.sectors).map(row => ({ ...row, symbol: row.sector })) : list(data.sectors)}
              columns={data.peer_view ? "symbol allocation selection interaction" : "sector allocation selection interaction"} />
            {!!data.peer_view && (
              <details open>
                <summary>{label("peerGroups")}</summary>
                {items("peer_return allocation selection interaction benchmark_gap ledger_residual active_return", obj(data.peer_view))}
                <Ledger scope="relative" rows={list(obj(data.peer_view).sectors)}
                  columns="sector allocation selection interaction" />
                <Ledger scope="relative" rows={list(obj(data.peer_view).classifications)}
                  columns="symbol sector as_of source" />
              </details>
            )}
            {!!data.realized_view && (
              <details open>
                <summary>{label("realizedFactors")}</summary>
                {items("realized_daily_risk specific specific_share active_return", obj(data.realized_view))}
                <Ledger scope="relative" rows={list(obj(data.realized_view).factors)}
                  columns="factor beta effect variance_share" />
                <Ledger scope="relative" rows={list(obj(data.realized_view).spreads)}
                  columns="name long_symbol short_symbol source" />
              </details>
            )}
            <Ledger
              rows={rows}
              scope="relative" columns="start end portfolio_return benchmark_return active_return allocation selection interaction ledger_residual fees_usd flow_usd nav_usd"
            />
            {Boolean(data.factors) && (
              <details open>
                <summary>{t("casebook.factors")}</summary>
                {items("factors risk volatility specific")}
              </details>
            )}
            {Boolean(data.bridge) && (
              <details>
                <summary>{label("source")}</summary>
                {items("fees cash_flow asset_flow fx_effect dividends price", obj(data.bridge))}
                <Ledger
                  rows={list(obj(data.bridge).curve)}
                  columns="date opening nav fees flow net fx_effect"
                />
              </details>
            )}
            {Boolean(data.corporate_detail) && (
              <Ledger rows={list(data.corporate_detail)} columns="day symbol event cash pay_date" />
            )}
          </>
        );
      case "history":
        return (
          <>
            {items("security symbol timestamp source remaining cash receivable cost_basis", {
              ...data,
              timestamp: data.through,
              cost_basis: data.basis,
            })}
            <Ledger scope="history" rows={list(data.listings)} columns="security symbol start end source" />
            <Ledger
              rows={rows}
              scope="history"
              columns="day event symbol after ratio cash pay_date remaining distributed reason reference"
            />
          </>
        );
      case "tape":
        return (
          <>
            {items("engine version identical source differences")}
            <Ledger
              rows={list(data.orders)}
              columns="side requested submitted quantity status ahead filled cancelled remaining"
            />
            <Ledger rows={list(data.fills)} columns="at side quantity price fee" />
          </>
        );
      case "plan":
        return data.blocked ? (
          <p role="alert">{fmt("blocked", data.blocked)}</p>
        ) : (
          <>
            {items("currency nav uncovered benchmark_plan")}
            <Ledger
              scope="sleeves"
              rows={list(obj(report.budget).rows)}
              columns="label day valid_until symbol share weight mode contribution unused reason"
            />
            {!!list(obj(report.budget).expiry_preview).length && (
              <details open>
                <summary className="cursor-pointer text-sm">{t("casebook.expiryPreview")}</summary>
                <Ledger scope="sleeves" rows={list(obj(report.budget).expiry_preview)}
                  columns="day symbol weight unused conflicts expired" />
              </details>
            )}
            <Ledger
              rows={list(obj(report.budget).settlements)}
              columns="base settled_cash unsettled fx_cost"
            />
            <Ledger rows={rows} columns="id current target shock before after delta" />
            <Ledger
              rows={list(data.plans)}
              scope="plan"
              columns="plan feasible stress delta loss_reduction_ratio deviation turnover traded buys sells fees violations"
            />
            <Ledger
              rows={list(data.plans).flatMap((r) => list(r.checks).map((x) => ({ ...x, plan: r.plan })))}
              scope="capCheck"
              columns="plan group weight cap unknown reason"
            />
            {intro(label("costHint"))}
          </>
        );
      case "quotes":
        return (
          <>
            {items("difference conflicts missing")}
            <Ledger scope="quotes" rows={rows.map((r) => ({ ...r, price: r.display_price ?? r.price }))}
              columns="source symbol price currency at timezone session unit adjustment" />
          </>
        );
      case "funds":
        return (
          <>
            <Ledger
              rows={rows.map((r) => ({ ...r, feeRatio: r.fee }))}
              columns="symbol feeRatio tracking_error spread premium currency benchmark as_of source"
            />
            <Ledger
              rows={rows.flatMap((r) => list(r.periods).map((p) => ({ ...p, symbol: r.symbol })))}
              columns="symbol start end nav_return market_return benchmark_return tracking_difference"
            />
            <Ledger rows={rows} columns="symbol bid ask price official_nav nav_at quote_at quote_source" />
          </>
        );
      case "income":
        return (
          <>
            {items(data.scope_note ? "account through captured scope_note" : "account through captured")}
            <Ledger scope="income" rows={list(data.archived)} columns="id receipt actual_day actual_usd amount_usd" />
            <Ledger
              scope="income"
              rows={list(data.events).map((r) => ({
                ...r,
                pay: r.pay ?? label("unknown"),
              }))}
              columns="event symbol source ex pay status currency expected received receivable late before_pay_date"
            />
            <Ledger
              scope="income"
              rows={rows}
              columns="day account receipt amount status available shortfall"
            />
          </>
        );
      case "transfers":
        return (
          <>
            <Ledger
              scope="transfers"
              rows={rows}
              columns="reference lot origin destination symbol received in_transit cost_usd fees_usd status receipts sources"
            />
            {rows.map((row, i) => (
              <details key={i}>
                <summary>
                  {label("statements")} · {String(row.reference)}
                </summary>
                <Ledger
                  rows={list(row.statements)}
                  columns="account day symbol quantity fee currency fx receipt source"
                />
              </details>
            ))}
          </>
        );
      case "futures":
        return (
          <Ledger
            scope="futures"
            rows={rows.map((r) => ({ ...r, currency: data.currency }))}
            columns="at contract currency quantity trades cash margin equity spread reason"
          />
        );
      case "package":
        return (
          <>
            {items("status payoff")}
            <Ledger
              rows={data.expiration ? [obj(data.expiration)] : []}
              columns="cash_after shares_after margin_after stock_sell gaps"
            />
            <Ledger scope="package" rows={rows} columns="at fills paid missing reason unhedged seconds" />
          </>
        );
      case "chain":
        return (
          <Ledger
            rows={rows}
            columns="at action contract reference bid ask price theoretical cash shares outcome reason gaps"
          />
        );
      case "options":
        return (
          <>
            {intro(label("optionHint"))}
            <Ledger
              scope="options"
              rows={list(report.options)}
              columns="case contract spot outcome shares_delta shares_after cash_delta cash_after currency option_margin margin_before margin_after reason gaps source verified_at"
            />
          </>
        );
      case "accounts":
        return (
          <>
            {intro(label("accessHint"))}
            <Ledger
              scope="capabilities"
              rows={list(report.accounts)}
              columns="account broker profile environment read_origin status checked observed declared write_verified limit used remaining utc_day reason"
            />
          </>
        );
      case "execution":
        return (
          <>
            {basketSource()}
            {items("expected actual currency capital timezone")}
            {items("first unknown recovery next conflicts")}
            {intro(label("noRetry"))}
            <Ledger scope="execution" rows={rows} columns="key stage state expected actual differences next" />
          </>
        );
      case "imports":
        return (
          <>
            {items("source environment cutoff cursor status duplicates deferred conflicts positions")}
            {intro(label("noRetry"))}
            <Ledger
              rows={list(data.orders)}
              columns="order symbol quantity filled unfilled resting fees status"
            />
            <Ledger rows={rows} columns="order id event symbol side at received_at quantity price fee" />
          </>
        );
      case "simulation":
        return (
          <>
            {items("source symbol currency")}
            {data.coarse_basis === "intraday_aggregate" && <>
              <p className="break-all text-sm">{label("intraday_aggregate")} · {String(data.aggregated_day)} · {String(data.aggregation_source)}</p>
              <Ledger rows={[obj(data.derived_bar)]} columns="at high low close volume" />
              <p className="text-sm">{label("reportedBar")}</p>
              <Ledger rows={[obj(data.reported_bar)]} columns="at high low close volume" />
            </>}
            <Ledger
              scope="simulation"
              rows={["single", "twap"].map((k) => ({
                plan: k,
                ...obj(data[k]),
              }))}
              columns="plan bought sold unfilled remaining fees cash_after trigger reason"
            />
            <Ledger
              scope="simulation"
              rows={list(obj(data.twap).rows)}
              columns="at scheduled protected side filled price fee remaining trigger trigger_at detail_source gap reason"
            />
          </>
        );
      case "journal":
        return (
          <>
            {basketSource()}
            {items("symbol currency source fills")}
            {obj(data.basket_evidence).closing_nav_usd != null &&
              items("opening_cash_usd closing_cash_usd closing_nav_usd", obj(data.basket_evidence))}
            {!!obj(data.rule).project && !!obj(data.rule).revision &&
              <a className="break-all underline" href={`/projects/${encodeURIComponent(String(obj(data.rule).project))}?note=${encodeURIComponent(String(obj(data.rule).revision))}`}>
                {String(obj(data.rule).revision)} ↗
              </a>}
            {!!obj(data.rule).revision && <Ledger scope="journal" rows={[obj(data.rule)]}
              columns="revision symbol quantity entry_day sessions planned_exit_day actual_exit_on fee_schedule frozen_at source" />}
            {intro(label("pathHint"))}
            <Ledger
              rows={rows}
              scope="journal"
              columns="lot close_id entry exit quantity mfe mae entry_fee exit_fee net_unrounded net rounding same_cost_net rule_net exit_effect exit_day reason gaps"
            />
            {items("method lot_priority open_lots prior")}
            {data.cost_reconciliation != null && (
              <Ledger scope="journal" rows={[obj(data.cost_reconciliation)]}
                columns="supplied_fees closed_fees open_fees fee_residual net_unrounded reported_net rounding" />
            )}
          </>
        );
      case "research":
        return (
          <>
            <div className="flex flex-wrap gap-4 text-primary underline">
              <a href={project(data.idea)}>
                {t("projects.ideas")} · {String(data.idea)}
              </a>
              {Boolean(data.parent) && <a href={project(data.parent)}>{label("bookLink")}</a>}
              {rows.map((r, i) =>
                r.strategy ? (
                  <span key={i}>
                    <a href={project(data.idea, r.revision)}>{String(r.revision)}</a> ·{" "}
                    <a href={project(r.strategy)}>{label("stages")}</a>
                  </span>
                ) : r.revision ? (
                  <a
                    key={i}
                    href={project(data.idea) + "&revision=" + encodeURIComponent(String(r.revision))}
                  >
                    {String(r.revision)}
                  </a>
                ) : null,
              )}
            </div>
            {items("instruments matches missing")}
            {list(data.targets).map((r, i) => (
              <div key={i} className="flex flex-wrap items-center justify-between gap-3 border-y py-3">
                {items("symbol origin issued as_of valid_until weight reason", r)}
                <button
                  disabled={!r.eligible}
                  className="rounded-md border px-3 py-2 text-sm disabled:opacity-50"
                  onClick={() => apply(r)}
                >
                  {label("apply")}
                </button>
                <button
                  className="rounded border px-2 py-2 text-sm disabled:opacity-50"
                  disabled={!r.eligible}
                  onClick={() => stageBudget(r)}
                >
                  {label("reviewTarget")}
                </button>
              </div>
            ))}
            <Ledger
              rows={rows}
              columns="stage schema first symbol price currency scenarios latest actual outcome reason flags members matched start end total_return drawdown origin source revision version visible checks affected holdings receipt decay"
            />
            {rows
              .filter(
                (r) =>
                  ["shadow", "backtest"].includes(String(r.stage)) &&
                  !r.reason &&
                  r.currency &&
                  r.start &&
                  r.end,
              )
              .map((r, i) => (
                <button key={i} className="rounded border px-3 py-2 text-sm" onClick={() => relative(r)}>
                  {label("relative")} · {label(String(r.stage))} · {String(r.source)}
                </button>
              ))}
            <Ledger
              rows={list(data.decisions)}
              columns="day action conditions weights limits orders nav decided binding reason"
            />
          </>
        );
    }
  };
  return (
    <div className="min-w-0 space-y-4">
      {out()}
      <details>
        <summary className="cursor-pointer text-xs text-muted-foreground">
          {t("casebook.viewDetails")}
        </summary>
        <pre className="mt-2 max-h-72 overflow-auto rounded border p-2 text-xs" dir="ltr">
          {JSON.stringify(report[tab === "plan" ? "allocation" : tab], null, 2)}
        </pre>
      </details>
    </div>
  );
}
