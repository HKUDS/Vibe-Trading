import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { api, request, type ProjectIdea, type ProjectIdeaSummary } from "@/lib/api";
import { Ledger, useLabels } from "../portfolio/ReviewLedger";
import { list, obj, draft, is, modeFor, type Mode, type DocumentRow, type Data } from "./researchInputs";
const button =
  "inline-block rounded-md border bg-background px-3 py-2 text-sm hover:bg-muted max-w-full break-all disabled:opacity-50";
type Base = { idea: ProjectIdea; history: DocumentRow[] };
type Editor = { form: Data; change: (v: Data) => void };
export function DriverEditor({ form, change }: Editor) {
  const label = useLabels();
  return (
    <div className="flex flex-wrap gap-2">
      <select
        className={button}
        value={String(form.driver)}
        onChange={(e) => {
          const key = e.target.value,
            drivers = { ...obj(form.drivers) },
            values = drivers[key];
          drivers[String(form.driver)] = list(form.scenarios)[0]?.values || [];
          delete drivers[key];
          change({
            ...form,
            driver: key,
            drivers,
            test: { ...obj(form.test), metric: key },
            scenarios: list(form.scenarios).map((r) => ({ ...r, values: values || [] })),
          });
        }}
      >
        {["gross_margin", "revenue_growth", "capex_pct_revenue"].map((k) => (
          <option key={k} value={k}>
            {label(k)}
          </option>
        ))}
      </select>
      <button
        className={button}
        type="button"
        onClick={() => {
          const d = { ...form };
          if (d.inverse) delete d.inverse;
          else
            d.inverse = {
              price: null,
              currency: d.currency,
              scale: d.scale,
              diluted_shares: obj(d.dcf).diluted_shares ?? null,
              low: 0,
              high: 1,
            };
          change(d);
        }}
      >
        {form.inverse ? "− " : "+ "}
        {label("inverse")}
      </button>
    </div>
  );
}
export function panelSample() {
  const records: Data[] = [];
  for (const symbol of ["DEMO.US", "SPY.US"]) {
    const add = (kind: string, at: string, x: Data) =>
      records.push({
        symbol,
        security: symbol,
        kind,
        source: "Synthetic",
        version: "v" + records.length,
        day: at.slice(0, 10),
        published: at,
        received: at,
        ...x,
      });
    add("member", "2026-09-04T10:00Z", { member: true, sector: "Sample" });
    add("estimate", "2026-09-04T18:00Z", { unit: "USD", period: "2026-06-30", value: 95 });
    add("event", "2026-09-04T21:00Z", { unit: "flag", value: 1 });
    add("fundamental", "2026-09-08T14:00Z", { unit: "USD", period: "2026-06-30", value: 100 });
    add("estimate", "2026-09-08T15:00Z", { unit: "USD", period: "2026-06-30", value: 105 });
    for (let i = 0; i < 34; i++) {
      const day = new Date(Date.UTC(2026, 8, 4 + i, 20));
      if ([0, 6].includes(day.getUTCDay()) || i === 3) continue;
      const price = 100 + (i % 4);
      add("bar", day.toISOString(), {
        open: price,
        close: price,
        high: price + 2,
        low: price - 2,
        volume: 200000,
      });
    }
  }
  return records;
}
export function parsePanel(text: string) {
  const [header, ...lines] = text.trim().split(/\r?\n/);
  const keys = header.split(",");
  if (new Set(keys).size !== keys.length || !keys.includes("kind") || text.includes('"')) throw Error(header);
  return lines.map((line) => {
    const values = line.split(",");
    if (values.length !== keys.length) throw Error(line);
    return Object.fromEntries(
      keys.flatMap((k, i) => {
        const v = values[i].trim();
        if (!v) return [];
        if (k === "member" && !["true", "false"].includes(v)) throw Error(line);
        const x = ["value", "open", "high", "low", "close", "volume", "exit_return"].includes(k)
          ? Number(v)
          : k === "member"
            ? v === "true"
            : v;
        if (typeof x === "number" && !Number.isFinite(x)) throw Error(line);
        return [[k, x]];
      }),
    ) as Data;
  });
}

