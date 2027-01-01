import { useState } from "react";
import { PriceRows } from "./PriceRows";
import { useTranslation } from "react-i18next";
import { Plus, X } from "lucide-react";
import {
  recordName,
  displayDate,
  obj,
  list,
  type Field,
  type Data,
  type DocumentRow,
  schemas,
} from "./researchInputs";
const field =
  "w-full min-w-0 rounded-md border bg-background px-2 py-1.5 text-sm focus-visible:ring-2 focus-visible:ring-primary";
const options: Record<string, string[]> = {
  frequency: ["quarter"],
  mode: ["alert", "prediction"],
  op: ["lt", "le", "gt", "ge", "eq"],
  period_kind: ["duration", "instant"],
  side: ["for", "against"],
  verification_status: ["verified", "partial", "unavailable"],
  kind: ["direction", "forecast", "stress"],
  stage: ["forecast", "amendment", "flash", "final"],
  result: ["yes", "no", "cancelled"],
};
const empty: Record<string, Field> = {
  revisions: "",
  observations: "",
  membership: { day: "", known_on: "", members: [""] },
  peers: "",
  claims: {
    issuer: "",
    metric: "",
    end: "",
    scope: "consolidated",
    definition: "",
    currency: null,
    quote: "",
    revision: "",
    op: "eq",
    value: null,
  },
};
type Props = {
  name: string;
  value: Field;
  change: (v: Field) => void;
  history: DocumentRow[];
  level?: number;
  parent?: Data;
  root?: Data;
  path?: string[];
};
const percentages = new Set([
  "values",
  "revenue_growth",
  "opex_pct_revenue",
  "capex_pct_revenue",
  "nwc_pct_revenue",
  "tax_rate",
  "dividend_payout_ratio",
  "interest_rate",
  "risk_free_rate",
  "equity_risk_premium",
  "size_premium",
  "country_risk_premium",
  "pretax_cost_of_debt",
  "target_equity_weight",
  "target_debt_weight",
  "terminal_growth",
  "probability",
  "market",
  "margin",
  "claimed_return",
]);
const displayNumber = (value: Field, percent: boolean) =>
  value == null
    ? ""
    : percent && typeof value === "number"
      ? Number((value * 100).toPrecision(14))
      : String(value);
const fromInput = (input: string, percent: boolean) =>
  input === "" ? null : percent ? Number((Number(input) / 100).toPrecision(15)) : Number(input);
