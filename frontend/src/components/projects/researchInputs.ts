import type { ProjectIdea } from "@/lib/api";
import type { Entry } from "../research/Evidence";

export type Field = string | number | boolean | null | Field[] | { [key: string]: Field };
export type Data = Record<string, Field>;
import guidance from "./examples/guidance.json";
import consensus from "./examples/consensus.json";
import modelA from "./examples/model-a.json";
import modelB from "./examples/model-b.json";
import pair from "./examples/pair.json";
import search from "./examples/search.json";
import newsSample from "./examples/news.json";
import ownershipSample from "./examples/ownership.json";
import themeSample from "./examples/theme.json";
import borrowSample from "./examples/borrow.json";
import pauseSample from "./examples/pause.json";
import recallSample from "./examples/recall.json";
import impactSample from "./examples/impact.json";
import recommendSample from "./examples/recommend.json";
export const schemas = {
  panel: "history-panel/v1",
  feed: "panel-feed/v1",
  basket: "basket-replay/v1",
  stream: "call-stream/v1",
  annotation: "chart-note/v1",
  attributionReview: "decision-review/v1",
  recoverTrial: "recover-trial/v1",
  rulebook: "panel-rule/v1",
  panelTrial: "panel-trial/v1",
  panelPaper: "panel-paper/v1",
  batch: "panel-batch/v1",
  wrapup: "panel-review/v1",
  workflow: "evidence-workflow/v1",
  relations: "supply-links/v1",
  rolling: "rolling-model/v1",
  sequence: "sequence-alert/v1",
  quarter: "quarter-material/v1",
  grid: "evidence-grid/v1",
  reaction: "event-reaction/v1",
  explain: "prediction-change/v1",
  divergence: "stage-diff/v1",
  news: "news-editions/v1",
  ownership: "ownership/v1",
  inquiry: "research-inquiry/v1",
  theme: "theme/v1",
  borrow: "short-cost/v1",
  pause: "cooldown/v1",
  recall: "claim-recall/v1",
  impact: "evidence-impact/v1",
  recommend: "target-review/v1",
  sheetImport: "operating-sheet/v1",
  guidance: "call-guidance/v1",
  consensus: "consensus-history/v1",
  trainedModel: "trained-model/v1",
  modelPair: "model-pair/v1",
  factorSearch: "factor-search/v1",
  facts: "financial-facts/v1",
  compare: "disclosure-comparison/v1",
  filing: "filing-section/v1",
  thesis: "thesis-case/v1",
  review: "thesis-review/v1",
  watch: "research-watch/v1",
  forecast: "event-forecast/v1",
  settle: "event-outcome/v1",
  macro: "macro-vintages/v1",
  factors: "factor-increment/v1",
  coverage: "data-coverage/v1",
  pair: "forward-pair/v1",
  verify: "verify-report/v1",
  arms: "desk-comparison/v1",
};
export type Mode = keyof typeof schemas;
export interface DocumentRow {
  idea_id?: string;
  schema: string;
  revision: string;
  created_at: string;
  document: Data;
  comparison?: Data;
}
export const list = (v: Field | undefined): Data[] => (Array.isArray(v) ? (v as Data[]) : []);
export const obj = (v: Field | undefined): Data => (v && typeof v === "object" && !Array.isArray(v) ? v : {});
export const is = (mode: Mode) => (d: DocumentRow) => d.schema === schemas[mode];
const blank = (keys: string, vector = false): Data =>
  Object.fromEntries(keys.split(" ").map((k) => [k, vector ? [null, null, null] : null]));