export function PanelEditor({
  idea,
  history,
  mode,
  form,
  change,
  fail,
}: Base & Editor & { mode: Mode; fail: (v: string) => void }) {
  const label = useLabels(mode),
    [progress, set] = useState("");
  const [parts, setParts] = useState<Data[]>([]);
  const chosen = (form.parts ?? []) as string[];
  useEffect(() => {
    if (mode !== "panel") return;
    let live = true;
    setParts([]);
    request<Data>("/api/projects/ideas/" + idea.idea_id + "/research?query=index")
      .then((index) => {
        if (live) setParts(list(index.documents).filter((r) =>
          r.idea_id === idea.idea_id && r.schema === "panel-part/v1"));
      })
      .catch((error) => { if (live) fail(String(error)); });
    return () => { live = false; };
  }, [mode, idea.idea_id, fail]);
  const choices: Record<string, [Mode, string]> = {
    rulebook: ["panel", "panel"],
    panelTrial: ["rulebook", "revision"],
    batch: ["rulebook", "revision"],
    panelPaper: ["panelTrial", "trial"],
    recommend: ["recommend", "replaces"],
    workflow: ["grid", "grid"],
  };
  const trial = obj(history.find((r) => r.revision === form.trial)?.document.result);
  const activePanel = form.panel || trial.panel;
  const active = obj(history.find((r) => r.revision === activePanel)?.document.result);
  const needsProbe = Array.isArray(active.symbols) ? !active.symbols.includes("SPY.US") : trial.probe_required === true;
  async function send(records: Data[], source: string) {
    const refs: string[] = [];
    try {
      for (let i = 0; i < records.length; i += 200) {
        set(i + 1 + " / " + records.length);
        const result = await request<Data>("/api/projects/ideas/" + idea.idea_id + "/research", {
          method: "POST",
          body: JSON.stringify({ schema: "panel-part/v1", input: { records: records.slice(i, i + 200) } }),
        });
        refs.push(String(result.revision));
      }
      if (mode === "feed") {
        const rule = obj(form.rule);
        change({ ...form, rule: { ...rule, parts: [...((rule.parts || []) as string[]), ...refs] } });
        return;
      }
      change({ ...form, source, parts: [...((form.parts || []) as string[]), ...refs] });
    } catch (e) {
      fail(String(e));
    } finally {
      set("");
    }
  }
  const refs = (form.revisions ?? []) as string[];
  return (
    <>
      {(mode === "panel" || (mode === "feed" && !!form.rule)) && (
        <div className="space-y-2 rounded-md border p-3 text-xs">
          <p dir="ltr" className="break-all">
            CSV ·
            kind,security,symbol,day,source,published,received,version,sector,member,exit_return,value,open,high,low,close,volume,unit,period,metric
          </p>
          <input
            type="file"
            accept=".csv"
            disabled={!!progress}
            onChange={async (e) => {
              const f = e.target.files?.[0];
              if (f)
                try {
                  await send(parsePanel(await f.text()), f.name);
                } catch (error) {
                  fail(String(error));
                }
            }}
          />
          <button
            className={button}
            disabled={!!progress}
            type="button"
            onClick={() => send(panelSample(), "Synthetic")}
          >
            {label("sample")} · DEMO.US / SPY.US
          </button>
          {progress && <p role="status">{progress}</p>}
          {mode === "panel" && parts.length > 0 && (
            <fieldset className="max-h-48 space-y-2 overflow-auto">
              <legend>{label("inputParts")}</legend>
              {parts.map((part) => {
                const revision = String(part.revision);
                const symbols = Array.isArray(part.symbols) ? part.symbols : [];
                return (
                  <label className="block break-words" key={revision}>
                    <input type="checkbox" checked={chosen.includes(revision)}
                      onChange={(e) => change({ ...form, parts: e.target.checked
                        ? [...chosen, revision] : chosen.filter((r) => r !== revision) })} />{" "}
                    {String(part.start)} – {String(part.end)} · {String(part.count)} ·{" "}
                    {Array.isArray(part.kinds) && part.kinds.map((k) =>
                      k === "bar" ? label("bars") : k === "member" ? label("membership") : label(String(k))
                    ).join(", ")} · {symbols.join(", ")}{Number(part.symbol_count) > symbols.length ? "…" : ""}
                    <span className="block break-all text-muted-foreground">{revision}</span>
                  </label>
                );
              })}
            </fieldset>
          )}
          {mode === "panel" &&
            history
              .filter((d) =>
                ["facts", "quarter", "grid", "guidance", "consensus", "ownership", "news", "stream"].includes(
                  modeFor(d.schema) || "",
                ),
              )
              .map((d) => (
                <label className="block" key={d.revision}>
                  <input
                    type="checkbox"
                    checked={refs.includes(d.revision)}
                    onChange={(e) =>
                      change({
                        ...form,
                        revisions: e.target.checked
                          ? [...refs, d.revision]
                          : refs.filter((v) => v !== d.revision),
                      })
                    }
                  />{" "}
                  {label(modeFor(d.schema)!)} · {d.revision}
                </label>
              ))}
        </div>
      )}
      {choices[mode] && (
        <select
          className={button}
          value={mode === "panelPaper" ? String(form.trial || "") : ""}
          onChange={(e) => {
            const r = e.target.value;
            const d = history.find((v) => v.revision === r)!;
            if (mode === "workflow") change({ ...form, rule: { ...obj(form.rule), grid: r } });
            else if (mode === "panelPaper")
              change({ ...form, trial: r, through: obj(d.document.result).last, previous: "", probe_panel: "", panel: "" });
            else change({ ...form, [choices[mode][1]]: r });
          }}
        >
          <option disabled value="">
            {label(choices[mode][1])}
          </option>
          {history.filter(is(choices[mode][0])).map((d) => (
            <option key={d.revision}>{d.revision}</option>
          ))}
        </select>
      )}
      {mode === "panelPaper" && (
        <select
          className={button}
          value={String(form.panel || "")}
          onChange={(e) => change({ ...form, panel: e.target.value, probe_panel: "" })}
        >
          <option value="">{label("panel")}</option>
          {history.filter(is("panel")).map((d) => (
            <option key={d.revision}>{d.revision}</option>
          ))}
        </select>
      )}
      {mode === "panelPaper" && needsProbe && form.mode === "replay" && (
        <label className="grid min-w-0 gap-1 text-xs">
          {label("probeCalendar")}
          <select className={button} value={String(form.probe_panel || "")} disabled={!!form.previous}
            onChange={(e) => change({ ...form, probe_panel: e.target.value })}>
            <option value="">SPY.US</option>
            {history.filter(is("panel")).map((d) => {
              const p = obj(d.document.result);
              return Array.isArray(p.symbols) && p.symbols.includes("SPY.US") ? (
                <option key={d.revision} value={d.revision}>{String(p.start)} – {String(p.end)} · {d.revision}</option>
              ) : null;
            })}
          </select>
        </label>
      )}
      {mode === "rulebook" && !list(form.tests).length && (
        <button
          className={button}
          type="button"
          onClick={() =>
            change({
              ...form,
              tests: [
                { metric: "surprise", op: "gt", value: 0 },
                { metric: "event", op: "ge", value: 1 },
              ],
            })
          }
        >
          + {label("tests")}
        </button>
      )}
    </>
  );
}

