import { useTranslation } from "react-i18next";
import { obj, type Field } from "../projects/researchInputs";
import { useLabels } from "./ReviewLedger";
const field = "w-full min-w-0 rounded-md border bg-background px-2 py-1.5 text-sm";
const choices: Record<string, string[]> = {
  frequency: ["daily", "intraday"],
  clock: ["published", "received"],
  direction: ["supplier", "customer"],
  cadence: ["daily", "monthly"],
  membership: ["historical", "current"],
  inactive: ["block", "cash"],
  logic: ["all", "any"],
  op: ["ge", "le", "gt", "lt", "eq"],
  mode: ["absolute", "increment"],
  cancel: ["none", "confirmed", "unknown"],
  status: ["initial", "update", "withdrawn"],
  delivery: ["unknown", "physical", "cash"],
  side: ["buy", "sell"],
  kind: ["call", "put"],
  environment: ["paper", "live"],
  format: ["generic", "futu"],
  role: ["management", "analyst", "other"],
  stage: ["signal", "target", "order", "fill", "nav"],
};

export function Inputs({
  name,
  value,
  change,
  depth = 0,
  parent = "",
  listings = [],
}: {
  name: string;
  value: Field;
  change: (v: Field) => void;
  depth?: number;
  parent?: string;
  listings?: string[];
}) {
  const label = useLabels(
      name === "received" && Array.isArray(value)
        ? "transfers"
        : parent === "expiration"
          ? "package"
          : (parent === "quotes" && name === "margin") || (parent === "rows" && name === "target")
            ? "futures"
            : parent === "riskFields" ? "active_risk" : ["actions", "listings", "changes"].includes(parent) ? "history" : parent,
    ),
    { t } = useTranslation();
  const title =
    parent === "quotes" && name === "margin"
      ? label("futPerLot")
      : label(
          parent === "local" && name === "partial"
            ? "docPartial"
            : parent === "local" && name === "kind"
              ? "docKind"
              : name === "required"
                ? "docRequired"
                : name === "local"
                  ? "docLocal"
                  : name,
        );
  if (["manifest", "checksum"].includes(name)) return null;
  if (parent === "panelPaper" && name === "probe_panel") return null;
  if (name === "workbook" || (name === "reopen" && parent === "sheetImport")) return null;
  if (parent === "recoverTrial" && name === "trial") return null;
  if (parent === "recoverTrial" && name === "action")
    return <p className="text-sm">{label(String(value))}</p>;
  if (parent === "annotation" && ["zone", "adjustment", "action"].includes(name))
    return (
      <div className="text-sm">
        {title} · {name === "zone" ? String(value) : label(String(value))}
      </div>
    );
  if (name === "lot_priority" && Array.isArray(value))
    return (
      <label className="col-span-full text-sm">
        {title}
        <input className={field} dir="ltr" defaultValue={value.join(", ")}
          onChange={(event) => change(event.target.value.split(/[,，،]/).map((k) => k.trim()).filter(Boolean))} />
        <span className="text-xs text-muted-foreground">{label("priorityHint")}</span>
      </label>
    );
  if (Array.isArray(value)) {
    return (
      <div className="col-span-full space-y-2">
        {value.map((v, i) => (
          <details className="rounded-md border p-2" key={i} open={value.length <= 2 && depth < 2}>
            <summary className="cursor-pointer text-sm font-medium">
              {title} {i + 1} ·{" "}
              {String(obj(v).symbol ?? obj(v).contract ?? obj(v).fund ?? obj(v).stage ?? "")}
            </summary>
            <Inputs
              name={name}
              depth={depth + 1}
              value={v}
              listings={listings}
              change={(next) => change(value.map((x, n) => (n === i ? next : x)))}
            />
            {value.length > 1 && !["funds", "quotes", "models"].includes(name) && (
              <button
                type="button"
                className="text-xs text-destructive"
                onClick={() => change(value.filter((_, n) => n !== i))}
              >
                {t("casebook.remove", { defaultValue: "−" })}
              </button>
            )}
          </details>
        ))}
        {!!value.length && value[0] != null && !["quotes", "funds", "models"].includes(name) && (
          <button
            type="button"
            className="px-1 text-xs text-primary"
            onClick={() => change([...value, structuredClone(value[value.length - 1])])}
          >
            + {title}
          </button>
        )}
      </div>
    );
  }
  if (value !== null && typeof value === "object") {
    if (name === "flows") {
      const { listing, listings: selected, ...fields } = value;
      const shared = Array.isArray(selected);
      const chosen = shared ? selected.map(String) : [String(listing || "")];
      const options = [...new Set([...listings, ...chosen])].filter((key) => key && key !== "CASH");
      return (
        <fieldset className="space-y-2">
          <label className="flex gap-2 text-sm">
            <input type="checkbox" checked={shared}
              onChange={() => change(shared ? { ...fields, listing: chosen[0] ?? "" }
                : { ...fields, listings: chosen.filter(Boolean) })} />
            {label("flowShared")}
          </label>
          {shared ? (
            <>
              <p className="text-xs text-muted-foreground">{label("flowSelection")}</p>
              <div className="flex flex-wrap gap-3">
                {options.map((key) => (
                  <label key={key} className="flex gap-1 text-sm">
                    <input type="checkbox" checked={chosen.includes(key)} onChange={(event) =>
                      change({ ...fields, listings: event.target.checked
                        ? [...chosen, key] : chosen.filter((item) => item !== key) })} />
                    {key}
                  </label>
                ))}
              </div>
            </>
          ) : (
            <Inputs name="listing" value={listing ?? ""} change={(next) => change({ ...fields, listing: next })} />
          )}
          <Inputs name="flowFields" value={fields} depth={depth}
            change={(next) => change({ ...obj(next), ...(shared ? { listings: chosen } : { listing }) })} />
        </fieldset>
      );
    }
    if (name === "active_risk") {
      const { sector_weights, ...rest } = value;
      const records = obj(sector_weights);
      const sectors = obj(value.sectors);
      const tickers = [...new Set([...Object.keys(obj(value.weights)), ...Object.keys(sectors), ...Object.keys(records)])];
      return (
        <fieldset className="col-span-full min-w-0 space-y-2">
          <legend>{title}</legend>
          <Inputs name="riskFields" value={rest} change={(v) => change({ ...value, ...obj(v) })} />
          <p className="text-xs">{label("sectorNote")}</p>
          {tickers.filter((symbol) => symbol !== "CASH").map((symbol) => (
            <div className="space-y-2" key={symbol}>
              <button type="button" className="rounded border px-2 py-1 text-sm" onClick={() => {
                const next = { ...records }, single = { ...sectors };
                if (records[symbol]) {
                  delete next[symbol];
                  single[symbol] = "";
                } else {
                  delete single[symbol];
                  next[symbol] = { kind: "equity_etf", as_of: "", available_at: "", source: "", weights: {}, cash: 0, unknown: 0 };
                }
                change({ ...value, sectors: single, sector_weights: next });
              }}>
                {records[symbol] ? "−" : "+"} {symbol} · {label("sectorMix")}
              </button>
              {records[symbol] && <Inputs name="sectorRecord" value={records[symbol]}
                change={(v) => change({ ...value, sector_weights: { ...records, [symbol]: v } })} />}
            </div>
          ))}
        </fieldset>
      );
    }
    if (
      (name === "weights" && parent === "sectorRecord") ||
      [
        "lots",
        "restored_positions",
        "splits",
        "prior_close",
        "positions",
        "observed_positions",
        "caps",
        "exposure_caps",
        "fx_changes",
      ].includes(name)
    ) {
      const pairs = Object.entries(value);
      return (
        <fieldset className="col-span-full">
          <legend className="text-xs font-medium">{title}</legend>
          {pairs.map(([k, v], index) => (
            <div key={index} className="flex items-end gap-2">
              <input
                className={field}
                aria-label={title}
                value={k}
                onChange={(e) => {
                  const next = e.target.value;
                  if (next in value) return;
                  change(Object.fromEntries(pairs.map(([key, v]) => [key === k ? next : key, v])));
                }}
              />
              <Inputs
                name={k || title}
                parent={name}
                depth={depth + 1}
                value={v}
                change={(next) => change({ ...value, [k]: next })}
              />
              <button
                type="button"
                className="p-2"
                aria-label={t("casebook.remove", { defaultValue: "−" })}
                onClick={() => change(Object.fromEntries(pairs.filter(([key]) => key !== k)))}
              >
                −
              </button>
            </div>
          ))}
          <button
            className="text-sm text-primary"
            type="button"
            disabled={"" in value}
            onClick={() => change({ ...value, "": name === "lots" ? "" : null })}
          >
            + {title}
          </button>
        </fieldset>
      );
    }
    const body = (
      <div className="grid gap-2 pt-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,10rem),1fr))]">
        {Object.entries(value).map(([k, v]) => (
          <Inputs
            key={k}
            parent={name === "rule" && parent === "feed" &&
              ["history", "directory", "freshness", "metrics"].includes(k) ? "feed" : name}
            name={k}
            value={v}
            depth={depth + 1}
            change={(next) => change({ ...value, [k]: next })}
          />
        ))}
      </div>
    );
    return depth > 1 && parent ? (
      <fieldset className="col-span-full min-w-0">
        <legend className="text-sm font-medium">{title}</legend>
        {body}
      </fieldset>
    ) : (
      body
    );
  }
  const candidates =
    parent === "sectorRecord" && name === "kind"
      ? ["equity", "equity_etf"]
      : parent === "futures" && name === "currency"
      ? ["USD", "CNY"]
      : name === "event_mode"
        ? ["state", "pulse"]
        : name === "missing" && ["hold", "exclude", "pause"].includes(String(value))
          ? ["hold", "pause", "exclude"]
          : name === "outcome"
            ? ["unknown", "rejected", "unfilled", "imported"]
            : name === "operator"
              ? ["delta", "ts_mean", "ts_rank", "ts_std", "rank"]
              : name === "mode" && parent === "package"
                ? ["atomic", "sequential"]
                : name === "status" && parent === "passages"
                  ? ["partial", "final", "correction"]
                  : name === "status" && parent === "events"
                    ? ["forecast", "announced", "receivable"]
                    : name === "kind" && parent === "events"
                      ? ["dividend", "interest"]
                      : name === "mode" && parent === "panelPaper"
                        ? ["replay", "bind", "advance"]
                        : name === "kind" && parent === "local"
                          ? undefined
                          : name === "kind" && parent === "disclosures"
                            ? ["equity_etf", "other", "unknown"]
                            : choices[name];
  const options = candidates?.includes(String(value)) ? candidates : undefined;
  const multiline = ["excerpt", "csv_text", "quote", "xml"].includes(name);
  const nullableText = parent === "funds" && ["quote_source", "quote_at", "nav_at"].includes(name);
  const numeric =
    typeof value === "number" ||
    (!nullableText && typeof value !== "string" &&
      (value === null ||
        [
          "low",
          "high",
          "price",
          "quantity",
          "open",
          "close",
          "volume",
          "fee",
          "penalty",
          "budget",
          "bids",
          "asks",
          "tick",
          "fee_per_unit",
          "latency_ns",
          "initial_cash",
          "values",
          "growth",
          "available",
          "rate",
          "weight",
          "share",
        ].includes(name) ||
        name === "new_cash" ||
        name === "band" ||
        typeof value === "number" ||
        [
          "prior_close",
          "splits",
          "weights",
          "benchmark_weights",
          "returns",
          "benchmark_returns",
          "shocks",
          "targets",
          "new_cash",
          "band",
        ].includes(parent)));
  const percent =
    ["targets", "shocks"].includes(parent) ||
    name === "band" ||
    ["turnover_limit", "max_weight", "min_cash", "stock_margin"].includes(name);
  return (
    <label className="min-w-0 break-words text-xs text-muted-foreground">
      {title}
      {percent ? " (%)" : ""}
      {multiline ? (
        <>
          <textarea
            className={field + " min-h-24 text-foreground"}
            value={String(value ?? "")}
            onChange={(e) => change(e.target.value)}
          />
          {name !== "quote" && (
            <input
              type="file"
              className="w-full"
              accept={name === "excerpt" ? ".txt,.md" : name === "xml" ? ".xml" : ".csv"}
              onChange={async (e) => {
                const file = e.target.files?.[0];
                if (file) change(await file.text());
              }}
            />
          )}
        </>
      ) : options ? (
        <select className={field} value={String(value)} onChange={(e) => change(e.target.value)}>
          {options.map((k) => (
            <option key={k} value={k}>
              {label(k)}
            </option>
          ))}
        </select>
      ) : typeof value === "boolean" ? (
        <input type="checkbox" checked={value} onChange={(e) => change(e.target.checked)} />
      ) : (
        <input
          dir="ltr"
          className={field + " text-foreground"}
          type={numeric ? "number" : "text"}
          step={numeric ? "any" : undefined}
          value={percent && value != null ? Number((Number(value) * 100).toFixed(8)) : String(value ?? "")}
          placeholder={t("casebook.unknown")}
          onChange={(e) =>
            change(
              numeric
                ? e.target.value === ""
                  ? null
                  : Number(e.target.value) / (percent ? 100 : 1)
                : nullableText && !e.target.value ? null : e.target.value,
            )
          }
        />
      )}
    </label>
  );
}
