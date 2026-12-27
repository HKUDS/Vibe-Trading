import { SelectionDraft } from "./SelectionDraft";
import { useTranslation } from "react-i18next";
import { Ledger, useLabels } from "../portfolio/ReviewLedger";
import { list, modeFor, obj, type Data, type DocumentRow, type Mode } from "./researchInputs";

export const experimentModes = [
  "feed",
  "basket",
  "stream",
  "annotation",
  "attributionReview",
  "recoverTrial",
  "panel",
  "rulebook",
  "panelTrial",
  "panelPaper",
  "batch",
  "wrapup",
  "workflow",
  "relations",
  "rolling",
  "sequence",
  "grid",
  "reaction",
  "quarter",
  "explain",
  "divergence",
  "guidance",
  "consensus",
  "trainedModel",
  "modelPair",
  "factorSearch",
  "news",
  "ownership",
  "theme",
  "borrow",
  "pause",
  "recall",
  "impact",
  "recommend",
  "sheetImport",
];
const button = "rounded-md border bg-background px-3 py-2 text-sm hover:bg-muted";
export const sourceHref = (value: unknown) => {
  if (typeof value !== "string") return undefined;
  try {
    const text = value.trim();
    const match = text.match(/(?:^|\s)(https:\/\/\S+)$/i);
    if (!match || (text.match(/:\/\//g) ?? []).length !== 1) return undefined;
    const url = new URL(match[1]);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : undefined;
  } catch { return undefined; }
};

export function Experiment({
  current,
  project,
  idea,
  begin,
  select,
}: {
  current: DocumentRow;
  project?: string;
  idea: string;
  begin: (mode: Mode, initial?: Data) => void;
  select: (revision: string) => void;
}) {
  const { t } = useTranslation();
  const label = useLabels();
  const mode = modeFor(current.schema);
  if (!mode || mode === "annotation" || !experimentModes.includes(mode)) return null;
  const input = obj(current.document.input),
    result = obj(current.document.result),
    rows = list(result.rows);
  const resume = current.revision;
  const refs = [
    result.review,
    result.forecast,
    result.actual_revision,
    result.previous,
    result.resume,
    ...(mode === "pause" ? [obj(result.basis).revision, obj(result.basis).rule] : []),
    ...(mode === "modelPair" ? rows.map((r) => r.revision) : []),
  ];
  return (
    <div className="space-y-3">
      {["modelPair", "trainedModel", "borrow", "pause", "factorSearch"].includes(mode) && (
        <p className="text-muted-foreground">{label("sampleHint")}</p>
      )}
      <Ledger
        rows={[input]}
        columns="instrument symbol metric mode weight day revision period_start period_end currency definition source as_of features label through start end budget"
      />
      <Ledger
        scope={["factorSearch", "recall", "impact", "ownership", "guidance", "consensus"].includes(mode) ? mode : undefined}
        rows={[result]}
        columns="status version reason samples failures buys sells fees members actual_raw actual_unit actual comparison_unit actual_issue latest inside outcome previous holdout_start selected"
      />
      {mode === "news" && <>
        {sourceHref(input.source) && <a className="break-all text-primary underline" href={sourceHref(input.source)}
          target="_blank" rel="noopener noreferrer">{label("source")} ↗</a>}
        <Ledger scope="news" rows={list(result.editions).map((r) => ({...r, published: r.published || r.published_date || null}))}
          columns="version status published received excerpt" />
        <Ledger scope="news" rows={rows} columns="as_of observed reconstruction" />
        <Ledger rows={list(result.gaps).map((r) => ({...r, reason: "unknown", published: r.published_date}))}
          columns="version reason published" />
      </>}
      {mode === "ownership" && (
        <>
          <Ledger scope="ownership" rows={rows} columns="accession day action quantity price eligible kind code owners source" />
          <div className="flex flex-wrap gap-2 text-sm">
            {[...new Set(rows.map((r) => r.source))]
              .filter((source): source is string =>
                typeof source === "string" &&
                /^https:\/\/www\.sec\.gov\/Archives\/edgar\/data\/\d+\/\d{18}\/$/.test(source),
              )
              .map((source) => (
                <a key={source} className="break-all text-primary underline" href={source}
                  target="_blank" rel="noopener noreferrer">
                  {label("source")} · {String(rows.find((r) => r.source === source)?.accession)} ↗
                </a>
              ))}
          </div>
        </>
      )}
      {mode === "borrow" && (
        <Ledger
          rows={rows.map((r) => ({ ...r, impact_cost: r.impact, requested: r.target }))}
          columns="day requested available rate recalled shares quantity fee impact_cost reason gaps"
        />
      )}
      {mode === "theme" && (
        <>
          <Ledger scope="theme" rows={list(result.history).map((record, index, history) => {
            const current = Array.isArray(record.members) ? record.members : [];
            const prior = history[index - 1]?.members;
            const before = Array.isArray(prior) ? prior : [];
            const day = String(record.day);
            const incomplete = obj(result.missing_by_day)[day] ??
              (Number(result.count) > rows.length ? null : rows
                .filter((r) => String(r.as_of).slice(0, 10) === day && r.status === "missing")
                .map((r) => r.symbol));
            return { day, members: current, incomplete, added: current.filter((v) => !before.includes(v)),
              removed: before.filter((v) => !current.includes(v)) };
          })} columns="day members incomplete added removed" />
          <Ledger scope="theme" rows={rows} columns="as_of symbol status values missing failed" />
          <button className={button} onClick={() => begin("watch", { theme: resume, rule: "" })}>
            {t("casebook.watch")}
          </button>
          <button className={button} type="button" onClick={() => begin("factorSearch", { theme: resume })}>
            {t("casebook.factorSearch")}
          </button>
        </>
      )}
      {mode === "pause" && (
        <>
          {!!result.basis && <>
            <p>{label("basketNavBasis")}</p>
            <Ledger scope="basket" rows={[obj(result.basis)]} columns="account version scope through currency" />
          </>}
          <Ledger scope={result.basis ? "pauseWeight" : "pauseOutcome"} rows={rows} columns="day status reasons current target allowed nav" />
          {!result.basis && <button
            className={button}
            onClick={() =>
              begin(mode, {
                ...obj(result.rules),
                resume,
                days: [
                  {
                    nav: null,
                    current: null,
                    target: null,
                    valid: true,
                    ...list(input.days).slice(-1)[0],
                    day: "",
                  },
                ],
              })
            }
          >
            {label("resume")}
          </button>}
        </>
      )}
      {mode === "guidance" && (
        <button type="button" className={button} onClick={() =>
          begin("recall", { revision: resume, as_of: "now", query: input.metric })}>
          {label("recall")}
        </button>
      )}
      {mode === "recall" && <Ledger scope="recall" rows={rows} columns="as_of idea claim quote outcome matched revision" />}
      {mode === "impact" && (
        <>
          <Ledger rows={rows} columns="at metric value quote source revision" />
          <Ledger scope="impact" rows={list(result.checks)} columns="metric op value actual matched" />
          <Ledger scope="impact" rows={list(result.affected)} columns="idea revision claim features" />
          <Ledger rows={[result]} columns="decay receipt holdings" />
          {Boolean(result.portfolio) && <Ledger rows={[obj(result.portfolio)]} columns="paper_account as_of snapshot_id" />}
          <Ledger rows={list(result.indirect)} columns="fund weight source as_of available_at" />
          <Ledger rows={list(result.residual)} columns="id fund reason usd" />
          <Ledger rows={list(result.watch)} columns="rule scope revision" />
        </>
      )}
      {["news", "ownership", "guidance", "consensus"].includes(mode) && (
        <button
          type="button"
          className={button}
          onClick={() =>
            begin("impact", {
              instrument: input.instrument,
              as_of: new Date().toISOString(),
              revisions: [resume],
              logic: "all",
              tests: [
                {
                  metric:
                    mode === "news"
                      ? "editions"
                      : mode === "ownership"
                        ? "buys"
                        : mode === "consensus"
                          ? input.metric
                          : "low",
                  op: "ge",
                  value: 0,
                },
              ],
            })
          }
        >
          {label("impact")}
        </button>
      )}
      {mode === "guidance" && (
        <>
          {result.historical_ready === false && <p className="text-warning">{label("receiptOnly")}</p>}
          <Ledger scope="passages" rows={rows.map(p => ({ ...p, published: p.published || p.published_date,
            occurred: p.occurred || p.occurred_date, retrieved: p.received }))}
            columns="event revision occurred published retrieved time_issue reader_check speaker role bounds change reason" />
          {rows.map((r) => {
            const p = list(input.passages)[Number(r.index)],
              quote = String(r.quote ?? ""),
              text = String(p.excerpt ?? "");
            const pos = quote && (!r.reader_check || ["provided_excerpt", "verified"].includes(String(r.reader_check)))
              ? text.indexOf(quote) : -1;
            // Some transcripts identify the publisher in source and prefix the locator with the official URL.
            const href = sourceHref(p.source) || sourceHref(String(p.locator || "").split(/\s+;\s+/, 1)[0]);
            return (
              <details key={resume + ":" + r.index} className="min-w-0 border-s-2 ps-2"
                open={new URLSearchParams(window.location.search).get("passage") === String(r.index) || undefined}>
                <summary className="cursor-pointer text-sm text-primary">
                  {String(r.event)} · {String(r.speaker)} · {String(r.locator || p.locator || "—")} · {String(p.source)}
                </summary>
                {href && <a href={href} target="_blank" rel="noopener noreferrer"
                  className="break-all text-primary underline">{href} ↗</a>}
                <blockquote className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap p-2 text-sm">
                  {pos < 0 ? (
                    text
                  ) : (
                    <>
                      {text.slice(0, pos)}
                      <mark>{quote}</mark>
                      {text.slice(pos + quote.length)}
                    </>
                  )}
                </blockquote>
                {project && <SelectionDraft project={project} path={"/projects/" + project + "?" +
                  new URLSearchParams({ idea, revision: resume, passage: String(r.index) })}
                  value={{ schema: current.schema, idea_id: idea, revision: resume, index: Number(r.index),
                    instrument: input.instrument, metric: input.metric, period_end: input.period_end,
                    passage: p, reader_check: r.reader_check ?? "provided_excerpt" }} />}
              </details>
            );
          })}
        </>
      )}
      {mode === "consensus" && <>
        <p>{label("suppliedEstimate")}</p>
        <Ledger
          scope="consensus"
          rows={list(input.rows).filter(
            (row) => Date.parse(String(row.retrieved)) <= Date.parse(String(input.as_of)),
          )}
          columns="vintage published retrieved value"
        />
        <Ledger scope="consensus" rows={rows} columns="as_of observed reconstruction gaps" />
      </>}
      {mode === "trainedModel" && (
        <>
          <Ledger rows={rows} columns="at value" />
          {Boolean(result.model) && (
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={button}
                onClick={() =>
                  begin(mode, {
                    revision: resume,
                    features: input.features,
                    predict: list(input.predict).length ? input.predict : [
                      { at: "", values: Array.isArray(input.features) ? input.features.map(() => null) : [] },
                    ],
                  })
                }
              >
                {label("reload")}
              </button>
              <button
                type="button"
                className={button}
                onClick={() => begin(mode, { ...input, previous: resume })}
              >
                {label("retrain")}
              </button>
            </div>
          )}
        </>
      )}
      {mode === "modelPair" && (
        <>
          <Ledger rows={rows} columns="revision calls total_return drawdown fees eligible" />
          {rows.map((r) => (
            <div key={String(r.revision)}>
              <h4 className="font-semibold">{String(r.revision)}</h4>
              {Boolean(r.eligible) && (
                <button
                  type="button"
                  className={button}
                  onClick={() =>
                    begin("pause", {
                      pair: resume,
                      model: r.revision,
                      losses: 2,
                      drawdown: 0.05,
                      cooldown: 2,
                      decay: false,
                    })
                  }
                >
                  {label("pause")}
                </button>
              )}
              <Ledger
                rows={list(r.rows)}
                columns="day cutoff state score target quantity price shares fee nav drawdown"
              />
            </div>
          ))}
        </>
      )}
      {mode === "factorSearch" && (
        <>
          <Ledger scope="factorSearch" rows={list(result.attempts)} columns="round spec parent status score delta reason" />
          {result.status === "budget_exhausted" ? (
            <div className="flex flex-wrap gap-2">
              <button type="button" className={button} onClick={() => begin(mode, { resume, budget: 2 })}>
                {label("resume")}
              </button>
              <button
                type="button"
                disabled={!result.selected}
                className={button}
                onClick={() => begin(mode, { resume, finalize: true })}
              >
                {label("finalize")}
              </button>
            </div>
          ) : (
            <Ledger rows={[obj(result.holdout)]} columns="status reason score delta" />
          )}
        </>
      )}
      <div className="flex flex-wrap items-center gap-3 text-sm text-primary underline">
        {refs.filter(Boolean).map((r) => (
          <button type="button" key={String(r)} onClick={() => select(String(r))}>
            {String(r)}
          </button>
        ))}
        {["recall", "impact"].includes(mode) &&
          [...rows, ...list(result.affected), ...list(result.watch)]
            .filter((r) => r.idea && r.revision)
            .map((r, i) => (
              <a
                key={i}
                href={
                  "?idea=" +
                  encodeURIComponent(String(r.idea)) +
                  "&revision=" +
                  encodeURIComponent(String(r.revision))
                }
              >
                {String(r.revision)}
              </a>
            ))}
        <button type="button" onClick={() => begin(mode, input)}>
          {t("casebook.retryDraft")}
        </button>
        <a
          href={
            "/portfolio?idea=" +
            encodeURIComponent(idea) +
            "&revision=" +
            encodeURIComponent(resume) +
            "#review"
          }
        >
          {label("title")}
        </a>
      </div>
    </div>
  );
}
