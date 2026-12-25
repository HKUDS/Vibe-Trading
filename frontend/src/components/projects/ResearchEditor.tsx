import { useTranslation } from "react-i18next";
import { Plus, X } from "lucide-react";
import { type Field, type Data, type DocumentRow, schemas } from "./researchInputs";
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
};
function Editor({ name, value, change, history, level = 0 }: Props) {
  const { t, i18n } = useTranslation();
  const title = i18n.exists("casebook." + name)
    ? t("casebook." + name, { defaultValue: String(name) })
    : name.replace(/_/g, " ");
  const child = { history, level: level + 1 };
  if (Array.isArray(value)) {
    const numeric = value.length > 0 && value.every((v) => v == null || typeof v === "number");
    const replace = (i: number, v: Field) => change(value.map((x, j) => (i === j ? v : x)));
    return (
      <div className="col-span-full space-y-2">
        <div className="flex items-center justify-between font-medium">
          <span>{title}</span>
          {!numeric && (
            <button
              type="button"
              className="rounded border p-1 hover:bg-muted"
              aria-label={t("casebook.add") + " " + title}
              onClick={() => change([...value, value[value.length - 1] ?? empty[name] ?? ""])}
            >
              <Plus size={14} />
            </button>
          )}
        </div>
        <div className={numeric ? "flex gap-1" : "space-y-2"}>
          {value.map((v, i) => (
            <div className="flex min-w-0 flex-1 gap-1" key={i}>
              {numeric ? (
                <input
                  aria-label={title + " " + (i + 1)}
                  type="number"
                  step="any"
                  className={field}
                  value={v == null ? "" : String(v)}
                  onChange={(e) => replace(i, e.target.value === "" ? null : Number(e.target.value))}
                />
              ) : (
                <>
                  <div className="min-w-0 flex-1">
                    <Editor {...child} name={name} value={v} change={(x) => replace(i, x)} />
                  </div>
                  <button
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
          ))}
        </div>
      </div>
    );
  }
  if (value && typeof value === "object") {
    const group = (
      <div className="grid min-w-0 gap-2 [grid-template-columns:repeat(auto-fit,minmax(min(100%,9.5rem),1fr))]">
        {Object.entries(value).map(([key, v]) => (
          <Editor
            {...child}
            key={key}
            name={key}
            value={v}
            change={(x) => {
              const next: Data = { ...value, [key]: x };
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
                next.unit = "ratio";
                next.currency = null;
              }
              change(next);
            }}
          />
        ))}
      </div>
    );
    if (!level) return group;
    return (
      <details className="col-span-full rounded-md border p-2" open={level > 1 || name === "test"}>
        <summary className="cursor-pointer font-medium">
          {title} {String(value.id ?? value.metric ?? value.side ?? "")}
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
  const choices = schema ? history.filter((r) => r.schema === schema).map((d) => d.revision) : options[name];
  const time = ["as_of", "available_at", "retrieved_at", "due", "closes", "market_at", "published"].includes(
    name,
  );
  const number =
    (value === null &&
      ["value", "market", "probability", "margin", "min_sessions", "open", "close", "cost_bps"].includes(
        name,
      )) ||
    (value === null && level === 2 && !["currency", "review_ref", "reason"].includes(name)) ||
    typeof value === "number";
  return (
    <label className="min-w-0 space-y-1">
      <span className="block break-words text-muted-foreground">{title}</span>
      {choices ? (
        <select className={field} value={String(value ?? "")} onChange={(e) => change(e.target.value)}>
          <option value="">—</option>
          {choices.map((x) => (
            <option value={x} key={x}>
              {t("casebook.option_" + x, { defaultValue: x })}{" "}
              {String(history.find((h) => h.revision === x)?.document.subject ?? "")}
            </option>
          ))}
        </select>
      ) : typeof value === "boolean" ? (
        <input type="checkbox" checked={value} onChange={(e) => change(e.target.checked)} />
      ) : (
        <input
          className={field}
          type={
            number
              ? "number"
              : /^(period_start|period_end|valuation_date|as_of_date|start|end|day|known_on|test_start|locked_through|period)$/.test(
                    name,
                  )
                ? "date"
                : "text"
          }
          step={number ? "any" : undefined}
          placeholder={time ? "YYYY-MM-DDThh:mm:ssZ" : undefined}
          value={String(value ?? "")}
          onChange={(e) =>
            change(number ? (e.target.value === "" ? null : Number(e.target.value)) : e.target.value)
          }
        />
      )}
    </label>
  );
}
export default Editor;
