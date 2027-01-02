import { Link } from "react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { api, request, type ProjectIdea } from "@/lib/api";
import { useLabels, Ledger } from "../portfolio/ReviewLedger";
import { modeFor, is, draft, obj, list, type Data, type DocumentRow, type Mode } from "./researchInputs";

type Shared = { idea: ProjectIdea; history: DocumentRow[] };
const btn = "inline-block max-w-full rounded-md border px-3 py-2 text-xs hover:bg-muted break-all";
function FreezeExit({ idea, form, change, fail }: {
  idea: ProjectIdea; form: Data; change: (v: Data) => void; fail: (text: string) => void;
}) {
  const label = useLabels("basket");
  const [symbol, choose] = useState(idea.instruments?.[0] || "");
  const [day, enter] = useState("");
  const [quantity, size] = useState(1);
  const [sessions, hold] = useState(1);
  const [fees, schedule] = useState("legacy_v1");
  const [source, describe] = useState("");
  const [pending, setPending] = useState(false);
  const rules = list(form.rules);
  const selected = !!form.exit_plan;
  if (rules.length !== 1 || !form.panel || !rules[0].revision || form.previous) return null;
  async function save() {
    setPending(true);
    try {
      const plan = {schema: "basket-exit-plan/v1", panel: form.panel, rules: [rules[0].revision],
        symbol, entry_day: day, quantity, sessions, phase: "open", fee_schedule: fees, source};
      const saved = await api.createProjectNote(idea.project_id, {
        subject: label("freezeExit") + " · " + symbol, idea_id: idea.idea_id,
        data_as_of: String(form.through), body: JSON.stringify(plan),
      });
      change({...form, exit_plan: saved.revision.revision_id});
    } catch (error) {
      fail(String(error));
    } finally {
      setPending(false);
    }
  }
  return <details open={selected} className="rounded border p-2 text-sm">
    <summary>{label("freezeExit")}</summary>
    {selected ? <>
      <p className="break-all">{String(form.exit_plan)}</p>
      <label>{label("replayExit")} <input className={btn} type="date" value={String(form.exit_on || "")}
        onChange={e => change({...form, exit_on: e.target.value || null})} /></label>
      <button className={btn} type="button" onClick={() => change({...form, exit_plan:"", exit_on:null})}>× {label("freezeExit")}</button>
    </> : <fieldset className="grid min-w-0 gap-2 py-2 sm:grid-cols-2" disabled={pending}>
      <label>{label("symbol")} <input className={btn} value={symbol} onChange={e => choose(e.target.value)} /></label>
      <label>{label("entryOpen")} <input className={btn} type="date" value={day} onChange={e => enter(e.target.value)} /></label>
      <label>{label("fixedShares")} <input className={btn} type="number" min={1} value={quantity} onChange={e => size(Number(e.target.value))} /></label>
      <label>{label("holdSessions")} <input className={btn} type="number" min={1} max={252} value={sessions} onChange={e => hold(Number(e.target.value))} /></label>
      <label>{label("fees")} <select className={btn} value={fees} onChange={e => schedule(e.target.value)}>
        <option>legacy_v1</option><option>engine</option>
      </select></label>
      <label>{label("source")} <input className={btn} value={source} onChange={e => describe(e.target.value)} /></label>
      <button className={btn} type="button" onClick={save} disabled={pending || !day || !form.through || !symbol.trim() ||
        !source.trim() || !Number.isInteger(quantity) || !Number.isInteger(sessions) || quantity < 1 || sessions < 1 ||
        sessions > 252 || rules[0].top_n !== 1}>{label("freezeExit")} · Top 1</button>
    </fieldset>}
  </details>;
}