export function Compatibility({ run, report }: { run: string; report?: string }) {
  const [state, show] = useState<Data>();
  const label = useLabels();
  useEffect(() => {
    let active = true;
    show(undefined);
    if (report && api.reviewPortfolio)
      api
        .reviewPortfolio({ preflight: { run, report } })
        .then((r) => {
          if (active) show(obj(r.preflight));
        })
        .catch(() => {
          if (active) show({ status: "missing" });
        });
    return () => {
      active = false;
    };
  }, [run, report]);
  if (!state) return null;
  const diff = obj(state.differences);
  const basisPoints = (value: unknown) => typeof value === "number" ? value * 10000 : null;
  return (
    <div className="max-w-full overflow-auto text-xs">
      <Ledger scope="preflight" rows={[state]} columns="status reason fields panel last" />
      {state.preview_only === true && (
        <>
          <p className="my-2">{label("checkOnly")}</p>
          {state.differences != null && (
            <Ledger rows={[{ paperPrices: diff.paper_source, backtestSlip: basisPoints(diff.backtest_slippage),
              paperSlip: basisPoints(diff.paper_slippage) }]} columns="paperPrices backtestSlip paperSlip" />
          )}
          <details className="break-all py-1">
            <summary>{label("version")}</summary>
            <p>{label("cardEdition")} · {String(state.version)}</p>
            {Boolean(state.strategy_version) && <p>{label("frozenStrategy")} · {String(state.strategy_version)}</p>}
            <p>{label("reportDigest")} · {String(state.report)}</p>
          </details>
        </>
      )}
      {state.status === "replay_only" && (
        <Link
          className="underline"
          to={"/research-lab?" + new URLSearchParams({ run, report_sha256: report! })}
        >
          {label("replay")} ↗
        </Link>
      )}
    </div>
  );
}

