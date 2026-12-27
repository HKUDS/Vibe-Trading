import { useTranslation } from "react-i18next";
import type { ReactNode } from "react";
import { displayDate, type Data, type Field, list, obj } from "./researchInputs";

const fmt = (value: Field | undefined, percent = false) =>
  typeof value === "number"
    ? value.toLocaleString(undefined, {
        style: percent ? "percent" : "decimal",
        maximumFractionDigits: percent ? 2 : 5,
      })
    : value == null
      ? "—"
      : String(value);
function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="max-w-full overflow-x-auto">
      <table className="w-full text-xs tabular-nums">
        <thead>
          <tr>
            {head.map((title) => (
              <th
                className="whitespace-nowrap bg-muted/60 px-2 py-1.5 text-end font-medium first:text-start"
                key={title}
              >
                {title}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((cells, i) => (
            <tr key={i} className="border-b last:border-0">
              {cells.map((cell, j) => (
                <td key={j} className="whitespace-nowrap px-2 py-2 text-end align-top first:text-start">
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function Raw({ value, title }: { value: unknown; title: string }) {
  return (
    <details>
      <summary className="cursor-pointer py-1 text-xs text-muted-foreground hover:text-foreground">
        {title}
      </summary>
      <pre
        dir="ltr"
        className="max-h-72 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted/40 p-2 text-xs"
      >
        {JSON.stringify(value, null, 2)}
      </pre>
    </details>
  );
}
export function Valuation({ value }: { value: Data }) {
  const { t } = useTranslation();
  const paths = list(value.scenarios);
  const bridge = obj(value.bridge);
  const impact = obj(value.impact);
  return (
    <div className="space-y-2">
      {Array.isArray(value.gaps) && value.gaps.length > 0 && (
        <details>
          <summary className="cursor-pointer text-amber-900 dark:text-amber-300">
            {t("casebook.blocked")}
          </summary>
          {value.gaps.map((g) => (
            <p key={String(g)}>{String(g)}</p>
          ))}
        </details>
      )}
      {paths.length > 0 && (
        <>
          <div className="divide-y">
            {paths.map((p, i) => (
              <div key={i} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
                <div>
                  <div className="font-medium">
                    {p.id === "base"
                      ? t("casebook.baseline")
                      : t("casebook." + p.id, { defaultValue: String(p.id) })}
                  </div>
                  <p className="mt-1 text-xs text-muted-foreground">
                    {(p.values as number[]).map((v) => fmt(v, true)).join(" → ")}
                  </p>
                </div>
                <div className="text-end tabular-nums">
                  <div className="text-base font-semibold">
                    {t("casebook.share")} {Number(p.per_share).toFixed(2)}
                  </div>
                  {i > 0 && (
                    <p className="text-muted-foreground">
                      {t("casebook.impactLabel")} {Number(p.delta) > 0 ? "+" : ""}
                      {Number(p.delta).toFixed(2)}
                      {p.change_ratio != null && ` (${fmt(p.change_ratio, true)})`}
                    </p>
                  )}
                </div>
              </div>
            ))}
          </div>
          {paths.some((p) => Math.abs(Number(p.terminal)) > Math.abs(Number(p.explicit))) && (
            <p className="border-s-2 border-warning ps-2 text-muted-foreground">{t("casebook.duration")}</p>
          )}
          <details>
            <summary className="cursor-pointer font-medium">{t("casebook.viewDetails")}</summary>
            <p>DCF · WACC {fmt(value.wacc, true)}</p>
            <Table
              head={[
                t("researchLab.scenario"),
                "Δ " + t("casebook.explicit"),
                "Δ " + t("casebook.terminal"),
                "Δ " + t("casebook.equity"),
              ]}
              rows={paths.map((p) => [p.id === "base" ? t("casebook.baseline") : fmt(p.id), fmt(p.explicit), fmt(p.terminal), fmt(p.equity)])}
            />
            <Table
              head={[t("researchLab.scenario"), "EBIT", "FCFF"]}
              rows={paths.map((p) => [
                String(p.id),
                ...["ebit", "fcff"].map((k) => (p[k] as number[]).map((v) => fmt(v)).join(" / ")),
              ])}
            />
          </details>
        </>
      )}
      {impact.delta != null && bridge.A == null && (
        <p className="text-sm">
          {t("casebook.factsChange")} <b>{fmt(impact.delta)}</b>
          {impact.change_ratio != null && ` (${fmt(impact.change_ratio, true)})`}
        </p>
      )}
      {bridge.A != null && (
        <div className="space-y-1 border-t py-3 text-sm tabular-nums">
          <p>
            {t("casebook.share")}{" "}
            <b>
              {fmt(bridge.A)} → {fmt(bridge.C)}
            </b>
          </p>
          <p>
            {t("casebook.factsChange")}　{fmt(bridge.facts)}
          </p>
          <p>
            {t("casebook.assumptionChange")}　{fmt(bridge.assumptions)}
          </p>
        </div>
      )}
    </div>
  );
}
export function useResearchLabel() {
  const { t, i18n } = useTranslation();
  return (key: Field | undefined) => {
    const name = String(key ?? "");
    return i18n.exists("casebook." + name)
      ? t("casebook." + name, { defaultValue: name })
      : name.replace(/_/g, " ");
  };
}

const units: Record<string, number> = {
  unit: 1,
  units: 1,
  thousands: 1e3,
  thousand: 1e3,
  million: 1e6,
  millions: 1e6,
  billion: 1e9,
  billions: 1e9,
  thousands_yuan: 1e3,
  ten_thousands_yuan: 1e4,
  千元: 1e3,
  万元: 1e4,
  亿元: 1e8,
};

function amount(f: Data, label: ReturnType<typeof useResearchLabel>) {
  const unit = String(f.unit ?? "");
  const shownUnit = f.currency === "CNY" && unit === "thousands_yuan" ? "千元"
    : f.currency === "CNY" && unit === "ten_thousands_yuan" ? "万元" : unit;
  const values = Array.isArray(f.range) ? f.range : [f.value];
  if (values.every((v) => v == null)) return "—";
  const ratio = unit === "ratio";
  return [values.map((v) => fmt(v, ratio)).join(" ~ "), ratio || unit.toUpperCase() === String(f.currency).toUpperCase() ? "" : label(shownUnit), f.currency]
    .filter(Boolean)
    .join(" ");
}

export function FactValue({ fact: f }: { fact: Data }) {
  const label = useResearchLabel();
  const s = obj(f.source);
  return (
    <span>
      {amount(f, label)}{" "}
      {typeof s.url === "string" && (
        <a className="underline" href={s.url} target="_blank" rel="noreferrer">
          {String(f.source_section ?? s.section ?? "")} ↗
        </a>
      )}
    </span>
  );
}
function source(f: Data) {
  return <FactValue fact={f} />;
}

function difference(row: Data, label: ReturnType<typeof useResearchLabel>, pp: string) {
  const fact = obj(row.new);
  if (row.issue) return label(row.issue === "duration" ? "differentDuration" : row.issue);
  if (typeof row.delta !== "number") return "—";
  const sign = row.delta > 0 ? "+" : "";
  if (fact.dimension === "ratio") return sign + fmt(row.delta * 100) + " " + pp;
  const unit = String(fact.unit);
  if (Object.prototype.hasOwnProperty.call(units, unit))
    return sign + amount({ ...fact, value: row.delta / units[unit] }, label);
  return sign + fmt(row.delta) + " " + String(fact.currency ?? "");
}

export function ReviewResults({ value, rule }: { value: Data; rule?: Data }) {
  const label = useResearchLabel();
  const { t } = useTranslation();
  const aligned = obj(value.alignment),
    test = obj(aligned.test),
    comparison = obj(value.comparison);
  return (
    <div className="space-y-2">
      {comparison.reconstruction === true && (
        <p className="text-amber-900 dark:text-amber-300">{t("casebook.reconstruction")}</p>
      )}
      {!!list(comparison.gaps).length && (
        <details className="text-amber-900 dark:text-amber-300">
          <summary>
            {t("casebook.gap")} · {list(comparison.gaps).length}
          </summary>
          {list(comparison.gaps).map((g, i) => (
            <p key={i}>
              {fmt(g.issuer)} · {label(g.metric)} · {label(g.issue)}
            </p>
          ))}
        </details>
      )}
      {test.outcome != null && (
        <p className="text-sm font-medium">
          {t("casebook.review")} ·{" "}
          {t("casebook." + test.outcome, {
            defaultValue: String(test.outcome),
          })}
        </p>
      )}
      {rule && rule.metric != null && (
        <p>
          {label(rule.metric)} {label("option_" + rule.op)} {fmt(rule.value, true)} ·{" "}
          {t("casebook.consecutive")} {fmt(rule.consecutive)}
        </p>
      )}
      {list(test.observations).map((o) => (
        <p key={String(o.period)}>
          {fmt(o.period)}　
          {o.issue ? t("casebook." + o.issue, { defaultValue: String(o.issue) }) : source(obj(o.fact))}
        </p>
      ))}
      {(["restatement", "period", "new"] as const).map((key) => {
        const items = list(aligned.changes).filter((d) => d.kind === key);
        return items.length ? (
          <details key={key} open>
            <summary className="cursor-pointer py-1 font-medium">
              {t("casebook." + key, { defaultValue: String(key) })}
            </summary>
            <Table
              head={[
                t("casebook.metric"),
                t("casebook.beforeValue"),
                t("casebook.afterValue"),
                t("casebook.changeValue"),
              ]}
              rows={items.map((r) => [
                <>
                  {label(obj(r.new).metric)}
                  <br />
                  {r.kind === "period" && fmt(obj(r.old).period_end ?? obj(r.old).as_of_date) + " → "}
                  {fmt(obj(r.new).period_end ?? obj(r.new).as_of_date)}
                </>,
                source(obj(r.old)),
                source(obj(r.new)),
                difference(r, label, t("casebook.pp")),
              ])}
            />
          </details>
        ) : null;
      })}
      {list(comparison.matrix).length > 0 && (
        <details
          open={!test.outcome && list(comparison.matrix).some((m) => Object.keys(obj(m.cells)).length > 1)}
        >
          <summary className="cursor-pointer">
            {t("casebook.peers")} · {list(comparison.matrix).length}
          </summary>
          {list(comparison.matrix).map((m, i) => (
            <div key={i}>
              <p className="py-2 text-muted-foreground">
                {(m.identity as string[])
                  .filter((v, i) => v && [0, 2, 3, 5, 6].includes(i))
                  .map((v, i) => (i ? v : label(v)))
                  .join(" · ")}
              </p>
              {Object.entries(obj(m.cells)).map(([issuer, f]) => (
                <p key={issuer}>
                  {issuer}　{source(obj(f))}
                </p>
              ))}
            </div>
          ))}
        </details>
      )}
      {list(comparison.sections).map((s, i) => (
        <details key={i}>
          <summary className="cursor-pointer">
            {String(s.section)} · {String(s.issuer)} · {list(s.changes).length}
            <span className="mt-1 flex flex-wrap gap-2">
              {["modified", "added", "removed", "moved", "unchanged", "incomplete"].map((k) => {
                const count = list(s.changes).filter((r) => r.kind === k).length;
                return count ? (
                  <span key={k} className="rounded bg-muted px-2 py-1">
                    {t("casebook." + k, { defaultValue: k })} {count}
                  </span>
                ) : null;
              })}
            </span>
          </summary>
          {list(s.changes).map((r, j) => (
            <div key={j} className="my-2 border-s-2 ps-2">
              <b>{t("casebook." + r.kind, { defaultValue: String(r.kind) })}</b>
              {(["old", "new"] as const).map(
                (k, n) =>
                  r[k] && (
                    <p key={k} className={n ? "mt-1 bg-emerald-500/10 p-2" : "bg-amber-500/10 p-2"}>
                      <a
                        href={String(obj(n ? s.after : s.before).url)}
                        target="_blank"
                        rel="noreferrer"
                        className="underline"
                      >
                        {String(obj(r[k]).line)} ↗
                      </a>{" "}
                      {String(obj(r[k]).text)}
                    </p>
                  ),
              )}
            </div>
          ))}
        </details>
      ))}
      {list(comparison.checks).map((c, i) => (
        <p key={i} className="border-s-2 ps-2">
          <strong>{label(c.status)}</strong> · {fmt(obj(c.claim).issuer)} · {label(obj(c.claim).metric)}{" "}
          {label("option_" + obj(c.claim).op)} {fmt(obj(c.claim).value)} {String(obj(c.claim).currency ?? "")}
          <br />{c.xbrl ? <>XBRL · {fmt(obj(c.xbrl).locator)} · {fmt(obj(c.xbrl).value)}</> :
            obj(c.claim).quote ? <>“{fmt(obj(c.claim).quote)}”</> : "—"} · {source(obj(c.evidence))}
        </p>
      ))}
      {!!list(comparison.announcements).length && (
        <details open={!test.outcome}>
          <summary className="cursor-pointer">
            {t("casebook.announcements")} · {list(comparison.announcements).length}
          </summary>
          {list(comparison.announcements).map((a, i) => (
            <div key={i}>
              <b>
                {(a.identity as string[])
                  .map((v, i) => (i < 2 ? label(v) : v))
                  .filter((v, i) => v && [0, 1, 3, 4, 6].includes(i))
                  .join(" · ")}
              </b>
              {list(a.history).map((f, j) => (
                <p key={j}>
                  {f.precision === "date"
                    ? t("casebook.releaseDayOnly") + " " + fmt(obj(f.source).available_date)
                    : displayDate(fmt(obj(f.source).available_at))} ·{" "}
                  {t("casebook.option_" + (f.stage ?? "final"), {
                    defaultValue: String(f.stage ?? "final"),
                  })}{" "}
                  {source(f)}
                  {!!f.comparison_range && (
                    <span className="block text-xs tabular-nums">
                      {t("casebook.rangeResult")} · {t(obj(f.comparison_range).inside ? "casebook.option_yes" : "casebook.option_no")}
                      {" · "}{t("casebook.diffFromMin")} {fmt(obj(f.comparison_range).minus_low)} {fmt(f.currency)}
                      {" · "}{t("casebook.diffFromMax")} {fmt(obj(f.comparison_range).minus_high)} {fmt(f.currency)}
                    </span>
                  )}
                  {!!f.range_issue && <span> · {label(f.range_issue)}</span>}
                </p>
              ))}
            </div>
          ))}
        </details>
      )}
    </div>
  );
}
function download(value: Field) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "verification.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function selectedReturn(rows: Data[], stage: string) {
  return rows
    .filter((r) => r.stage === stage && !r.reason)
    .sort((a, b) => String(b.end).localeCompare(String(a.end)))[0]?.total_return;
}

export function Stages({ data, onVerify }: { data: Data; onVerify?: (bundle: Data) => void }) {
  const label = useResearchLabel();
  const { t } = useTranslation();
  const rows = list(data.stages);
  return (
    <div className="space-y-3">
      {rows.some((r) => r.stage === "shadow" && !r.reason) ? (
        <p className="text-muted-foreground">{t("casebook.independent")}</p>
      ) : (
        <p className="text-sm">{t("casebook.noForward")}</p>
      )}
      <div className="grid grid-cols-3 gap-1.5">
        {["backtest", "holdout", "shadow"].map((stage) => {
          const count = rows.filter((r) => r.stage === stage && !r.reason).length;
          return (
            <div key={stage} className="rounded-md border bg-background/80 p-2">
              <div className="text-muted-foreground">{t("casebook." + stage, { defaultValue: stage })}</div>
              <b className={count ? "text-lg tabular-nums" : "text-amber-900 dark:text-amber-300"}>
                {count ? fmt(selectedReturn(rows, stage), true) : t("casebook.missing")}
              </b>
            </div>
          );
        })}
      </div>
      {["backtest", "holdout", "shadow"].map((stage) => {
        const selected = rows.filter((r) => r.stage === stage && !r.reason);
        return (
          <section key={stage} hidden={!selected.length}>
            <h4 className="mb-1 font-medium">
              {t("casebook." + stage, { defaultValue: String(stage) })}{" "}
              <span className="text-muted-foreground">{selected.length || "—"}</span>
            </h4>
            {selected.map((r, i) => (
              <div key={i} className="mb-2 space-y-1 border-s-2 border-primary/50 ps-2">
                <p className="break-all">
                  <bdi>
                    {fmt(r.start)} – {fmt(r.end)}
                  </bdi>{" "}
                </p>
                <Table
                  head={[
                    t("projects.col_return"),
                    t("casebook.benchmark"),
                    t("projects.col_excess"),
                    t("alphaRun.fees"),
                    t("projects.col_drawdown"),
                  ]}
                  rows={[
                    [
                      fmt(r.total_return, true),
                      fmt(r.benchmark, true),
                      fmt(obj(r.evidence).excess_in_regime, true),
                      fmt(r.fees),
                      fmt(r.drawdown, true),
                    ],
                  ]}
                />
                {r.scope === "sealed_plan_only" && (
                  <p className="text-muted-foreground">{t("casebook.sealed_plan_only")}</p>
                )}
                {Array.isArray(r.overlaps) && r.overlaps.length > 0 && (
                  <p className="break-all text-amber-900 dark:text-amber-300">
                    {t("casebook.overlap")} · {r.overlaps.length} · {t("casebook.independent")}
                  </p>
                )}
                {list(r.coverage).map((c) => (
                  <p
                    className={c.comparable ? "" : "text-amber-900 dark:text-amber-300"}
                    key={String(c.symbol)}
                  >
                    {fmt(c.symbol)} · {t("casebook.latestPrice")} {fmt(c.last)} · {t("casebook.gap")}{" "}
                    {list(c.gaps).length}
                  </p>
                ))}
                {!!r.bundle && (
                  <button type="button" className="underline" onClick={() => download(r.bundle)}>
                    {t("casebook.bundle")}
                  </button>
                )}
                {onVerify && !!r.bundle && (
                  <button type="button" className="ms-3 underline" onClick={() => onVerify(obj(r.bundle))}>
                    {t("casebook.verify")}
                  </button>
                )}
                <Trail row={r} />
                <Raw title={t("casebook.viewDetails")} value={r} />
              </div>
            ))}
          </section>
        );
      })}
      {rows.some((r) => r.reason && !r.capacity) && (
        <details open>
          <summary className="cursor-pointer font-medium text-amber-900 dark:text-amber-300">
            {t("casebook.excluded")}
          </summary>
          {rows
            .filter((r) => r.reason && !r.capacity)
            .map((r, i) => (
              <div className="break-all border-b py-2" key={i}>
                {t("casebook." + r.stage, { defaultValue: String(r.stage) })} ·{" "}
                {r.reason === "missing_closes" ? t("casebook.no_verified_close") :
                  t("casebook." + r.reason, { defaultValue: String(r.reason) })}
                {typeof r.source === "string" && !/^[a-f0-9]{16,}$/i.test(r.source) ? " · " + r.source : ""}
                <Trail row={r} />
              </div>
            ))}
        </details>
      )}
      {rows.map((r, i) => (
        <div key={i}>
          {r.history_audit != null && <HistoryAudit value={r.history_audit} />}
          {r.capacity != null && (
            <details open>
              <summary className="cursor-pointer font-medium">{t("casebook.capacity")}</summary>
              <Table
                head={[
                  t("casebook.cash"),
                  t("casebook.status"),
                  t("paper.date"),
                  t("casebook.symbol"),
                  t("casebook.requested"),
                  t("casebook.allowed"),
                  t("casebook.executed"),
                ]}
                rows={list(r.capacity).map((c) => {
                  const cap = obj(c.capacity),
                    f = obj(cap.first);
                  return [
                    fmt(c.initial_cash),
                    cap.status === "limited" ? t("casebook.volume_limit") : label(cap.status ?? "unknown"),
                    fmt(f.day),
                    fmt(f.symbol),
                    fmt(f.requested),
                    fmt(f.allowed),
                    fmt(f.filled),
                  ];
                })}
              />
              <Raw value={r.capacity} title={t("projects.col_detail")} />
            </details>
          )}
        </div>
      ))}
      {list(data.attempts).some((a) => a.biased) && (
        <p className="text-amber-900 dark:text-amber-300">{t("casebook.biased")}</p>
      )}
      {!!list(data.attempts).length && (
        <details>
          <summary className="cursor-pointer">
            {t("desk.attempts")} · {list(data.attempts).length}
          </summary>
          {list(data.attempts).map((a, i) => (
            <p key={i} className="border-b py-1">
              {a.name === "default" ? t("casebook.baseline") : fmt(a.name ?? a.candidate)} ·{" "}
              {a.status ? label(a.status) : fmt(a.score)} {a.chosen === true ? "✓" : ""}
              {a.test_start != null && (
                <span>
                  {" "}
                  · {fmt(a.test_start).slice(0, 10)} – {fmt(a.test_end).slice(0, 10)}
                </span>
              )}
            </p>
          ))}
          <Raw value={data.attempts} title={t("projects.col_detail")} />
        </details>
      )}
    </div>
  );
}
function Trail({ row }: { row: Data }) {
  const { t } = useTranslation();
  return list(row.trace).length ? (
    <details>
      <summary className="cursor-pointer">{t("casebook.trail")}</summary>
      {list(row.trace).map((d) => (
        <details className="my-2 border-s ps-2" key={String(d.day)}>
          <summary className="cursor-pointer">
            {fmt(d.day)} · {t("casebook." + d.action, { defaultValue: fmt(d.action) })}
          </summary>
          <SessionDetails day={d} />
        </details>
      ))}
    </details>
  ) : null;
}

function SessionDetails({ day }: { day: Data }) {
  const { t } = useTranslation();
  const conditions = obj(day.conditions),
    limits = obj(day.limits);
  const weights = obj(day.weights ?? obj(day.targets).weights);
  const orders = list(day.orders);
  const symbols = new Set([...Object.keys(limits), ...Object.keys(conditions), ...Object.keys(weights)]);
  return (
    <div className="my-2 space-y-2">
      <div className="text-xs leading-5 text-muted-foreground">
        {day.input_through != null && (
          <p>
            {t("casebook.as_of")} · {fmt(day.input_through)}
          </p>
        )}
        <p>
          {t("casebook.decided")} · {displayDate(fmt(day.decided))}
        </p>
        <p>
          {t("casebook.commitment")} · {displayDate(fmt(day.commitment))}
        </p>
      </div>
      {symbols.size > 0 && (
        <div className="max-h-64 overflow-auto">
          <Table
            head={[
              t("casebook.symbol"),
              t("casebook.condition"),
              t("casebook.targetWeight"),
              t("casebook.constraints"),
            ]}
            rows={[...symbols].map((symbol) => [
              symbol,
              conditions[symbol] === true
                ? t("inbox.matched")
                : conditions[symbol] === false
                  ? t("casebook.not_triggered")
                  : "—",
              fmt(weights[symbol], true),
              limits[symbol] ? t("casebook." + limits[symbol], { defaultValue: "—" }) : "—",
            ])}
          />
        </div>
      )}
      {!!orders.length && (
        <Table
          head={[t("casebook.symbol"), t("paper.side"), t("casebook.orderQty"), t("paper.price")]}
          rows={orders.map((o) => [
            fmt(o.symbol),
            t("paper." + o.side, { defaultValue: fmt(o.side) }),
            fmt(o.filled ?? 0) + " / " + fmt(o.qty),
            fmt(o.price),
          ])}
        />
      )}
      <Raw value={day} title={t("casebook.viewDetails")} />
    </div>
  );
}

function taskLabel(key: string) {
  const labels: Record<string, string> = {
    "34": "impactLabel",
    "01": "factsChange",
    "05": "review",
    "03": "shadow",
    "18_complete": "coverage",
    "18_missing": "gap",
    "18_stale": "observed",
    "21_sign": "direction",
    "21_issuer": "subject",
    "21_supported": "claims",
    "21_quote": "quoteCheck",
    "21_missing": "noEvidence",
  };
  return labels[key] ?? key;
}
export function Observed({ value }: { value: Data }) {
  const label = useResearchLabel();
  const { t } = useTranslation();
  if (value.summary && value.paired && typeof value.paired === "object") {
    const rows = Object.entries(obj(value.summary)).map(([name, row]) => ({
        name,
        row: obj(row),
      })),
      paired = Object.entries(obj(value.paired));
    const { team, single } = obj(value.summary);
    const allCorrect =
      paired.length > 0 && rows.length > 0 && rows.every((r) => r.row.correct === paired.length);
    const noGain = paired.length > 0 && Number(obj(team).correct) <= Number(obj(single).correct);
    return (
      <div className="space-y-2">
        {(allCorrect || noGain) && (
          <p className="text-base font-semibold">
            {allCorrect ? t("casebook.sameScore", { n: paired.length }) : t("casebook.noTeamGain")}
          </p>
        )}
        {paired.length > 0 && (
          <div className="space-y-4 py-3">
            {rows.map(({ name, row }) => (
              <div key={name}>
                <div className="flex flex-wrap justify-between gap-1 text-sm">
                  <span>{t("casebook." + name, { defaultValue: name })}</span>
                  <b>
                    {t("casebook.scoreLine", {
                      ok: Number(row.correct),
                      n: paired.length,
                    })}
                  </b>
                </div>
                <div className="my-1.5 h-1.5 rounded-full bg-muted">
                  <div
                    className="h-full rounded-full bg-teal-600 dark:bg-teal-400"
                    style={{
                      width: (100 * Number(row.correct)) / paired.length + "%",
                    }}
                  />
                </div>
                <p className="text-muted-foreground">
                  {t("casebook.errors")} {fmt(row.errors)} · {t("casebook.missed")} {fmt(row.missed)} ·{" "}
                  {Number(row.seconds).toFixed(1)} s · {row.cny != null ? "¥" : "$"}
                  {Number(row.cny ?? row.usd).toFixed(3)}
                </p>
              </div>
            ))}
          </div>
        )}
        <details>
          <summary className="cursor-pointer text-muted-foreground">
            {t("casebook.answered")} · {t("casebook.errors")} · {t("casebook.estimate")}
          </summary>
          <Table
            head={[
              t("casebook.arms"),
              t("casebook.answered"),
              t("casebook.errors"),
              t("casebook.missed"),
              "s",
              rows[0]?.row.cny != null ? "CNY" : "USD",
            ]}
            rows={rows.map(({ name, row }) => [
              t("casebook." + name, { defaultValue: name }),
              fmt(row.answered) + " · " + fmt(row.coverage, true),
              fmt(row.errors) + " · " + fmt(row.error_rate, true),
              fmt(row.missed),
              fmt(row.seconds),
              fmt(row.cny ?? row.usd),
            ])}
          />
        </details>

        {Object.entries(obj(value.not_evaluable)).map(([key, arms]) => (
          <p className="text-amber-900 dark:text-amber-300" key={key}>
            {t("casebook.excluded")} · {t("casebook." + taskLabel(key), { defaultValue: key })} ·{" "}
            {Array.isArray(arms)
              ? arms.map((arm) => t("casebook." + arm, { defaultValue: fmt(arm) })).join(" / ")
              : fmt(arms)}
          </p>
        ))}
        {paired.map(([key, group]) =>
          Object.entries(obj(group))
            .filter(([, v]) => obj(v).outcome !== "pass")
            .map(([arm, v]) => (
              <p key={key + arm} className="text-amber-900 dark:text-amber-300">
                {t("casebook." + arm, { defaultValue: arm })} ·{" "}
                {t(obj(v).outcome === "miss" ? "casebook.missed" : "casebook.errors")} ·{" "}
                {t("casebook." + taskLabel(key), { defaultValue: key })}
              </p>
            )),
        )}
      </div>
    );
  }
  if (value.paper && typeof value.paper === "object") {
    const paper = obj(value.paper);
    return (
      <>
        <Observed value={{ ...value, paper: null }} />
        <Table
          head={[t("casebook.claimed"), t("casebook.strict"), t("casebook.alternativeTest")]}
          rows={[
            [
              fmt(paper.claimed, true),
              fmt(obj(paper.strict).total_return, true),
              fmt(obj(paper.alternative).total_return, true),
            ],
          ]}
        />
        {Array.isArray(paper.missing) && paper.missing.length > 0 && (
          <p className="text-amber-900 dark:text-amber-300">
            {t("casebook.missing")} ·{" "}
            {paper.missing.map((k) => label(k === "missing" ? "gap" : k)).join(", ")}
          </p>
        )}
      </>
    );
  }
  if (value.original && typeof value.original === "object")
    return (
      <Table
        head={[
          t("casebook.factors"),
          t("projects.col_return"),
          t("projects.col_drawdown"),
          t("runDetail.turnover"),
        ]}
        rows={["original", "added", "delta"].map((k, i) => {
          const row = obj(value[k]);
          return [
            [t("casebook.base"), "+ " + t("casebook.candidate"), t("casebook.changeValue")][i],
            ...["total_return", "drawdown"].map((field) =>
              i === 2 && typeof row[field] === "number"
                ? (row[field] * 100).toLocaleString(undefined, {
                    maximumFractionDigits: 2,
                  }) +
                  " " +
                  t("casebook.pp")
                : fmt(row[field], true),
            ),
            fmt(row.turnover),
          ];
        })}
      />
    );
  if (list(value.buckets).length)
    return (
      <Table
        head={[t("casebook.probability"), t("casebook.sampleCount"), t("casebook.frequency")]}
        rows={list(value.buckets).map((b) => [
          fmt(b.lower, true) + " – " + fmt(b.upper, true),
          fmt(b.count),
          fmt(b.frequency, true),
        ])}
      />
    );
  if (list(value.selected).length)
    return (
      <Table
        head={[t("casebook.statPeriod"), t("casebook.published"), t("casebook.vintage"), t("casebook.value")]}
        rows={list(value.selected).map((r) => [
          fmt(r.period),
          displayDate(fmt(r.published)),
          label(r.vintage === "revision" ? "revisedData" : r.vintage),
          fmt(r.value),
        ])}
      />
    );
  if (value.delta != null && typeof value.original === "number")
    return (
      <Table
        head={[t("casebook.original"), t("casebook.replacement"), t("casebook.changeValue")]}
        rows={[[fmt(value.original, true), fmt(value.candidate, true), fmt(value.delta, true)]]}
      />
    );
  return null;
}

export function NoteResearch({ schema, text, idea }: { schema: string; text: string; idea: string | null }) {
  const { t } = useTranslation();
  const label = useResearchLabel();
  let doc: Data;
  try {
    doc = obj(JSON.parse(text));
  } catch {
    return <pre className="overflow-auto whitespace-pre-wrap">{text}</pre>;
  }
  const input = obj(doc.input);
  return (
    <div className="space-y-2 text-xs [overflow-wrap:anywhere]">
      {schema === "event-forecast/v1" && (
        <>
          <b>{fmt(input.event)}</b>
          <p>
            {t("casebook.probability")} {fmt(input.probability, true)} · {t("casebook.marketPrice")}{" "}
            {fmt(input.market, true)}
          </p>
          <p>
            {fmt(input.rule)} · {displayDate(fmt(input.closes))}
          </p>
        </>
      )}
      {schema === "event-outcome/v1" && (
        <p>
          {t("casebook.result")} · {label("option_" + input.result)} · {fmt(input.source)}
        </p>
      )}
      {schema === "macro-vintages/v1" && (
        <p>
          {fmt(input.series)} · {fmt(input.definition)} · {fmt(input.unit)} · {displayDate(fmt(input.as_of))}
        </p>
      )}
      {schema === "forward-pair/v1" && (
        <p>
          {fmt(input.start)} – {fmt(input.end)} · {t("casebook.min_sessions")} {fmt(input.min_sessions)} ·{" "}
          {t("casebook.margin")} {fmt(input.margin, true)}
        </p>
      )}
      {schema === "data-coverage/v1" && (
        <p>
          {fmt(input.symbol)} · {fmt(input.start)} – {fmt(input.end)} · {t("casebook.gap")}{" "}
          {list(obj(doc.result).gaps).length}
        </p>
      )}
      {schema === "filing-section/v1" && (
        <p>
          {fmt(input.subject)} · {fmt(input.section)} · {fmt(input.excerpt)}
        </p>
      )}
      {(schema === "research-watch/v1" || schema === "watch-day/v1") && (
        <>
          <b>{fmt(doc.day ?? doc.rule)}</b>
          {["members", "added", "removed"].map((k) => (
            <p key={k}>
              {label(k)} · {Array.isArray(doc[k]) ? doc[k].join(", ") || "—" : "—"}
            </p>
          ))}
        </>
      )}
      {schema === "thesis-case/v1" && (
        <>
          <p className="text-sm font-medium">{fmt(input.claim)}</p>
          <p>
            {t("casebook.alternative")} · {fmt(input.alternative)}
          </p>
          {list(input.evidence_refs).map((e, i) => (
            <blockquote key={i} className="border-s-2 ps-2">
              <a
                href={
                  "?idea=" +
                  encodeURIComponent(idea ?? "") +
                  "&revision=" +
                  encodeURIComponent(String(e.revision))
                }
                className="underline"
              >
                {fmt(e.locator)}
              </a>
              　{fmt(e.quote)}
            </blockquote>
          ))}
        </>
      )}
      {schema === "financial-facts/v1" &&
        list(doc.facts).map((f, i) => (
          <p key={i}>
            {label(f.metric)} · {fmt(f.period_end ?? f.as_of_date)} ·{" "}
            {typeof f.scope === "string" && f.scope && <span>{f.scope === "consolidated" ? label(f.scope) : f.scope} · </span>}
            {source({
              ...f,
              source: list(doc.sources).find((s) => s.id === f.source_id) ?? null,
            })}
          </p>
        ))}
      {(schema === "thesis-review/v1" || schema === "disclosure-comparison/v1") && (
        <ReviewResults value={doc} />
      )}
      {doc.valuation != null && <Valuation value={obj(doc.valuation)} />}
      {doc.result != null && <Observed value={obj(doc.result)} />}
      <Raw title={t("projects.col_detail")} value={doc} />
    </div>
  );
}

export function HistoryAudit({ value }: { value: unknown }) {
  const { t } = useTranslation();
  return (
    <details open>
      <summary className="cursor-pointer font-medium">{t("casebook.auditResults")}</summary>
      {Object.entries(obj(value as Field)).map(([k, files]) => (
        <div key={k} className="rounded bg-muted/60 p-2 my-2">
          <b>{k === "cutoff" ? t("casebook.cutoffCheck") : t("casebook.startCheck")}</b>
          {Object.entries(obj(files)).map(([file, v]) => {
            const m = obj(v),
              change = obj(m.first_change),
              flip = obj(m.first_flip);
            const target = file === "target_positions.csv";
            return (
              <div key={file} className="my-1">
                <p>
                  {target ? t("casebook.targetWeight") : t("projects.col_signal")} ·{" "}
                  {change.day ? (
                    <strong>
                      {fmt(change.day)} {fmt(change.symbol)} · {fmt(change.full, target)} →{" "}
                      {fmt(change.changed, target)}
                    </strong>
                  ) : m.samples ? (
                    t("casebook.unchanged")
                  ) : (
                    t("casebook.missing")
                  )}
                </p>
                <p className="text-muted-foreground">
                  n = {fmt(m.samples)} · {fmt(m.start)} – {fmt(m.end)} · {t("casebook.maxDiff")} {fmt(m.max_delta, target)}
                  {m.different_samples != null && <> · {t("casebook.differentSamples")} {fmt(m.different_samples)}
                    {obj(m.last_change).day != null && <> · {t("casebook.lastDifference")} {fmt(obj(m.last_change).day)}</>}
                  </>}
                  {flip.day != null && " · " + t("casebook.firstFlip") + " " + fmt(flip.day)}
                </p>
              </div>
            );
          })}
        </div>
      ))}
      <Raw value={value} title={t("projects.col_detail")} />
    </details>
  );
}
