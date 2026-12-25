import type { ProjectIdea } from "@/lib/api";
import type { Entry } from "../research/Evidence";

export type Field = string | number | boolean | null | Field[] | { [key: string]: Field };
export type Data = Record<string, Field>;
export const schemas = {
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
  switch (mode) {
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
