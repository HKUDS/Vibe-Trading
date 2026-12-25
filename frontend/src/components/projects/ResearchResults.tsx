import { useTranslation } from "react-i18next";
import type { ReactNode } from "react";
import { type Data, type Field, list, obj } from "./researchInputs";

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
      {Array.isArray(value.gaps) &&
        value.gaps.map((g) => (
          <p key={String(g)} className="text-warning">
            {String(g)}
          </p>
        ))}
      {paths.length > 0 && (
        <>
          <p className="text-muted-foreground">DCF · WACC {fmt(value.wacc, true)}</p>
          <Table
            head={[
              t("researchLab.scenario"),
              t("casebook.share"),
              "Δ",
              t("casebook.explicit"),
              t("casebook.terminal"),
              t("casebook.equity"),
            ]}
            rows={paths.map((p) => [
              <span>
                {String(p.id)}
                <span className="block text-[10px] text-muted-foreground">
                  {(p.values as number[]).map((v) => fmt(v, true)).join(" / ")}
                </span>
              </span>,
              <b>{fmt(p.per_share)}</b>,
              <span className={Number(p.delta) < 0 ? "text-warning" : "text-success"}>{fmt(p.delta)}</span>,
              fmt(p.explicit),
              fmt(p.terminal),
              fmt(p.equity),
            ])}
          />
          {paths.some((p) => Math.abs(Number(p.terminal)) > Math.abs(Number(p.explicit))) && (
            <p className="border-s-2 border-warning ps-2 text-muted-foreground">{t("casebook.duration")}</p>
          )}
          <details>
            <summary className="cursor-pointer font-medium">EBIT · FCFF</summary>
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
      {impact.delta != null && (
        <p className="rounded-md bg-muted p-2">
          {bridge.A != null ? "C − B" : "B − A"} · {fmt(impact.delta)}　{t("casebook.explicit")}{" "}
          {fmt(impact.explicit)}　{t("casebook.terminal")} {fmt(impact.terminal)}　{t("casebook.equity")}{" "}
          {fmt(impact.equity)}
        </p>
      )}
      {bridge.A != null && (
        <Table
          head={["A", "B", "C", "B − A", "C − B", "C − A"]}
          rows={[["A", "B", "C", "facts", "assumptions", "total"].map((k) => fmt(bridge[k]))]}
        />
      )}
    </div>
  );
}
function source(f: Data) {
  const s = obj(f.source);
  return (
    <span>
      {fmt(f.value)} {String(f.currency ?? "")} {String(f.unit ?? "")}{" "}
      {typeof s.url === "string" && (
        <a className="underline" href={s.url} target="_blank" rel="noreferrer">
          {String(f.source_section)} ↗
        </a>
      )}
    </span>
  );
}
export function ReviewResults({ value }: { value: Data }) {
  const { t } = useTranslation();
  const aligned = obj(value.alignment),
    test = obj(aligned.test),
    comparison = obj(value.comparison);
  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">
        {t("casebook.review")} · {t("casebook." + test.outcome, { defaultValue: String(test.outcome) })}
      </p>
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
              head={[t("projects.col_type"), "A", "B", "Δ"]}
              rows={items.map((r) => [
                String(obj(r.new).metric) + " · " + fmt(obj(r.new).period_end ?? obj(r.new).as_of_date),
                source(obj(r.old)),
                source(obj(r.new)),
                fmt(r.issue ?? r.delta),
              ])}
            />
          </details>
        ) : null;
      })}
      {list(comparison.matrix).length > 0 && (
        <details>
          <summary className="cursor-pointer">{t("casebook.peers")}</summary>
          {list(comparison.matrix).map((m, i) => (
            <div key={i}>
              <p className="py-2 text-muted-foreground">{(m.identity as string[]).join(" · ")}</p>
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
            {String(s.section)} · {String(s.issuer)}
          </summary>
          {list(s.changes).map((r, j) => (
            <div key={j} className="my-2 border-s-2 ps-2">
              <b>{String(r.kind)}</b>
              {(["old", "new"] as const).map(
                (k, n) =>
                  r[k] && (
                    <p key={k}>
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
          {String(c.status)} · {String(obj(c.claim).quote)}
        </p>
      ))}
      <details>
        <summary className="cursor-pointer">{t("casebook.announcements")}</summary>
        {list(comparison.announcements).map((a, i) => (
          <div key={i}>
            <b>{(a.identity as string[]).join(" · ")}</b>
            {list(a.history).map((f, j) => (
              <p key={j}>
                {fmt(obj(f.source).available_at)} · {String(f.stage ?? "final")}{" "}
                {Array.isArray(f.range) && f.range.join("–")} {source(f)}
              </p>
            ))}
          </div>
        ))}
      </details>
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
export function Stages({ data }: { data: Data }) {
  const { t } = useTranslation();
  const rows = list(data.stages);
  return (
    <div className="space-y-3">
      <p className="text-muted-foreground">{t("casebook.independent")}</p>
      {["backtest", "holdout", "shadow"].map((stage) => {
        const selected = rows.filter((r) => r.stage === stage && !r.reason);
        return (
          <section key={stage}>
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
                  · {fmt(r.source)}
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
                  <p className="break-all text-warning">
                    {t("casebook.overlap")} · {r.overlaps.join(", ")}
                  </p>
                )}
                {list(r.coverage).map((c) => (
                  <p className={c.comparable ? "" : "text-warning"} key={String(c.symbol)}>
                    {fmt(c.symbol)} · {t("casebook.coverage")} · {fmt(c.last)} · Δ {list(c.gaps).length}
                  </p>
                ))}
                {!!r.bundle && (
                  <button type="button" className="underline" onClick={() => download(r.bundle)}>
                    {t("casebook.bundle")}
                  </button>
                )}
                <Trail row={r} />
                <Raw title={t("projects.paperVersion") + " · " + String(r.version).slice(0, 10)} value={r} />
              </div>
            ))}
          </section>
        );
      })}
      {rows.some((r) => r.reason) && (
        <details open>
          <summary className="cursor-pointer font-medium text-warning">{t("casebook.excluded")}</summary>
          {rows
            .filter((r) => r.reason)
            .map((r, i) => (
              <div className="break-all border-b py-2" key={i}>
                {t("casebook." + r.stage, { defaultValue: String(r.stage) })} ·{" "}
                {t("casebook." + r.reason, { defaultValue: String(r.reason) })} · {fmt(r.source)}
                <Trail row={r} />
              </div>
            ))}
        </details>
      )}
      {rows.map((r, i) => (
        <div key={i}>
          {r.history_audit != null && <Raw value={r.history_audit} title={t("casebook.audit")} />}
          {r.capacity != null && <Raw value={r.capacity} title={t("casebook.capacity")} />}
        </div>
      ))}
      {list(data.attempts).some((a) => a.biased) && <p className="text-warning">{t("casebook.biased")}</p>}
      <Raw value={data.attempts} title={t("desk.attempts") + " · " + list(data.attempts).length} />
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
          <p>
            {fmt(d.decided)} → {fmt(d.commitment)}
          </p>
          {d.conditions != null && (
            <Raw title={t("casebook.condition") + " · " + fmt(d.input_through)} value={d.conditions} />
          )}
          {!!list(d.constraints).length && <Raw value={d.constraints} title={t("casebook.constraints")} />}
          <Raw value={d.targets} title={t("projects.col_signal")} />
          {list(d.orders).map((o, i) => (
            <p key={i}>
              {fmt(o.symbol)} · {fmt(o.side)} · {fmt(o.filled)} / {fmt(o.qty)} @ {fmt(o.price)} ·{" "}
              {fmt(o.reason_code ?? o.status)}
            </p>
          ))}
        </details>
      ))}
    </details>
  ) : null;
}