function PanelRows({ idea, revision, input, result }: {
  idea: string; revision: string; input: Data; result: Data;
}) {
  const { t } = useTranslation();
  const label = useLabels("pointPanel");
  const [symbol, choose] = useState("");
  const [offset, skip] = useState(0);
  const [page, show] = useState<Data>();
  const [error, fail] = useState("");
  const size = 20;
  useEffect(() => {
    if (!symbol) return;
    let active = true;
    const params = new URLSearchParams({
      query: `rows:${revision}:${symbol}`, offset: String(offset), limit: String(size),
    });
    request<Data>(`/api/projects/ideas/${encodeURIComponent(idea)}/research?${params}`)
      .then(data => { if (active) show(data); })
      .catch(e => { if (active) fail(String(e)); });
    return () => { active = false; };
  }, [idea, revision, symbol, offset]);
  function change(value: string, start: number) {
    show(undefined);
    fail("");
    choose(value);
    skip(start);
  }
  const rows = list(symbol ? page?.rows : result.rows);
  return <>
    {Array.isArray(result.symbols) && <div className="flex flex-wrap items-center gap-2 text-sm">
      <label>{label("symbol")} <select className={button} value={symbol} onChange={e => change(e.target.value, 0)}>
        <option value="">{t("casebook.preview")}</option>
        {result.symbols.map(v => <option key={String(v)}>{String(v)}</option>)}
      </select></label>
      {symbol && (error ? <p role="alert">{error}</p> : !page ? <span>…</span> : <>
        <span>{offset + 1}–{offset + rows.length} / {String(page.total)}</span>
        <button className={button} type="button" disabled={!offset} onClick={() => change(symbol, offset - size)}>
          {t("reports.previous")}
        </button>
        <button className={button} type="button" disabled={page.next_offset == null}
          onClick={() => change(symbol, Number(page.next_offset))}>{t("reports.next")}</button>
      </>)}
    </div>}
    <Ledger
      scope="pointPanel"
      rows={rows}
      columns={["day symbol close sector member fundamental", ...Object.keys(obj(input.metrics)), "estimate pre_estimate surprise event exit_return gaps"].join(" ")}
    />
    {rows.map((r, i) => (
      <details key={i}>
        <summary>
          {String(r.symbol)} · {String(r.day)}
        </summary>
        <Ledger
          panelSources rows={Object.values(obj(r.provenance)).map(obj)}
          columns="kind metric day version source period unit value published received release"
        />
      </details>
    ))}
  </>;
}