const lastFields: Record<string, number> = { membership: 1, bars: 2, paper: 3 };
const paperChoices: Record<string, string[]> = {
  rule: ["equal_top_rank"],
  holding: ["next_open_to_close"],
  missing: ["reject"],
  benchmark: ["cash"],
};
function NamedChoice({
  items,
  value,
  change,
  title,
  market,
}: {
  items: string[];
  value: string;
  change: (v: string) => void;
  title: string;
  market: boolean;
}) {
  const { t } = useTranslation();
  const [typing, setTyping] = useState(false);
  const custom = !market && (typing || (!!value && !items.includes(value)));
  return (
    <>
      <select
        className={field}
        aria-label={title}
        value={custom ? "__other" : value}
        onChange={(e) => {
          const other = e.target.value === "__other";
          setTyping(other);
          change(other ? "" : e.target.value);
        }}
      >
        <option value="">—</option>
        {items.map((k) => (
          <option key={k} value={k}>
            {t((market ? "paper." : "casebook.") + k, { defaultValue: k })}
          </option>
        ))}
        {!market && <option value="__other">{t("casebook.otherValue")}</option>}
      </select>
      {custom && (
        <input
          aria-label={title + " · " + t("casebook.otherValue")}
          className={field}
          value={value}
          onChange={(e) => change(e.target.value)}
        />
      )}
    </>
  );
}
function Editor({
  name: inputKey,
  value,
  change,
  history,
  level = 0,
  parent = {},
  root = obj(value),
  path = [],
}: Props) {
  const { t } = useTranslation();
  const name = path.includes("rows")
    ? (Object.entries(obj(root.fields)).find(([, column]) => column === inputKey)?.[0] ?? inputKey)
    : inputKey;
  const percent =
    (percentages.has(name) && !(name === "market" && "symbol" in parent) && !path.includes("citations")) ||
    (name === "value" &&
      parent.metric === "gross_margin" &&
      ("frequency" in parent || parent.unit === "ratio"));
  const titles: Record<string, string> = {
    period: "statPeriod",
    frequency: "period_kind",
    revision: "facts",
    ...(percent && { market: "marketChance" }),
    ...(path.includes("paper") && { missing: "gap" }),
    ...(path.includes("scenarios") && { id: "scenarios" }),
    ...("result" in parent && { forecast: "event" }),
    ...(!root.schema_version && { facts: "sources" }),
  };
  const key = titles[name] ?? name;
  const tr = (v: string) => t("casebook." + v, { defaultValue: v.replace(/_/g, " ") });
  const title = (name === "day" ? t("paper.date") : tr(key)) + (percent ? " (%)" : "");
  const child = { history, level: level + 1, root, parent: obj(value), path: [...path, name] };
  if (name === "pages" && value && typeof value === "object" && !Array.isArray(value)) {
    return (
      <div className="col-span-full space-y-2">
        {title}
        {Object.entries(value).map(([page, excerpt]) => (
          <div key={page} className="flex gap-2">
            <input
              type="number"
              min="1"
              className="w-16 rounded border bg-background px-2"
              aria-label={title}
              defaultValue={page}
              onBlur={(e) => {
                const n = Number(e.target.value);
                if (Number.isInteger(n) && n > 0 && !(String(n) in value)) {
                  const next: Data = { ...value, [n]: excerpt };
                  delete next[page];
                  change(next);
                } else e.target.value = page;
              }}
            />
            <textarea
              className={field}
              aria-label={tr("excerpt") + " " + page}
              value={String(excerpt)}
              onChange={(e) => change({ ...value, [page]: e.target.value })}
            />
          </div>
        ))}
        <button
          type="button"
          className="underline"
          onClick={() =>
            change({
              ...value,
              [Math.max(0, ...Object.keys(value).map(Number).filter(Number.isFinite)) + 1]: "",
            })
          }
        >
          {t("casebook.addPage")}
        </button>
      </div>
    );
  }
  if (Array.isArray(value) && ["members", "observed"].includes(name)) {
    return (
      <label className="col-span-full">
        {title}
        <textarea
          className={field}
          rows={3}
          defaultValue={value.join(", ")}
          placeholder={name === "observed" ? "2026-01-05, 2026-01-06" : "AAPL, MSFT, NVDA"}
          onChange={(e) => change(e.target.value.split(/[，,\s]+/).filter(Boolean))}
        />
      </label>
    );
  }
  if (Array.isArray(value)) {
    const numeric = value.length > 0 && value.every((v) => v == null || typeof v === "number");
    const replace = (i: number, v: Field) => change(value.map((x, j) => (i === j ? v : x)));
    return (
      <div className="col-span-full space-y-2">
        {name === "bars" && <PriceRows bars={list(value)} change={change} />}
        <div className="flex items-center justify-between font-medium">
          <span>{title}</span>
          {!numeric && !(name === "bars" && value.length > 25) && (
            <button
              type="button"
              className="rounded border p-1 hover:bg-muted"
              aria-label={t("casebook.add") + " " + title}
              onClick={() => {
                const last = value[value.length - 1];
                let next: Field = empty[name] ?? "";
                if (last && typeof last === "object" && !Array.isArray(last)) {
                  next = { ...last };
                  if (name === "sources")
                    next = { ...last, id: "S" + (value.length + 1), url: "", excerpt: "" };
                  if (name === "facts") next = { ...last, value: null, source_section: "" };
                  if (name === "window") next = { start: "", end: "", due: "" };
                  if (name === "bars") next = { ...last, day: "" };
                  if (name === "rows") {
                    const fields = obj(root.fields);
                    next = {
                      ...last,
                      [String(fields.published ?? "published")]: "",
                      [String(fields.value ?? "value")]: null,
                    };
                  }
                  if (name === "scenarios") next = { ...last, id: "" };
                }
                change([...value, next]);
              }}
            >
              <Plus size={14} />
            </button>
          )}
        </div>
        <div className={numeric ? "flex gap-1" : "space-y-2"}>
          {name === "bars" && value.length > 25 ? (
            <p>
              {value.length} · {String(obj(value[0]).day)} – {String(obj(value[value.length - 1]).day)}
            </p>
          ) : (
            value.map((v, i) => (
              <div className="flex min-w-0 flex-1 gap-1" key={i}>
                {numeric ? (
                  <input
                    aria-label={title + " " + (i + 1)}
                    type="number"
                    step="any"
                    className={field}
                    value={displayNumber(v, percent)}
                    onChange={(e) => replace(i, fromInput(e.target.value, percent))}
                  />
                ) : (
                  <>
                    <div className="min-w-0 flex-1">
                      <Editor {...child} name={name} value={v} change={(x) => replace(i, x)} />
                    </div>
                    <button
                      disabled={value.length === 1 && !Object.prototype.hasOwnProperty.call(empty, name)}
                      type="button"
                      className="self-start p-1 hover:text-destructive"
                      aria-label={t("desk.remove") + " " + title}
                      onClick={() => change(value.filter((_, j) => i !== j))}
                    >
                      <X size={14} />
                    </button>
                  </>
                )}
              </div>
            ))
          )}
        </div>
      </div>
    );
  }
  if (value && typeof value === "object") {
    const group = (
      <div className="grid min-w-0 gap-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,9.5rem),1fr))]">
        {Object.entries(value)
          .filter(
            ([key]) =>
              !["schema_version", "bar_revisions"].includes(key) &&
              !(key === "citation" && value.citation === "xbrl" && "issuer" in value) &&
              !(key === "id" && name === "sources") &&
              !(key === "driver" || key === "frequency" || (key === "unit" && value.driver)) &&
              !(key === "currency" && ["%", "percent", "ratio"].includes(String(value.unit))) &&
              !(
                name === "scenarios" &&
                key === "id" &&
                ["base", "recovery", "persistent"].includes(String(value.id))
              ) &&
              !["review_ref"].includes(key) &&
              !(
                value.kind === "direction" &&
                !value.review_ref &&
                ["dcf", "opening", "drivers", "scenarios", "mapped", "basis", "baseline_basis"].includes(key)
              ) &&
              !(value.range && key === "value"),
          )
          .sort(([a], [b]) => (level ? 0 : (lastFields[a] ?? 0) - (lastFields[b] ?? 0)))
          .map(([key, v]) => (
            <Editor
              {...child}
              key={key}
              name={key}
              value={v}
              change={(x) => {
                const next: Data = { ...value, [key]: x };
                if (key === "valuation_date" && typeof x === "string" && Array.isArray(value.periods) && x) {
                  next.periods = value.periods.map((_, i) => Number(x.slice(0, 4)) + i + 1);
                }
                if (key === "stage") {
                  if (x === "forecast" || x === "amendment") {
                    next.range = [null, null];
                    next.verification_status = "partial";
                    next.value = null;
                  } else {
                    delete next.range;
                    next.verification_status = "verified";
                  }
                }
                if (key === "period_kind") {
                  if (x === "instant") {
                    delete next.period_start;
                    delete next.period_end;
                    next.as_of_date = "";
                  } else {
                    delete next.as_of_date;
                    next.period_start = "";
                    next.period_end = "";
                  }
                }
                if ("period_kind" in value && key === "metric" && x === "gross_margin") {
                  next.unit = "%";
                  next.currency = null;
                }
                if (
                  key === "metric" &&
                  "period_kind" in value &&
                  value.metric === "gross_margin" &&
                  x !== "gross_margin"
                ) {
                  next.unit = "units";
                  next.currency = "";
                }
                if (key === "unit" && ["%", "ratio", "percent"].includes(String(x))) next.currency = null;
                if (key === "revision" && "locator" in value) {
                  const src = list(history.find((r) => r.revision === x)?.document.sources)[0];
                  next.locator = src?.id ?? "";
                  next.quote = "";
                }
                if (key === "revision" && "issuer" in value) {
                  const doc = history.find((r) => r.revision === x)?.document;
                  const f = list(doc?.facts)[0];
                  delete next.citation;
                  next.quote = "";
                  if (list(doc?.sources).some(s => s.method === "SEC Companyfacts XBRL"))
                    next.citation = "xbrl";
                  if (f)
                    Object.assign(next, {
                      issuer: doc?.subject,
                      metric: f.metric,
                      scope: f.scope,
                      end: f.period_end ?? f.as_of_date,
                      currency: f.currency,
                      definition: f.definition,
                    });
                }
                change(next);
              }}
            />
          ))}
      </div>
    );
    if (!level) return group;
    return (
      <details
        className="col-span-full rounded-md border p-2"
        open={name === "bars" ? !value.day : level > 1 || name === "test"}
      >
        <summary className="cursor-pointer font-medium">
          {title}{" "}
          {name === "bars"
            ? [value.symbol, value.day].filter(Boolean).join(" · ")
            : value.side
              ? tr("option_" + value.side)
              : tr(String(value.id === "base" ? "baseline" : (value.id ?? value.metric ?? "")))}
        </summary>
        {group}
      </details>
    );
  }
  const schema = ["facts", "observations", "revision", "peers"].includes(name)
    ? schemas.facts
    : name === "case_ref"
      ? schemas.thesis
      : name === "forecast"
        ? schemas.forecast
        : null;
  const sources =
    name === "source_id"
      ? list(root.sources)
      : name === "locator" && parent.revision
        ? list(history.find((r) => r.revision === parent.revision)?.document.sources)
        : [];
  const literal = path.includes("citations") || path.includes("fields");
  const choices = literal
    ? undefined
    : sources.length
      ? sources.map((s) => String(s.id))
      : name === "op" && "issuer" in parent
        ? ["lt", "gt", "eq"]
        : name === "revisions"
          ? history
              .filter((r) => [schemas.filing, schemas.facts].includes(r.schema as typeof schemas.filing))
              .map((r) => r.revision)
          : name === "op" && level === 2
            ? options.op.filter((v) => v !== "eq")
            : schema
              ? history.filter((r) => r.schema === schema).map((d) => d.revision)
              : options[name];
  const time =
    !literal &&
    (["as_of", "available_at", "retrieved_at", "retrieved", "due", "closes", "market_at"].includes(name) ||
      (name === "published" &&
        !path.includes("paper") &&
        !(typeof value === "string" && value.length === 10)));
  const market = name === "market" && "symbol" in parent;
  const monetary = ["units", "thousands", "millions", "billions", "万元", "亿元"];
  const metricOptions = ["revenue", "gross_margin", "parent_profit", "cash", "ppe", "net_working_capital"];
  const mapped = literal
    ? undefined
    : market
      ? ["us", "hk", "cn_a"]
      : name === "scope"
        ? ["consolidated"]
        : name === "scale"
          ? monetary
          : name === "unit" && "metric" in parent
            ? ["%", "ratio", ...monetary]
            : name === "metric" || name === "mapped"
              ? metricOptions
              : path.includes("paper")
                ? paperChoices[name]
                : undefined;
  const number =
    !literal &&
    ((value === null &&
      [
        "value",
        "market",
        "probability",
        "margin",
        "min_sessions",
        "open",
        "high",
        "low",
        "volume",
        "close",
        "cost_bps",
      ].includes(name)) ||
      (value === null && level === 2 && !["currency", "review_ref", "reason"].includes(name)) ||
      typeof value === "number");
  return (
    <label
      className={
        "min-w-0 space-y-1 " +
        ([
          "excerpt",
          "quote",
          "rule",
          "claim",
          "alternative",
          "url",
          "revisions",
          "observations",
          "case_ref",
          "revision",
          "reason",
          "as_of",
        ].includes(name)
          ? "col-span-full"
          : "")
      }
    >
      <span className="block break-words text-muted-foreground">{title}</span>
      {name === "quote" && !!parent.revision && "side" in parent &&
        list(history.find(r => r.revision === parent.revision)?.document.facts)
          .some(f => f.source_id === parent.locator && String(f.source_section).startsWith("us-gaap:")) && (
        <select className={field} value={String(value || "")} onChange={e => change(e.target.value)}>
          <option value="">XBRL · {tr("source_section")}</option>
          {list(history.find(r => r.revision === parent.revision)?.document.facts)
            .filter(f => f.source_id === parent.locator && String(f.source_section).startsWith("us-gaap:"))
            .map(f => <option key={String(f.source_section)} value={String(f.source_section)}>
              {String(f.source_section)} · {String(f.value)}
            </option>)}
        </select>
      )}
      {name === "quote" && !!parent.revision && (
        <blockquote className="max-h-36 overflow-auto border-s-2 ps-2">
          {String(
            list(history.find((r) => r.revision === parent.revision)?.document.sources).find(
              (s) => s.id === parent.locator,
            )?.excerpt ?? "",
          )}
        </blockquote>
      )}
      {mapped ? (
        <NamedChoice
          items={mapped}
          value={String(value ?? "")}
          change={change}
          title={title}
          market={market}
        />
      ) : ["excerpt", "quote", "alternative", "claim", "reason", "rule", "formula"].includes(name) &&
        !literal ? (
        <textarea
          className={field + " min-h-24 resize-y leading-relaxed"}
          value={String(value ?? "")}
          onChange={(e) => change(e.target.value)}
        />
      ) : choices ? (
        <select className={field} value={String(value ?? "")} onChange={(e) => change(e.target.value)}>
          <option value="">—</option>
          {choices.map((x) => (
            <option value={x} key={x}>
              {sources.length
                ? String(
                    sources.find((s) => s.id === x)?.section || sources.find((s) => s.id === x)?.url || x,
                  )
                : history.some((h) => h.revision === x)
                  ? history
                      .filter((h) => h.revision === x)
                      .map((h) =>
                        [
                          recordName(h),
                          h.schema === schemas.facts
                            ? tr(String(list(h.document.facts)[0]?.metric ?? ""))
                            : obj(h.document.input).section,
                          displayDate(
                            String(
                              list(h.document.sources)[0]?.available_at ??
                                obj(h.document.input).available_at ??
                                h.created_at,
                            ),
                          ),
                          "#" + (history.length - history.indexOf(h)),
                        ]
                          .filter(Boolean)
                          .join(" · "),
                      )
                  : t(
                      name === "kind" && x === "forecast"
                        ? "casebook.option_prediction"
                        : "casebook.option_" + x,
                      { defaultValue: x },
                    )}
            </option>
          ))}
        </select>
      ) : time ? (
        <input
          className={field}
          type="datetime-local"
          step="1"
          value={dateInput(value)}
          onChange={(e) => change(e.target.value ? new Date(e.target.value).toISOString() : "")}
        />
      ) : typeof value === "boolean" ? (
        <input type="checkbox" checked={value} onChange={(e) => change(e.target.checked)} />
      ) : (
        <input
          className={field}
          type={
            number
              ? "number"
              : !literal &&
                  /^(published|period_start|period_end|valuation_date|as_of_date|start|end|day|known_on|test_end|test_start|locked_through|period)$/.test(
                    name,
                  )
                ? "date"
                : "text"
          }
          step={number ? "any" : undefined}
          placeholder={
            name === "url"
              ? "https://"
              : name === "currency"
                ? "USD / CNY / HKD"
                : name === "definition"
                  ? "GAAP / IFRS"
                  : undefined
          }
          value={displayNumber(value, percent)}
          onChange={(e) =>
            change(
              number
                ? fromInput(e.target.value, percent)
                : name === "currency"
                  ? e.target.value.toUpperCase()
                  : e.target.value,
            )
          }
        />
      )}
    </label>
  );
}
export default Editor;

function dateInput(value: Field) {
  const stamp = new Date(String(value ?? ""));
  if (!Number.isFinite(+stamp)) return "";
  return new Date(+stamp - stamp.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
}