export function Observed({ value }: { value: Data }) {
  const { t } = useTranslation();
  if (value.paper && typeof value.paper === "object") {
    const paper = obj(value.paper);
    return (
      <>
        <Observed value={{ ...value, paper: null }} />
        <Table
          head={[t("casebook.claimed"), t("casebook.strict"), t("casebook.alternative")]}
          rows={[
            [
              fmt(paper.claimed, true),
              fmt(obj(paper.strict).total_return, true),
              fmt(obj(paper.alternative).total_return, true),
            ],
          ]}
        />
        {Array.isArray(paper.missing) && paper.missing.length > 0 && (
          <p className="text-warning">
            {t("casebook.missing")} · {paper.missing.join(", ")}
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
            [t("casebook.base"), "+ " + t("casebook.candidate"), "Δ"][i],
            fmt(row.total_return, true),
            fmt(row.drawdown, true),
            fmt(row.turnover),
          ];
        })}
      />
    );
  if (list(value.buckets).length)
    return (
      <Table
        head={[t("casebook.probability"), "n", t("casebook.frequency")]}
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
        head={[t("casebook.period_end"), t("casebook.published"), t("casebook.vintage"), t("casebook.value")]}
        rows={list(value.selected).map((r) => [
          fmt(r.period),
          fmt(r.published),
          fmt(r.vintage),
          fmt(r.value),
        ])}
      />
    );
  if (value.delta != null && typeof value.original === "number")
    return (
      <Table
        head={["A", "B", "Δ"]}
        rows={[[fmt(value.original, true), fmt(value.candidate, true), fmt(value.delta, true)]]}
      />
    );
  return null;
}

export function NoteResearch({ schema, text, idea }: { schema: string; text: string; idea: string | null }) {
  const { t } = useTranslation();
  let doc: Data;
  try {
    doc = obj(JSON.parse(text));
  } catch {
    return <pre className="overflow-auto whitespace-pre-wrap">{text}</pre>;
  }
  const input = obj(doc.input);
  return (
    <div className="space-y-2 text-xs [overflow-wrap:anywhere]">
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
                {fmt(e.locator)} · {fmt(e.revision)}
              </a>
              　{fmt(e.quote)}
            </blockquote>
          ))}
        </>
      )}
      {schema === "financial-facts/v1" &&
        list(doc.facts).map((f, i) => (
          <p key={i}>
            {fmt(f.metric)} · {fmt(f.period_end ?? f.as_of_date)} ·{" "}
            {source({ ...f, source: list(doc.sources).find((s) => s.id === f.source_id) ?? null })}
          </p>
        ))}
      {schema === "thesis-review/v1" && <ReviewResults value={doc} />}
      {doc.valuation != null && <Valuation value={obj(doc.valuation)} />}
      {doc.result != null && <Observed value={obj(doc.result)} />}
      <Raw title={t("projects.col_detail")} value={doc} />
    </div>
  );
}