const instant = () => new Date().toISOString();
const quarter = () => ({ start: "", end: "", due: "" });
export function draft(mode: Mode, idea: ProjectIdea, history: DocumentRow[], entries: Entry[] = []): Data {
  const instrument = entries[0]?.symbol || idea.instruments?.[0] || "";
  const own = history.filter((d) => !d.idea_id || d.idea_id === idea.idea_id);
  const facts = own.filter(is("facts")).filter((r) => !instrument || r.document.subject === instrument);
  const revision = facts[0]?.revision || "";
  const source = list(facts[0]?.document.sources)[0];
  const yr = new Date().getFullYear();
  const trained = own.filter(is("trainedModel")).filter((d) => obj(d.document.result).model);
  switch (mode) {
    case "inquiry":
      return {action:"plan", case_ref:"", expectations:[], dependencies:[]};
    case "feed":
      return {
        rule: {
          panel: history.find(is("panel"))?.revision || "",
          directory: false,
          history: "",
          parts: [],
          sources: {},
          missing: "hold",
          event_mode: "pulse",
          event_sessions: 1,
          freshness: {},
          metrics: {},
          through: "",
        },
      };
    case "basket":
      return {
        panel: history.find(is("panel"))?.revision || "",
        cash: 100000,
        reserve: 0,
        margin: 0,
        conversions: [],
        lag: 1,
        participation: 0.1,
        through: "",
        rules: [
          {
            revision: own.find(is("rulebook"))?.revision || "",
            rank_by: "surprise",
            top_n: 5,
            share: 1,
            descending: true,
            pause: "",
          },
        ],
        flows: [],
        dividends: [],
      };
    case "stream":
      return {
        instrument,
        event: "",
        previous: "",
        as_of: instant(),
        passages: [
          {
            event: "",
            revision: "1",
            status: "partial",
            replaces: "",
            speaker: "",
            role: "management",
            source: "",
            locator: "",
            occurred: "",
            published: "",
            retrieved: instant(),
            excerpt: "",
            quote: "",
          },
        ],
      };
    case "annotation":
      return {
        trial: "",
        start: "",
        end: "",
        day: "",
        text: "",
        threshold: null,
        evidence: "",
        zone: "America/New_York",
        adjustment: "raw",
        action: "suggest",
      };
    case "attributionReview":
      return { review: "", panel: "", through: "", outcome: "unknown", source: "" };
    case "recoverTrial":
      return { trial: "", license: "", action: "export" };
    case "panel":
      return {
        parts: [],
        revisions: [],
        source: "",
        metric: "revenue",
        clock: "received",
        membership: "historical",
        units: { fundamental: "USD", event: "flag", estimate: "USD" },
      };
    case "rulebook":
      return { panel: "", text: "surprise > 0 and event >= 1", cadence: "daily", weight: 0.3, tests: [] };
    case "panelTrial":
      return { revision: "", symbol: instrument, cash: 10000, slippage_bps: 5, start: "", end: "" };
    case "panelPaper":
      return { trial: "", through: "", mode: "replay", panel: "" };
    case "batch":
      return {
        revision: "",
        symbols: [instrument],
        periods: [{ start: "", end: "" }],
        costs: [1, 2],
        cash: 10000,
        holdout_start: "",
      };
    case "wrapup":
      return { paper: "", decision: "", review: {} };
    case "workflow":
      return {
        action: "preview",
        rule: { grid: "", desk: "builtin/earnings_research_desk", snapshot_id: "", notify: false },
      };
    case "relations":
      return {
        instrument,
        as_of: instant(),
        snapshot_id: "",
        links: [
          {
            revision: "",
            supplier: instrument,
            customer: "",
            name: "",
            quote: "",
            locator: "",
            start: "",
            end: "",
            percent: null,
          },
        ],
      };
    case "rolling":
      return {
        action: "preview",
        rule: {
          revision: trained[0]?.revision || "",
          windows: [{ through: "", start: "", end: "", finished: "" }],
          window_size: 4,
          drift: 2,
          cooldown: 1,
          points: [{ at: "", values: [null, null], nav: 10000, current: 0, label: null, label_at: "" }],
        },
      };
    case "sequence":
      return {
        action: "preview",
        rule: {
          revision: "",
          within: 5,
          consecutive: 1,
          below: null,
          freshness: 24,
          require_held: true,
          source: "",
          closes: [{ day: "", received: "", close: null, snapshot_id: "" }],
        },
      };
    case "quarter":
      return { instrument, period_end: "", due: instant(), cik: "", required: ["filing", "call"], local: [] };
    case "grid":
      return { revisions: [], questions: [{ question: "", terms: [""], metric: "" }], as_of: instant() };
    case "reaction":
      return {
        instrument,
        revisions: [],
        as_of: instant(),
        clock: "published",
        frequency: "daily",
        source: "",
        benchmark: "",
        estimation: 40,
        horizon: 1,
        bars: [{ day: "", asset: null, benchmark: null, suspended: false, at: "" }],
      };
    case "explain":
      return {
        left: trained[1]?.revision || "",
        right: trained[0]?.revision || "",
        first: { at: "", values: [null] },
        second: { at: "", values: [null] },
      };
    case "divergence":
      return {
        left: { stage: "model", revision: "", model: "" },
        right: { stage: "model", revision: "", model: "" },
        start: "",
        end: "",
      };
    case "news":
      return structuredClone(newsSample.input);
    case "ownership":
      return structuredClone(ownershipSample.input) as Data;
    case "theme":
      return structuredClone(themeSample.input);
    case "borrow":
      return structuredClone(borrowSample.input);
    case "pause":
      return structuredClone(pauseSample.input);
    case "impact":
      return { ...impactSample.input, instrument, as_of: instant(), revisions: [own[0]?.revision ?? ""] };
    case "recall":
      return { ...recallSample.input, instrument, as_of: instant() };
    case "recommend":
      return {
        ...recommendSample.input,
        valid_until: "",
        replaces: "",
        revoke: false,
        symbol: instrument,
        day: instant().slice(0, 10),
        revision: own[0]?.revision ?? "",
      };
    case "sheetImport":
      return {
        workbook: "",
        instrument,
        sheet: "",
        url: "",
        available_at: "",
        retrieved_at: instant(),
        mappings: [
          {
            cell: "A1",
            metric: "",
            scope: "",
            definition: "",
            currency: "USD",
            unit: "units",
            period_start: "",
            period_end: "",
          },
        ],
        ...(revision ? { previous: revision } : {}),
      };
    case "guidance":
    case "consensus":
      return {
        ...structuredClone(mode === "guidance" ? guidance : consensus).input,
        ...(instrument ? { instrument } : {}),
        ...(facts.length && instrument === "DEMO" ? { facts: [revision] } : {}),
      };
    case "trainedModel":
      return structuredClone(trained.length ? modelB : modelA).input;
    case "modelPair":
      return {
        ...structuredClone(pair).input,
        fee_per_unit: 0,
        models: [trained[1]?.revision ?? "", trained[0]?.revision ?? ""],
      };
    case "factorSearch":
      return structuredClone(search).input;
    case "filing":
      return {
        subject: instrument,
        url: entries[0]?.url || "",
        section: "Item 1A",
        available_at: "",
        retrieved_at: instant(),
        method: "",
        complete: false,
        excerpt: entries[0]?.text || "",
      };
    case "compare":
      return {
        terms: [],
        as_of: instant(),
        reconstruction: false,
        revisions: own
          .filter((d) => is("facts")(d) || is("filing")(d))
          .slice(0, 2)
          .map((d) => d.revision),
        claims: [],
      };
    case "facts":
      return {
        schema_version: schemas.facts,
        subject: instrument,
        sources: (entries.length ? entries.filter((e) => e.symbol === instrument) : [undefined]).map(
          (e, i) => ({
            id: "S" + (i + 1),
            url: e?.url || "",
            available_at: "",
            retrieved_at: instant(),
            method: "",
            excerpt: e?.text || "",
            section: "",
            complete: false,
          }),
        ),
        facts: [
          {
            metric: "revenue",
            period_kind: "duration",
            period_start: "",
            period_end: "",
            scope: "consolidated",
            definition: "",
            verification_status: "verified",
            value: null,
            currency: "",
            unit: "thousands",
            source_id: "S1",
            source_section: "",
            stage: "final",
          },
        ],
      };
    case "thesis":
      return {
        instrument: instrument || String(facts[0]?.document.subject || ""),
        claim: idea.thesis || "",
        alternative: "",
        as_of: instant(),
        valuation_date: "",
        currency: list(facts[0]?.document.facts).find((f) => f.currency)?.currency ?? "",
        scale: "thousands",
        facts: [revision],
        mapped: ["revenue"],
        evidence_refs: ["for", "against"].map((side) => ({
          revision,
          locator: source?.id || "",
          quote: "",
          side,
        })),
        driver: "gross_margin",
        unit: "ratio",
        periods: [yr, yr + 1, yr + 2],
        kind: "direction",
        basis: "",
        baseline_basis: "",
        scenarios: ["base", "recovery", "persistent"].map((id) => ({ id, values: [null, null, null] })),
        test: {
          metric: "gross_margin",
          frequency: "quarter",
          scope: "consolidated",
          definition: "",
          mode: "alert",
          op: "lt",
          consecutive: 2,
          value: null,
          window: [quarter(), quarter()],
        },
        opening: blank(
          "revenue cash net_working_capital ppe revolver_balance paid_in_capital retained_earnings",
        ),
        drivers: blank(
          "revenue_growth opex_pct_revenue capex_pct_revenue nwc_pct_revenue tax_rate dividend_payout_ratio depreciation_amortization interest_rate minimum_cash",
          true,
        ),
        dcf: blank(
          "diluted_shares minority_interest preferred_equity associate_investments risk_free_rate beta equity_risk_premium size_premium country_risk_premium pretax_cost_of_debt target_equity_weight target_debt_weight terminal_growth exit_multiple",
        ),
      };
    case "review": {
      const latest = own.find(is("thesis"));
      const previous = obj(latest?.document.input);
      const fresh = facts.find(
        (f) =>
          Array.isArray(previous.facts) &&
          !previous.facts.includes(f.revision) &&
          previous.instrument === f.document.subject &&
          list(f.document.sources).some(
            (source) => Date.parse(String(source.available_at)) > Date.parse(String(previous.as_of)),
          ),
      );
      return {
        case_ref: history.find(is("thesis"))?.revision || "",
        as_of: instant(),
        observations: fresh ? [fresh.revision] : [],
        peers: [],
        claims: [],
      };
    }
    case "macro":
      return {
        as_of: instant(),
        series: "",
        source: "",
        license: "",
        unit: "",
        definition: "",
        zone: "America/New_York",
        rows: [{ period: "", published: "", retrieved: instant(), vintage: "", value: null }],
      };
    case "watch":
      return { rule: "", account: "" };
    case "forecast":
      return {
        event: "",
        probability: null,
        closes: "",
        rule: "",
        market: null,
        market_at: "",
        source: "",
        locator: "",
      };
    case "settle":
      return {
        forecast: history.find(is("forecast"))?.revision || "",
        result: "yes",
        published: "",
        source: "",
        locator: "",
      };
    case "coverage":
      return {
        fallback: "",
        symbol: instrument,
        market: "us",
        source: "",
        start: "",
        end: "",
        observed: [""],
      };
    case "pair":
      return {
        candidate: "",
        original: "",
        replacement: "",
        start: "",
        end: "",
        min_sessions: null,
        margin: null,
      };
    case "factors":
      return {
        universe: "SP500",
        base: [""],
        candidate: "",
        locked_through: "",
        test_start: "",
        test_end: "",
        cost_bps: null,
        membership: [{ day: "", known_on: "", members: [""] }],
        bars: [{ day: "", symbol: "", open: null, high: null, low: null, close: null, volume: null }],
      };
    case "arms":
      return {};
    case "verify":
      return {};
  }
}
export function revise(review: DocumentRow, history: DocumentRow[]): Data {
  const input = obj(review.document.input);
  const previous = obj(history.find((d) => d.revision === input.case_ref)?.document.input);
  const alignment = obj(review.document.alignment);
  return {
    ...previous,
    as_of: instant(),
    review_ref: review.revision,
    reason: "",
    opening: alignment.opening,
    facts: [...new Set([...(previous.facts as string[]), ...(input.observations as string[])])],
    test: { ...obj(previous.test), window: list(obj(previous.test).window).map(quarter) },
  };
}