export function PanelResult({
  idea,
  history,
  current,
  begin,
  select,
}: Base & { current: DocumentRow; begin: (m: Mode, d?: Data) => void; select: (r: string) => void }) {
  const label = useLabels(),
    mode = modeFor(current.schema),
    ref = current.revision,
    result = obj(current.document.result),
    input = obj(current.document.input);
  const [strategies, setStrategies] = useState<ProjectIdeaSummary[]>([]);
  useEffect(() => {
    if (mode !== "panel" || idea.kind === "strategy") return;
    let active = true;
    api
      .getProject(idea.project_id)
      .then((p) => {
        if (active) setStrategies(p.ideas.filter((i) => i.kind === "strategy"));
      })
      .catch(() => setStrategies([]));
    return () => {
      active = false;
    };
  }, [idea.project_id, mode, idea.kind]);
  const open = (m: Mode, fields: Data) => begin(m, { ...draft(m, idea, history), ...fields });
  const buttonFor = (m: Mode, fields: Data) => (
    <button type="button" className={button} onClick={() => open(m, fields)}>
      {label(m)}
    </button>
  );
  const stageLabel = useLabels("workflow");
  const inverse = obj(obj(current.document.valuation).inverse);
  const symbol = idea.instruments?.[0] || String((result.symbols as string[])?.[0] || "");
  const pins = [
    obj(current.document.valuation).inverse_of,
    result.panel,
    ...(Array.isArray(result.rule) ? result.rule : [result.rule]),
    result.paper,
    result.trial,
    input.panel,
    input.revision,
    input.previous,
    ...(Array.isArray(result.sources) ? result.sources : []),
    ...(Array.isArray(input.revisions) ? input.revisions : []),
  ];
  const rows = list(result.rows);
  return (
    <div className="min-w-0 space-y-3">
      {inverse.status && (
        <>
          <Ledger scope="inverse" rows={[{ ...obj(input.inverse), ...inverse }]} columns="driver currency price low high status gaps" />
          <Ledger scope="inverse" rows={list(inverse.rows)} columns="value price error" />
        </>
      )}
      {["quarter", "grid", "facts", "news", "consensus", "guidance", "ownership"].includes(mode || "") &&
        buttonFor("panel", { revisions: [ref] })}
      {mode === "grid" &&
        buttonFor("workflow", {
          rule: { grid: ref, desk: "builtin/earnings_research_desk", snapshot_id: "", notify: false },
        })}
      {mode === "workflow" && (
        <>
          <Ledger scope="workflow" rows={[result]} columns="desk_version changed summary tickets" />
          {rows.map((r) => (
            <section className="space-y-2 break-words" key={String(r.slot)}>
              <Ledger scope="workflow" rows={[r]} columns="symbol status prior valuation impact outcome holdings" />
              <Link
                className={button}
                to={"?" + new URLSearchParams({ idea: String(r.idea), revision: String(r.revision) })}
              >
                {String(r.symbol)} · {String(r.revision)} ↗
              </Link>
              {list(r.checks).map((check) => (
                <div key={String(check.key)}>
                  <Link
                    className="underline"
                    to={"?" + new URLSearchParams({
                      idea: idea.idea_id,
                      revision: String(obj(result.rule).grid),
                      ...(r.prior === r.revision ? { cell: String(check.key) } : {}),
                    })}
                  >
                    {label("grid")} · {String(check.question)} ↗
                  </Link>
                  <Ledger scope="workflow" rows={[check]} columns="status quote" />
                </div>
              ))}
            </section>
          ))}
          <details>
            <summary>{stageLabel("stages")}</summary>
            <Ledger rows={list(result.stages)} columns="nodes inputs version" />
            <pre className="whitespace-pre-wrap text-xs">{String(result.report)}</pre>
          </details>
          <Link className={button} to="/desk">
            Desk ↗
          </Link>
        </>
      )}
      {mode === "panel" && (
        <>
          <Ledger scope="panel" rows={[result]} columns="count start end symbols gaps missing_rate version" />
          {!!list(result.listings).length && <Ledger scope="history" panelSources rows={list(result.listings).map(r => ({ ...r, ...obj(r.listing) }))}
            columns="security symbol start end source published received" />}
          {!!list(result.identity_changes).length && <Ledger scope="history" panelSources rows={list(result.identity_changes)}
            columns="security day before after ratio source" />}
          {!!list(result.corporate_actions).length && <Ledger scope="pointPanel" panelSources rows={list(result.corporate_actions)}
            columns="security symbol day delist cash ratio last_day last_close exit_return published received status execution source reference_source" />}
          {!!list(result.edition_changes).length && (
            <details open className="min-w-0">
              <summary className="text-sm">{label("editionAudit")} · {list(result.edition_changes).length}/{String(result.edition_count)}</summary>
              <Ledger scope="editionAudit" rows={list(result.edition_changes)}
                columns="symbol metric period day published received prior value local_value unit previous version local_version" />
              {Array.from(new Set(list(result.edition_changes).flatMap(r => [r.previous, r.version])))
                .filter(pin => typeof pin === "string" && (input.revisions as string[] | undefined)?.includes(pin))
                .map(pin => <button type="button" key={String(pin)} className={button} onClick={() => select(String(pin))}>{String(pin)} ↗</button>)}
            </details>
          )}
          <div className="flex flex-wrap gap-2">
            {idea.kind === "strategy"
              ? buttonFor("rulebook", { panel: ref })
              : strategies.map((s) => (
                  <a
                    key={s.idea_id}
                    className={button}
                    href={"?" + new URLSearchParams({ idea: s.idea_id, panel: ref })}
                  >
                    {label("rulebook")} · {s.title} ↗
                  </a>
                ))}
            <button
              className={button}
              onClick={() =>
                begin("theme", {
                  panel: ref,
                  source: input.source,
                  tests: [{ metric: "surprise", op: "gt", value: 0 }],
                  cutoffs: [String(result.end) + "T23:59Z"],
                })
              }
            >
              {label("theme")}
            </button>
            {idea.kind === "factor" && (
              <button type="button" className={button} onClick={() => {
                const prior = history.find((row) => {
                  const fields = obj(row.document.input);
                  return row.idea_id === idea.idea_id && is("factorSearch")(row) &&
                    fields.panel === ref && !fields.resume && !fields.ancestor;
                });
                begin("factorSearch", prior ? structuredClone(obj(prior.document.input)) : {
                  panel: ref, source: input.source,
                  base: ["local:formula0"], candidates: ["alpha101_101"],
                  formulas: [{ field: "close", operator: "rank", window: 1, scale: 1 }],
                  budget: 1, train_bars: 5, holdout_bars: 2, cost_bps: 5,
                });
              }}>{label("factorSearch")}</button>
            )}
            {idea.kind === "strategy" && (
              <>
                <button
                  className={button}
                  onClick={() =>
                    begin("factorSearch", {
                      panel: ref,
                      source: input.source,
                      base: ["local:fundamental"],
                      candidates: ["local:surprise"],
                      budget: 2,
                      train_bars: 6,
                      holdout_bars: 3,
                      cost_bps: 3,
                    })
                  }
                >
                  {label("factorSearch")}
                </button>
                <button
                  className={button}
                  onClick={() =>
                    begin("trainedModel", {
                      panel: ref,
                      symbol,
                      name: "Ridge",
                      features: ["fundamental", "estimate"],
                      label: "return",
                      source: input.source,
                      through: String(result.end) + "T23:59Z",
                      start: "",
                      end: "",
                      penalty: 1,
                    })
                  }
                >
                  {label("trainedModel")}
                </button>
              </>
            )}
            <button className={button} onClick={() => begin("panel", { ...input, previous: ref })}>
              {label("resume")}
            </button>
          </div>
          <PanelRows key={ref} idea={idea.idea_id} revision={ref} input={input} result={result} />
        </>
      )}
      {mode === "rulebook" && (
        <>
          {buttonFor("panelTrial", { revision: ref, symbol })} {buttonFor("batch", { revision: ref })}
          <button
            className={button}
            onClick={() => begin("rulebook", { ...obj(result.rule), panel: result.panel, previous: ref })}
          >
            {label("revision")}
          </button>
          <p className="break-words">{String(obj(result.rule).text || "")}</p>
          <Ledger rows={[...list(result.earlier), ...rows]} columns="symbol day checks matched signal signal_day previous target changed" />
        </>
      )}
      {mode === "batch" && (
        <>
          <Ledger scope="batch" rows={[result]} columns="coverage failures worst" />
          <Ledger scope="batch" rows={rows} columns="symbol start end fee_multiplier status total_return drawdown reason" />
          {rows.map((r, i) =>
            r.study ? (
              <Link
                className={button}
                key={i}
                to={"/research-lab?job=" + r.study + "&report_sha256=" + r.study_report}
              >
                {String(r.study)} ↗
              </Link>
            ) : null,
          )}
        </>
      )}
      {mode === "panelTrial" && (
        <>
          <Ledger rows={[result]} columns="symbol start end version warmup first_execution_day total_return drawdown fees slippage_bps fixed_slippage fills examples" />
          <Compatibility run={String(result.run)} report={String(result.report)} />
          {buttonFor("panelPaper", { trial: ref, through: result.last })}
          <Link
            className={button}
            to={
              "/paper-trading?" +
              new URLSearchParams({
                project: idea.project_id,
                idea: idea.idea_id,
                panelTrial: ref,
                run: String(result.run),
                report_sha256: String(result.report),
              })
            }
          >
            Paper ↗
          </Link>
        </>
      )}
      {mode === "panelPaper" && (
        <>
          <Ledger scope="panelPaper" rows={[result]} columns="scope account since through compared first status reason probe_panel" />
          <Ledger rows={rows} columns="day inputs target fills fee cash nav hindsight" />
          {Array.isArray(result.members) && (
            <button
              className={button}
              onClick={() => begin("watch", { paper: ref, rule: "Paper · " + result.through })}
            >
              {label("watch")} · {String(result.through)}
            </button>
          )}
          {buttonFor("panelPaper", {
            trial: result.trial,
            probe_panel: result.probe_panel || "",
            panel: result.panel,
            previous: ref,
            mode: result.scope === "historical_replay" ? "replay" : "advance",
            through: result.through,
          })}
          {typeof obj(rows[rows.length - 1]?.target)[String(result.symbol)] === "number" &&
            buttonFor("recommend", {
              symbol: result.symbol,
              revision: ref,
              weight: obj(rows[rows.length - 1]?.target)[String(result.symbol)],
            })}
          <Link
            className={button}
            to={
              "/portfolio?" +
              new URLSearchParams({
                project: idea.project_id,
                idea: idea.idea_id,
                revision: ref,
                paper: ref,
              }) +
              "#review"
            }
          >
            {label("find_alternative")} ↗
          </Link>
        </>
      )}
      {mode === "wrapup" && (
        <>
          <Ledger
            rows={[{ ...result, originalTarget: result.original }]}
            columns="scope snapshot_id originalTarget target decision blocked alternative"
          />
          <Ledger rows={rows} columns="plan weights fees feasible violations" />
        </>
      )}
      {["panelTrial", "panelPaper"].includes(mode || "") && (
        <Link
          className={button}
          to={
            "/runs/" +
            result.run +
            "?" +
            new URLSearchParams({
              report_sha256: String(result.report),
              project: idea.project_id,
              idea: idea.idea_id,
              panelTrial: mode === "panelTrial" ? ref : String(result.trial),
              view: "tearsheet",
            })
          }
        >
          {label("backtest")} ↗
        </Link>
      )}
      {(typeof obj(current.document.valuation).inverse_of === "string" ||
        ["panel", "rulebook", "panelPaper", "panelTrial", "batch", "wrapup"].includes(mode || "")) && (
        <div className="flex flex-wrap gap-2">
          {[...new Set(pins.filter((v) => typeof v === "string"))].map((v) => {
            const d = history.find((r) => r.revision === v);
            return d?.idea_id && d.idea_id !== idea.idea_id ? (
              <a className="underline" key={v} href={"?idea=" + d.idea_id + "&revision=" + v}>
                {v}
              </a>
            ) : (
              <button className="text-xs underline" key={v} onClick={() => select(v)}>
                {v}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