export function ExtensionEditor({
  mode,
  form,
  history,
  idea,
  change,
  fail,
}: Shared & { mode: Mode; form: Data; change: (value: Data) => void; fail: (text: string) => void }) {
  const label = useLabels(mode),
    set = (patch: Data) => change({ ...form, ...patch });
  const [metric, setMetric] = useState("");
  const [unit, setUnit] = useState("");
  const rule = obj(form.rule);
  const pick = (
    kind: Mode,
    field: string,
    value: unknown,
    update: (r: string, d?: DocumentRow) => void,
    all = false,
  ) => (
    <label className="block min-w-0 text-xs">
      {label(field === "basket" ? "replayBasket" : field)}{" "}
      <select
        className={btn + " block w-full min-w-0 max-w-full truncate bg-background"}
        value={String(value || "")}
        onChange={(e) =>
          update(
            e.target.value,
            history.find((r) => r.revision === e.target.value),
          )
        }
      >
        <option value="">—</option>
        {history
          .filter(
            (d) => (all || is(kind)(d)) && (kind === "panel" || !d.idea_id || d.idea_id === idea.idea_id),
          )
          .map((d) => (
            <option key={d.revision} value={d.revision}>
              {label(is("basket")(d) ? "replayBasket" : modeFor(d.schema) || kind)} · {d.revision} ·{" "}
              {String(obj(d.document.input).text || obj(d.document.result).end || d.created_at)}
            </option>
          ))}
      </select>
    </label>
  );
  if (mode === "pause" && history.some(is("basket"))) {
    const source = history.find((d) => is("basket")(d) && d.revision === form.basket);
    const rules = list(obj(source?.document.input).rules);
    return <>
      {pick("basket", "basket", form.basket, (basket, doc) => {
        const thresholds = { losses: form.losses, drawdown: form.drawdown, cooldown: form.cooldown, decay: form.decay };
        if (!basket) return change({ ...draft(mode, idea, history), ...thresholds });
        const choices = list(obj(doc?.document.input).rules);
        change({ ...thresholds, basket, rule: choices.length === 1 ? choices[0].revision : "" });
      })}
      {!!form.basket && <label className="block text-xs">
        {label("rulebook")} · {String(obj(source?.document.result).through || "")}
        <select className={btn + " block w-full min-w-0 max-w-full truncate bg-background"} value={String(form.rule || "")}
          onChange={e => set({ rule: e.target.value })}>
          <option value="">—</option>
          {rules.map(({revision, rank_by}) => <option key={String(revision)} value={String(revision)}>
            {String(revision)} · {String(rank_by)} · {String(obj(history.find(d => d.revision === revision)?.document.input).text || "")}
          </option>)}
        </select>
      </label>}
    </>;
  }
  const panel = (input: Data, update: (x: Data) => void) =>
    pick("panel", "panel", input.panel, (panel, d) =>
      update({ panel, through: obj(d?.document.result).end || "" }),
    );
  const add = (k: string, fn: () => void) => (
    <button className={btn} type="button" onClick={fn}>
      + {label(k)}
    </button>
  );
  if (mode === "sequence" && rule.chart)
    return (
      <>
        {pick("annotation", "annotation", rule.revision, (revision) => set({ rule: { ...rule, revision } }))}
        {pick("sequence", "previous", rule.migrate, (migrate) => set({ rule: { ...rule, migrate } }))}
      </>
    );
  if (mode === "rolling" && form.rule)
    return pick("trainedModel", "restore", rule.restore, (restore) => set({ rule: { ...rule, restore } }));
  if (mode === "feed" && form.rule)
    return (
      <>
        {panel(rule, (v) => set({ rule: { ...rule, panel: v.panel } }))}
        <label className="block text-xs">
          Yahoo · {label("symbol")} · {label("raw")}
          <select
            className={btn}
            value={String(rule.yahoo_native || "")}
            onChange={(e) => set({ rule: { ...rule, yahoo_native: e.target.value } })}
          >
            <option value="">—</option>
            {(
              (obj(history.find((d) => d.revision === rule.panel)?.document.result).symbols || []) as string[]
            )
              .filter((s) => s.endsWith(".US"))
              .map((s) => (
                <option key={s}>{s}</option>
              ))}
          </select>
        </label>
        {add("freshness", () => set({ rule: { ...rule, freshness: { fundamental: 120, estimate: 90 } } }))}
        <div className="flex flex-wrap items-end gap-2 text-xs">
          <label>{label("metric")} <input value={metric} placeholder="gross_profit" className={btn}
            onChange={e => setMetric(e.target.value)} /></label>
          <label>{label("unit")} <input value={unit} placeholder="USD" className={btn}
            onChange={e => setUnit(e.target.value)} /></label>
          <button type="button" className={btn} disabled={!metric.trim() || !unit.trim() ||
            Object.prototype.hasOwnProperty.call(obj(rule.metrics), metric.trim())} onClick={() => {
            set({rule:{...rule, metrics:{...obj(rule.metrics),[metric.trim()]:unit.trim()}}});
            setMetric(""); setUnit("");
          }}>+ {label("metric")}</button>
          {Object.keys(obj(rule.metrics)).map(k => <button key={k} type="button" className={btn}
            onClick={() => set({rule:{...rule, metrics:Object.fromEntries(
              Object.entries(obj(rule.metrics)).filter(([key]) => key !== k))}})}>× {k}</button>)}
        </div>
        {add("sources", () =>
          set({ rule: { ...rule, sources: { bar: "", fundamental: "", estimate: "", event: "" } } }),
        )}
        <p className="text-xs">panel-imports/*.csv · {label("history")}</p>
      </>
    );
  if (mode === "basket") {
    const rules = list(form.rules);
    return (
      <>
        {panel(form, set)}
        {rules.map((r, i) => {
          const patch = (v: Data) => set({ rules: rules.map((s, j) => (j === i ? { ...r, ...v } : s)) });
          return (
            <div className="flex flex-wrap gap-1" key={i}>
              <b>{i + 1}</b>
              {pick("rulebook", "rulebook", r.revision, (revision) => patch({ revision }))}
              {pick("pause", "pause", r.pause, (pause) => patch({ pause }))}
            </div>
          );
        })}
        {add("rulebook", () =>
          set({
            rules: [...rules, { ...rules[0], revision: "" }].map((r) => ({
              ...r,
              share: 1 / (rules.length + 1),
            })),
          }),
        )}
        {!list(form.flows).length &&
          add("flows", () =>
            set({
              flows: [{ id: "", day: "", amount_usd: 0, actual_day: "", actual_usd: null, receipt: "" }],
            }),
          )}
        {!list(form.conversions).length &&
          add("conversions", () =>
            set({ conversions: [{ day: "", old_symbol: "", new_symbol: "", ratio: 1, source: "" }] }),
          )}
        {!list(form.dividends).length &&
          add("dividends", () =>
            set({
              dividends: [{ symbol: idea.instruments?.[0] || "", day: "", pay: "", amount: 0, source: "" }],
            }),
          )}
        <FreezeExit key={String(form.panel) + String(rules[0]?.revision)} {...{idea, form, change, fail}} />
        {pick("basket", "compare", form.compare, (compare) => set({ compare }))}
      </>
    );
  }
  if (mode === "factorSearch" && !form.resume) {
    const formulas = list(form.formulas);
    return (
      <div className="space-y-2">
        {pick("panel", "panel", form.panel, (panel) => {
          const next: Data = { ...form, panel };
          for (const field of ["bars", "source", "membership", "theme"]) delete next[field];
          change(next);
        })}
        {add("formulas", () =>
          set({
            formulas: formulas.length ? [...formulas, { operator: "ts_mean", field: "close", window: 2, scale: 1 }] : [
              { operator: "ts_mean", field: "close", window: 2, scale: 1 },
              { operator: "ts_mean", field: "close", window: 3, scale: 1 },
            ],
          }),
        )}
        {!!formulas.length && (
          <fieldset className="min-w-0 space-y-2">
            <legend className="text-xs">{label("base")}</legend>
            <div className="flex flex-wrap gap-2">
              {formulas.map((f, index) => {
                const key = `local:formula${index}`;
                const selected = Array.isArray(form.base) && form.base.length === 1 && form.base[0] === key;
                const expression = `${String(f.operator)}(${label(String(f.field))}${f.operator === "rank" ? "" : `, ${String(f.window)}`}) × ${String(f.scale)}`;
                return (
                  <button
                    type="button"
                    key={key}
                    className={btn + (selected ? " border-primary bg-muted" : "")}
                    aria-pressed={selected}
                    aria-label={`${label("base")} · ${expression}`}
                    onClick={() => set({ base: [key] })}
                  >
                    {expression}
                  </button>
                );
              })}
            </div>
          </fieldset>
        )}
      </div>
    );
  }
  if (mode === "consensus")
    return add("contributors", () =>
      set({
        rows: list(form.rows).map((row) => ({
          ...row,
          contributors: [
            { alias: "A", value: null },
            { alias: "B", value: null },
          ],
        })),
      }),
    );
  if (mode === "stream")
    return (
      <>
        {pick("stream", "previous", form.previous, (previous) => set({ previous }))}
        {add("passages", () =>
          set({
            passages: list(form.passages).map((r) => ({
              ...r,
              event: form.event,
              excerpt: r.excerpt || r.quote,
            })),
          }),
        )}
      </>
    );
  if (mode === "sheetImport") {
    const roll = obj(form.roll);
    return (
      <>
        {!form.roll ? (
          add("rollSheet", () =>
            set({
              roll: {
                facts: "",
                scope: obj(list(form.mappings)[0]).scope || "",
                cells: ["B1", "C1", "D1", "E1"],
                growth: [0, 0, 0, 0],
                confirm_scope: false,
              },
            }),
          )
        ) : (
          <>
            {pick("facts", "facts", roll.facts, (facts, d) => {
              const row = list(d?.document.facts)[0];
              if (!row) return;
              const map = Object.fromEntries(
                "period_start period_end metric scope definition unit currency"
                  .split(" ")
                  .map((k) => [k, row[k]]),
              );
              set({
                roll: { ...roll, facts, scope: row.scope },
                mappings: [{ ...map, cell: list(form.mappings)[0]?.cell || "A1" }],
              });
            })}
            {pick("thesis", "valuation", roll.valuation, (valuation) =>
              set({ roll: { ...roll, valuation } }),
            )}
            {pick("consensus", "consensus", roll.consensus, (consensus) =>
              set({ roll: { ...roll, consensus } }),
            )}
          </>
        )}
      </>
    );
  }
  if (mode === "ownership")
    return (
      <button type="button" className={btn} onClick={() => change("sec_accession" in form
        ? draft("ownership", idea, history)
        : { instrument: idea.instruments?.[0] || "", sec_accession: "", replaces: "" })}>
        {"sec_accession" in form ? "XML" : "SEC · Form 4 / 4-A"}
      </button>
    );
  if (mode === "annotation" || mode === "recoverTrial")
    return (
      <>
        {pick("panelTrial", "panelTrial", form.trial, (trial) => set({ trial }))}
        {mode === "annotation" ? (
          pick("grid", "evidence", form.evidence, (evidence) => set({ evidence }), true)
        ) : (
          <>
            <input
              type="file"
              accept=".json"
              onChange={async (e) => {
                try {
                  const f = e.target.files?.[0];
                  if (!f || f.size > 100000) throw Error("manifest");
                  const v = JSON.parse(await f.text());
                  set({
                    manifest: v.manifest,
                    checksum: v.checksum,
                    trial: v.manifest.trial,
                    license: v.manifest.license,
                    action: "inspect",
                  });
                } catch (e) {
                  fail(String(e));
                }
              }}
            />
            {form.manifest && (
              <>
                {pick("rulebook", "rulebook", form.revision, (revision, d) =>
                  set({ revision, panel: obj(d?.document.input).panel || "", action: "inspect" }),
                )}
                <p className="break-all">{String(form.checksum)}</p>
              </>
            )}
          </>
        )}
      </>
    );
  if (mode === "attributionReview" && form.basket) {
    const doc = history.find(d => is("basket")(d) && d.revision === form.basket);
    const source = obj(doc?.document.result);
    const choices = list(source.rows).flatMap(r => list(r.target).flatMap(target =>
      Object.entries(target).filter(([, w]) => Number(w) > 0).map(([symbol]) => ({ symbol, day: String(r.day) }))));
    return <div className="grid gap-2">
      {pick("basket", "basket", form.basket, (basket) => change(basket
        ? { basket, target: form.target, source: form.source } : draft(mode, idea, history)))}
      <p>{label("basketThrough")} · {String(source.through || "")}</p>
      <label>{label("symbol")} <select className={btn} value={String(form.symbol ?? "")}
        onChange={e => set({ symbol: e.target.value || null, day: null })}>
        <option value="">—</option>
        {[...new Set(choices.map(c => c.symbol))].sort().map(symbol => <option key={symbol}>{symbol}</option>)}
      </select></label>
      <label>{label("signalDate")} <select className={btn} value={String(form.day ?? "")}
        onChange={e => set({ day: e.target.value || null })}>
        <option value="">{label("firstJointSignal")}</option>
        {[...new Set(choices.filter(c => c.symbol === form.symbol).map(c => c.day))].sort().map(day =>
          <option key={day}>{day}</option>)}
      </select></label>
      <label>{label("targetWeight")} (%) <input className={btn} type="number" min="0" max="100" step="any"
        value={form.target == null ? "" : Number((Number(form.target) * 100).toFixed(8))}
        onChange={e => set({ target: e.target.value ? Number(e.target.value) / 100 : null })} /></label>
      <label>{label("manualScenario")} <textarea className="w-full rounded border p-2" value={String(form.source || "")}
        onChange={e => set({ source: e.target.value })} /></label>
    </div>;
  }
  if (mode === "attributionReview")
    return (
      <>
        {history.some(is("basket")) && pick("basket", "basket", "", basket => {
          if (basket) change({ basket, target: null, source: "" });
        })}
        {pick("wrapup", "wrapup", form.review, (review) => set({ review }))}
        {panel(form, set)}
        {form.outcome === "imported" &&
          add("imports", () =>
            set({
              fills: [""],
              evidence: {
                format: "generic",
                source: "",
                account: "",
                environment: "paper",
                currency: "USD",
                timezone: "America/New_York",
                cutoff: "",
                csv_text: "",
              },
            }),
          )}
      </>
    );
  return null;
}

function BasketAudit({ idea, revision }: { idea: string; revision: string }) {
  const { t } = useTranslation();
  const [report, setReport] = useState<Data>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const corporate = obj(report?.corporate_cash);
  async function check() {
    setPending(true);
    setError("");
    setReport(undefined);
    try {
      const path = "/api/projects/ideas/" + encodeURIComponent(idea) + "/research?";
      const { audit } = await request<{ audit: Data }>(path + new URLSearchParams({ query: "audit:" + revision }));
      if (audit?.revision !== revision || audit.status !== "verified") throw new Error(t("alphaRun.mismatch"));
      setReport(audit);
    } catch (err) {
      setError(String(err));
    } finally {
      setPending(false);
    }
  }
  return <div className="min-w-0 space-y-1">
    <button type="button" className={btn} disabled={pending} onClick={check}>{t("paper.audit")}</button>
    {error && <p role="alert" className="text-destructive">{error}</p>}
    {report && <div role="status" className="break-words text-sm">
      <p>{String(report.account)} · {String(report.through)}</p>
      <p>{t("casebook.basketChecked", { days: Number(report.sessions), crosses: report.internal_crosses,
        partial: report.partial_fills, fees: report.fees_usd, flows: report.net_flow_usd })}</p>
      <p className="text-muted-foreground">{t("casebook.basketFeeBasis")}</p>
      {!!corporate.rows_count && (
        <div className="space-y-1">
          <p>{t("casebook.basketDividends")}</p>
          <Ledger scope="basket" rows={[{ ...corporate, revision }, ...list(corporate.sources)]}
            columns="revision paid_usd remaining_receivable_usd" />
          <Ledger scope="basket" rows={list(corporate.rows)}
            columns="day paid_usd receivable_usd sources" />
          {corporate.rows_truncated === true && <p>{list(corporate.rows).length} / {Number(corporate.rows_count)}</p>}
        </div>
      )}
      <Ledger scope="basket" rows={[report.first_cross, report.first_partial, report.first_paused, report.first_blocked]
        .filter(Boolean).map(obj)} columns="day symbol requested net filled fee allocation revision reasons" />
    </div>}
  </div>;
}

function CompareReplays({ history, idea, revision }: Shared & { revision: string }) {
  const label = useLabels("basket");
  const [reference, selectReference] = useState("");
  const [restart, selectRestart] = useState("");
  const choices = history.filter(d => is("basket")(d) && d.revision !== revision);
  const options = (omit: string) => choices.filter(d => d.revision !== omit).map(d => (
    <option key={d.revision} value={d.revision}>
      {String(obj(d.document.result).through)} · {d.revision}
    </option>
  ));
  return <div className="flex flex-wrap items-end gap-2">
    {choices.length > 0 && <label className="min-w-0 text-xs">{label("independentReplay")}
      <select className={btn} value={reference} onChange={e => {selectReference(e.target.value); selectRestart("");}}>
        <option value="">—</option>{options("")}
      </select>
    </label>}
    {reference && choices.length > 1 && <label className="min-w-0 text-xs">{label("restartPrefix")}
      <select className={btn} value={restart} onChange={e => selectRestart(e.target.value)}>
        <option value="">—</option>{options(reference)}
      </select>
    </label>}
    <Link className={btn} to={"/portfolio?" + new URLSearchParams({
      idea: idea.idea_id, project: idea.project_id, revision, execution: "basket",
      ...(reference ? {reference} : {}), ...(reference && restart ? {restart} : {})
    }) + "#review"}>{label("execution")} ↗</Link>
  </div>;
}

export function ExtensionResult({
  current,
  history,
  idea,
  begin,
  select,
}: Shared & { current: DocumentRow; begin: (m: Mode, data?: Data) => void; select: (v: string) => void }) {
  const label = useLabels(modeFor(current.schema) || "");
  const r = obj(current.document.result),
    input = obj(current.document.input),
    ref = current.revision,
    m = modeFor(current.schema),
    rows = list(r.rows);
  const action = (mode: Mode, fields: Data, title?: string) => (
    <button
      type="button"
      className={btn}
      onClick={() => begin(mode, { ...draft(mode, idea, history), ...fields })}
    >
      {label(title || (mode === "basket" ? "replayBasket" : mode))}
    </button>
  );
  const pin = (v: unknown) =>
    typeof v === "string" && v ? (
      <button className={btn} onClick={() => select(v)}>
        {v} ↩
      </button>
    ) : null;
  if (m === "sequence")
    return (
      <>
        <Ledger rows={[r]} columns="added removed zone adjustment" />
        {pin(r.revision)}
        {r.status === "paused" && action("sequence", { rule: { ...obj(r.rule), migrate: ref } }, "revision")}
      </>
    );
  if (m === "rolling") return <Ledger scope="rolling" rows={rows} columns="day status rechecked shift drift allowed" />;
  if (m === "panel")
    return (
      <div className="flex flex-wrap gap-2">
        {action("feed", { rule: { ...obj(draft("feed", idea, history).rule), panel: ref } })}
        {idea.kind === "strategy" && action("basket", { panel: ref, through: r.end })}
      </div>
    );
  if (m === "rulebook") {
    const end = obj(history.find((d) => d.revision === r.panel)?.document.result).end || "";
    return action("basket", {
      panel: r.panel,
      through: end,
      rules: [{ revision: ref, rank_by: "surprise", share: 1, top_n: 5, descending: true, pause: "" }],
    });
  }
  if (m === "feed")
    return (
      <>
        <Ledger scope="feed" rows={[r]} columns="status cursor coverage late changed sources" />
        <Ledger scope="feed" rows={rows} columns="symbol day status gaps fields" />
        {pin(r.panel)}
        {action(
          "feed",
          { previous: ref, action: r.status === "enabled" ? "pause" : "enable", rule: null },
          r.status === "enabled" ? "pause" : "enable",
        )}
        {action("feed", { rule: { ...obj(r.rule), panel: r.panel } }, "revision")}
      </>
    );
  if (m === "basket")
    return (
      <div className="min-w-0 space-y-2">
        <Ledger scope="basket" rows={[r]} columns="account scope count through members first" />
        {!!r.exit_plan && <>
          <Ledger scope="journal" rows={[obj(r.exit_plan)]}
            columns="revision symbol quantity entry_day sessions planned_exit_day actual_exit_on fee_schedule frozen_at source" />
          <Link className={btn} to={"?note=" + encodeURIComponent(String(obj(r.exit_plan).revision))}>
            {String(obj(r.exit_plan).revision)} ↗
          </Link>
        </>}
        <BasketAudit key={ref} idea={idea.idea_id} revision={ref} />
        <Link className={btn} to={"/portfolio?" + new URLSearchParams({
          idea: idea.idea_id, project: idea.project_id, revision: ref, relative: "basket"
        }) + "#review"}>{label("relative")} ↗</Link>
        <CompareReplays key={ref} idea={idea} revision={ref} history={history} />
        {pin(r.panel)}
        {Object.entries(obj(r.proposals)).map(
          ([symbol, w]) =>
            typeof w === "number" && (
              <Link
                key={symbol}
                className={btn}
                to={
                  "/portfolio?" +
                  new URLSearchParams({
                    idea: idea.idea_id,
                    project: idea.project_id,
                    paper: ref,
                    revision: ref,
                    basketSymbol: symbol,
                  }) +
                  "#review"
                }
              >
                {symbol} · {(100 * w).toFixed(2)}% → {label("bookLink")}
              </Link>
            ),
        )}
        {action("watch", { paper: ref, rule: "Paper · " + r.through })}
        <button className={btn} type="button"
          onClick={() => begin("attributionReview", { basket: ref, target: null, source: "" })}>
          {label("attributionReview")}
        </button>
        {list(input.rules).map(({ revision, rank_by }) => (
          <button type="button" className={btn} key={String(revision)}
            onClick={() => begin("pause", { basket: ref, rule: revision, losses: 2, drawdown: .05, cooldown: 2, decay: false })}>
            {label("pause")} · {String(rank_by)} · {String(revision)}
          </button>
        ))}
        {action("basket", { ...input, previous: ref }, "basketContinue")}
        {r.scope === "historical_replay" &&
          action("basket", { ...input, previous: "", compare: ref }, "compare")}
        {rows
          .slice()
          .reverse()
          .map((v) => (
            <details key={String(v.day)} open={v.day === r.through}>
              <summary>
                {String(v.day)} · {label("nav")} {String(v.nav)} USD
              </summary>
              <Ledger rows={[v]} columns="flow unsettled protectedCash cash nav fee gaps conversions" />
              <Ledger
                scope="basket"
                rows={list(v.sleeves)}
                columns="revision paused blocked target holdings cash fees dividend pnl nav gaps"
              />
              <Ledger
                rows={list(v.fills)}
                columns="symbol requested net filled price fee reason allocation remaining"
              />
              {list(v.sleeves).map((s) => (
                <span key={String(s.revision)}>{pin(s.revision)}</span>
              ))}
            </details>
          ))}
      </div>
    );
  if (m === "consensus")
    return (
      <Ledger
        rows={list(r.contributors)}
        columns="vintage status count mean dispersion up down entered exited revision_delta composition_delta"
      />
    );
  if (m === "factorSearch")
    return <>
      <Ledger scope="factorSearch" rows={list(r.attempts)} columns="round spec status similar reason score" />
      {list(r.attempts).map((attempt, index) => {
        const coverage = Array.isArray(attempt.coverage) ? list(attempt.coverage)
          : Array.isArray(attempt.coverage_refs) ? attempt.coverage_refs.map(key => obj(obj(r.coverage_catalog)[String(key)])) : [];
        return coverage.length > 0 && (
        <details key={index} open>
          <summary className="cursor-pointer text-sm">
            {label("round")} {String(attempt.round ?? index + 1)} · {label("coverage")}
          </summary>
          <Ledger scope="factorCoverage" rows={coverage} columns="day roster_day known_on known_at members missing unavailable unknown_membership coverage" />
        </details>
      ); })}
    </>;
  if (m === "stream")
    return (
      <>
        <Ledger
          scope="passages"
          rows={list(r.history).map(p => ({ ...p, occurred: p.occurred || p.occurred_date, published: p.published || p.published_date }))}
          columns="occurred published retrieved time_issue reader_check status role speaker locator quote source source_file revision alert prior_alert"
        />
        {action(
          "stream",
          {
            previous: ref,
            event: input.event,
            passages: rows.slice(-1).map((p) => ({
              ...Object.fromEntries(
                "occurred occurred_date published published_date retrieved speaker role locator source source_file excerpt quote low high section_ref"
                  .split(" ").filter(k => k in p).map(k => [k, p[k]]),
              ),
              event: input.event,
              status: p.status === "partial" ? "final" : "correction",
              replaces: p.revision,
              revision: "",
            })),
          },
          "revision",
        )}
        {action("grid", { revisions: [ref] })}
        {action("impact", {
          revisions: [ref],
          instrument: input.instrument,
          tests: [{ metric: "statement", op: "ge", value: 1 }],
          logic: "all",
        })}
        {action("guidance", {
          passages: rows
            .filter((p) => p.status !== "partial" && (!p.reader_check || ["verified", "provided_excerpt"].includes(String(p.reader_check))))
            .map((p) =>
              Object.fromEntries(
                "event occurred occurred_date published published_date retrieved revision speaker role locator source excerpt quote low high section_ref reader_snapshot"
                  .split(" ")
                  .map((k) => [k, p[k]]),
              ),
            ),
        })}
      </>
    );
  if (m === "panelTrial")
    return (
      <>
        {action("recoverTrial", { trial: ref })}
        {action("annotation", { trial: ref, start: r.last, end: r.last, day: r.last })}
      </>
    );
  if (m === "annotation")
    return (
      <>
        <Ledger scope="annotation" rows={[r]} columns="status symbol point hits added removed zone adjustment" />
        <p>{String(input.text)}</p>
        <Link
          className={btn}
          to={
            "/runs/" +
            r.run +
            "?" +
            new URLSearchParams({
              view: "tearsheet",
              report_sha256: String(r.report),
              start: String(input.start),
              end: String(input.end),
              idea: idea.idea_id,
              annotation: ref,
            })
          }
        >
          {label("annotation")} ↗
        </Link>
        {action(
          "annotation",
          { ...input, previous: ref, action: r.status === "save" ? "pause" : "save" },
          r.status === "save" ? "pause" : "save",
        )}
        {r.status === "save" &&
          input.threshold != null &&
          action("sequence", { action: "preview", rule: { revision: ref, chart: true } })}
        {pin(input.evidence)}
        {pin(input.trial)}
      </>
    );
  if (m === "wrapup") return action("attributionReview", { review: ref, panel: r.panel });
  if (m === "attributionReview" && r.basket)
    return <section className="space-y-2 break-words">
      <strong>{label("manualScenario")}</strong> · {String(r.source)}
      <div className="flex flex-wrap gap-1">
        {[r.basket, r.panel, ...(Array.isArray(r.rule) ? r.rule : []), ...(Array.isArray(r.sources) ? r.sources : [])]
          .filter((v, i, all) => all.indexOf(v) === i && history.some(d => d.revision === v))
          .map(v => <span key={String(v)}>{pin(v)}</span>)}
      </div>
      <Ledger scope="attributionReview" rows={[{ ...r, originalTarget: r.original }]} columns="symbol day through current originalTarget target version scenario_version" />
      <Ledger scope="attributionReview" rows={[obj(r.control)]} columns="status count precision" />
      {!!r.first && <><p>{label("firstMismatch")}</p>
        <Ledger scope="attributionReview" rows={[obj(r.first)]} columns="day stage expected actual" /></>}
      <Ledger scope="attributionReview" rows={rows} columns="plan weight quantity fee net nav cash account" />
      {!!r.feasible && <Ledger scope="attributionReview" rows={[obj(r.feasible)]}
        columns="day holdings cash fills limits protectedCash unsettled" />}
      <p>{label("basketFeeBasis")}</p>
      {Array.isArray(r.gaps) && r.gaps.includes("source_has_no_corporate_action_evidence") &&
        <p className="text-warning">{label("noActionSource")}</p>}
      {r.attribution ? <>
        <p>{label("manualEffect")}</p>
        <Ledger scope="attributionReview" rows={[obj(r.attribution)]}
          columns="sizing timing execution fee residual net entry_price exit_price" />
      </> : <p>{label("pending")}</p>}
      {list(r.paths).map(p => <details key={String(p.plan)}>
        <summary className="cursor-pointer">{label(String(p.plan))} · {String(p.account)}</summary>
        <Ledger scope="attributionReview" rows={list(p.rows)}
          columns="day nav cash holdings signal proposed target fee fills flow limits protectedCash unsettled gaps" />
      </details>)}
    </section>;
  if (m === "attributionReview")
    return (
      <>
        {pin(input.review)}
        <Ledger rows={rows} columns="plan weight quantity fee net" />
        <Ledger
          rows={[obj(r.actual)]}
          columns="environment quantity sizing timing fee execution residual net"
        />
      </>
    );
  return null;
}