export const modeFor = (schema: string) =>
  (Object.keys(schemas) as Mode[]).find((k) => schemas[k] === schema);
export function shortTitle(subject: string) {
  if (/^watch:note_[a-f0-9]{12}_r[1-9]\d*$/.test(subject)) return "watch";
  const [kind, owner] = subject.split(" · ");
  return owner?.startsWith("idea_") ? modeFor(kind) : undefined;
}
export function displayDate(date: string) {
  const parsed = new Date(date);
  if (!date.includes("T") || Number.isNaN(+parsed)) return date;
  return parsed.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}
export function readableModel(model: string) {
  return model
    .replace(/-\d{6}$/, "")
    .replace(/^doubao-seed-2-1-pro$/i, "Doubao Seed 2.1 Pro")
    .replace(/^deepseek-v4-1-flash$/i, "DeepSeek V4.1 Flash");
}
export function recordName(row: DocumentRow) {
  const d = row.document,
    i = obj(d.input);
  const model = obj(obj(Object.values(obj(obj(d.result).paired))[0]).single).model;
  const human = typeof model === "string" ? readableModel(model) : undefined;
  return String(
    human ??
      d.subject ??
      i.subject ??
      i.claim ??
      i.instrument ??
      i.series ??
      i.symbol ??
      i.event ??
      (String(i.candidate ?? "").startsWith("idea_") ? i.start : i.candidate) ??
      d.rule ??
      d.day ??
      "",
  ).slice(0, 58);
}
