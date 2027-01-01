import { Ledger, useLabels } from "../portfolio/ReviewLedger";
import { useLocation } from "react-router";
import { SelectionDraft } from "./SelectionDraft";
import {
  draft,
  is,
  list,
  obj,
  revise,
  type Mode,
  type Data,
  type DocumentRow,
  type Field,
} from "./researchInputs";
import type { ProjectIdea } from "@/lib/api";

type Props = { history: DocumentRow[]; idea: ProjectIdea };
const field = "rounded border bg-background px-2 py-1.5 text-sm min-w-0 max-w-full";
const button = field + " hover:bg-muted";
const choices = ["gross_margin", "revenue_growth", "capex_pct_revenue"];
function facts(history: DocumentRow[], doc: Data) {
  const refs = (doc.facts || []) as string[];
  return history
    .filter((d) => is("facts")(d) && refs.includes(d.revision))
    .flatMap((d) =>
      list(d.document.facts)
        .filter((f) => f.verification_status === "verified")
        .map((f) => ({
          revision: d.revision,
          metric: f.metric,
          scope: f.scope,
          period: f.period_end || f.as_of_date,
          statement: doc.claim,
        })),
    );
}
function proposal(doc: Data): Data {
  const rule = obj(doc.test);
  return {
    metric: rule.metric || "gross_margin",
    scope: rule.scope || "",
    definition: rule.definition || "",
    material: "",
    claim: null,
    alternative: null,
    tolerance: 0,
  };
}
export function InquiryEditor({
  form,
  history,
  idea,
  change,
}: Props & { form: Data; change: (v: Data) => void }) {
  const l = useLabels("inquiry");
  const location = useLocation();
  const find = (ref: Field) => obj(history.find((d) => d.revision === ref)?.document.input);
  const starter: Data = { instrument: idea.instruments?.length === 1 ? idea.instruments[0] : "",
    as_of: new Date().toISOString(), claim: idea.thesis || idea.title || "", alternative: "", facts: [], window: [],
    ...obj(form.baseline) };
  const put = (v: Data) => change({ ...form,
    ...(form.action === "plan" && !form.case_ref && !v.case_ref ? { baseline: starter } : {}), ...v });
  const pick = (key: string, options: DocumentRow[], extra: (v: string) => Data = () => ({})) => (
    <label className="block">
      {l(key)}{" "}
      <select
        className={field}
        value={String(form[key] || "")}
        onChange={(e) => put({ [key]: e.target.value, ...extra(e.target.value) })}
      >
        <option value="">—</option>
        {options.map((d) => (
          <option key={d.revision} value={d.revision}>
            {String(obj(d.document.input).claim || obj(d.document.result).outcome || d.created_at)} ·{" "}
            {d.revision}
          </option>
        ))}
      </select>
    </label>
  );
  const own = history.filter((d) => !d.idea_id || d.idea_id === idea.idea_id);
  const doc = form.case_ref ? find(form.case_ref) : starter;
  const available = facts(history, doc);
  const tx = (k: string, v: Data, set: (d: Data) => void, n = false) => (
    <label key={k} className="grid gap-1 text-xs">
      {l(k)}
      <input
        className={field}
        type={n ? "number" : ["start", "end"].includes(k) ? "date" : "text"}
        step={n ? "any" : undefined}
        placeholder={["as_of", "due"].includes(k) ? "YYYY-MM-DDTHH:mm:ss+08:00"
          : ["claim", "alternative"].includes(k) && n ? "0.18"
          : k === "tolerance" ? "0.01" : undefined}
        required
        value={String(v[k] ?? "")}
        onChange={(e) => set({ [k]: n && e.target.value ? Number(e.target.value) : e.target.value })}
      />
    </label>
  );
  if (form.action === "evaluate") {
    const plan = find(form.plan);
    return (
      <div className="grid gap-3">
        {pick(
          "plan",
          own.filter((d) => is("inquiry")(d) && obj(d.document.result).status === "planned"),
          () => ({ review: "" }),
        )}
        {plan.baseline ? <>
          <label className="flex gap-2 text-sm">
            <input type="checkbox" checked={!!form.derive_quarter}
              onChange={(e) => put({ derive_quarter: e.target.checked })} />
            {l("deriveQuarter")}
          </label>
          {tx("as_of", form, put)}
          {own.filter((d) => is("facts")(d) && d.document.subject === obj(plan.baseline).instrument).map((d) => (
            <label key={d.revision} className="flex gap-2 text-sm">
              <input type="checkbox" checked={((form.observations || []) as string[]).includes(d.revision)}
                onChange={(e) => put({ observations: e.target.checked
                  ? [...((form.observations || []) as string[]), d.revision]
                  : ((form.observations || []) as string[]).filter((v) => v !== d.revision) })} />
              {l("facts")} · {d.revision} · {d.created_at}
            </label>
          ))}
        </> : pick(
          "review", own.filter((d) => is("review")(d) && obj(d.document.input).case_ref === plan.case_ref),
        )}
      </div>
    );
  }
  if (form.action === "scenario") {
    const assessed = history.find((d) => d.revision === form.assessment);
    const recorded = obj(assessed?.document.result);
    const researchOnly = !recorded.case_ref;
    const selected = obj(recorded.selected);
    const base = researchOnly ? obj(recorded.baseline) : find(recorded.case_ref);
    const metric = researchOnly ? selected.metric : base.driver;
    const mapped = researchOnly ? [String(selected.metric || "")] : ((base.mapped as string[]) || []);
    const scope = form.kind === "scope",
      fact = form.kind === "fact";
    return (
      <div className="grid gap-2 text-sm">
        <strong>{l("localScenario")}</strong>
        {String(form.assessment)}
        <div className="flex flex-wrap gap-1">
          {["fact", "assumption", "scope"].map((kind, i) => (
            <button
              type="button"
              key={kind}
              className={button + (form.kind === kind ? " bg-muted font-semibold" : "")}
              aria-pressed={form.kind === kind}
              onClick={() =>
                put({
                  kind,
                  field: i === 0 ? mapped[0] || "" : i === 1 ? metric : "scope",
                  value: null,
                })
              }
            >
              {l(["factInput", "assumptionInput", "expandScope"][i])}
            </button>
          ))}
        </div>
        {fact ? (
          <select
            className={field}
            value={String(form.field)}
            onChange={(e) => put({ field: e.target.value })}
          >
            {mapped.map((k) => (
              <option key={k} value={k}>
                {l(k)}
              </option>
            ))}
          </select>
        ) : (
          l(String(form.field))
        )}
        {researchOnly ? l("ratio") : fact
          ? String(base.currency) + " · " + String(base.scale)
          : scope
            ? String(obj(obj(assessed?.document.result).selected).scope)
            : String((base.periods as number[])?.[0])}
        {tx("value", form, put, !scope)}
        {tx("rationale", form, put)}
        {l("forkBoundary")}
      </div>
    );
  }
  const claims = list(form.dependencies),
    tests = list(form.expectations);
  return (
    <div className="space-y-3 text-sm">
      {pick("case_ref", own.filter(is("thesis")), (ref) => ({
        baseline: ref ? null : starter,
        expectations: [proposal(find(ref))],
        dependencies: [],
        previous: "",
        anomaly: null,
      }))}
      {!form.case_ref && <fieldset className="grid gap-2 rounded border p-3">
        <legend>{l("openPlan")}</legend>
        <label className="flex gap-2">
          <input type="checkbox" checked={starter.reconstruction === true}
            onChange={(e) => put({ baseline: { ...starter, reconstruction: e.target.checked } })} />
          {l("reconstruction")}
        </label>
        {["instrument", "as_of", "claim", "alternative"].map((k) => tx(k, starter, (v) => put({ baseline: { ...starter, ...v } })))}
        {own.filter((d) => is("facts")(d) && d.document.subject === starter.instrument).map((d) => (
          <label key={d.revision} className="flex gap-2">
            <input type="checkbox" checked={((starter.facts || []) as string[]).includes(d.revision)}
              onChange={(e) => put({ baseline: { ...starter, facts: e.target.checked
                ? [...((starter.facts || []) as string[]), d.revision]
                : ((starter.facts || []) as string[]).filter((v) => v !== d.revision) } })} />
            {l("facts")} · {d.revision} · {d.created_at}
          </label>
        ))}
        {list(starter.window).map((w, i) => <div key={i} className="grid gap-2 sm:grid-cols-3">
          {["start", "end", "due"].map((k) => tx(k, w, (v) => put({ baseline: { ...starter,
            window: list(starter.window).map((r,j) => j === i ? { ...r, ...v } : r) } })))}
          <button className={button} type="button" onClick={() => put({ baseline: { ...starter,
            window: list(starter.window).filter((_,j) => j !== i) } })}>−</button>
        </div>)}
        <button className={button} type="button" onClick={() => put({ baseline: { ...starter,
          window: [...list(starter.window), { start: "", end: "", due: "" }] } })}>＋ {l("testInputs")}</button>
      </fieldset>}
      {(
        <>
          <p>
            {String(doc.claim)} / {String(doc.alternative)}
          </p>
          {list(doc.evidence_refs).map((e, i) => (
            <blockquote className="break-words border-l-2 pl-3" key={i}>
              {String(e.quote)} · {String(e.locator)}
            </blockquote>
          ))}
          {doc.review_ref &&
            pick(
              "previous",
              own.filter((d) => is("inquiry")(d) && obj(d.document.input).review === doc.review_ref),
            )}
          <fieldset className="grid gap-2">
            <legend>{l("pinDependency")}</legend>
            {available.map((f, i) => (
              <div key={i} className="flex flex-wrap items-center gap-2">
                <span>
                  {l(String(f.metric))} · {String(f.period)} · {String(f.scope)} · {String(f.revision)}
                </span>
                <button
                  type="button"
                  className={button}
                  onClick={() => put({ dependencies: [...claims, f] })}
                >
                  ＋ {l("pinDependency")}
                </button>
                <button type="button" className={button} onClick={() => put({ anomaly: f })}>
                  {l("testAnomaly")}
                </button>
              </div>
            ))}
            {[...claims, ...(form.anomaly ? [obj(form.anomaly)] : [])].map((c, i) => {
              const isStart = i >= claims.length;
              return (
                <div key={i}>
                  {isStart && l("testAnomaly")} · {l(String(c.metric))} · {String(c.period)}
                  <button
                    type="button"
                    className={button}
                    onClick={() =>
                      put(isStart ? { anomaly: null } : { dependencies: claims.filter((_, j) => i !== j) })
                    }
                  >
                    −
                  </button>
                  {tx("statement", c, (v) =>
                    put(
                      isStart
                        ? { anomaly: { ...c, ...v } }
                        : { dependencies: claims.map((a, j) => (j === i ? { ...c, ...v } : a)) },
                    ),
                  )}
                </div>
              );
            })}
          </fieldset>
          <b>{l("testInputs")}</b>
          <Ledger rows={form.case_ref ? list(obj(doc.test).window) : list(starter.window)} columns="start end due" />
          {tests.map((p, i) => {
            const update = (v: Data) =>
              put({ expectations: tests.map((a, j) => (i === j ? { ...a, ...v } : a)) });
            return (
              <div className="grid gap-2 rounded border p-2 sm:grid-cols-2" key={i}>
                <select
                  className={field}
                  value={String(p.metric)}
                  onChange={(e) => update({ metric: e.target.value })}
                >
                  {choices.map((k) => (
                    <option key={k} value={k}>
                      {l(k)}
                    </option>
                  ))}
                </select>
                {["material", "scope", "definition", "claim", "alternative", "tolerance"].map((k, j) =>
                  tx(k, p, update, j > 2),
                )}
                {!form.case_ref && p.metric === "gross_margin" && (
                  <button type="button" className={button} onClick={() => update({ definition: "gross_profit/revenue" })}>
                    US GAAP · {l("gross_profit")} / {l("revenue")}
                  </button>
                )}
                <button
                  type="button"
                  className={button}
                  onClick={() => put({ expectations: tests.filter((_, j) => i !== j) })}
                >
                  −
                </button>
              </div>
            );
          })}
          <button
            type="button"
            className={button}
            onClick={() => put({ expectations: [...tests, proposal(doc)] })}
          >
            ＋ {l("openPlan")}
          </button>
        </>
      )}
      <SelectionDraft value={{ schema: "research-inquiry/v1", input: form }} project={idea.project_id}
        path={location.pathname + location.search} />
    </div>
  );
}

export function InquiryResult({
  current,
  history,
  idea,
  begin,
  select,
}: Props & { current: DocumentRow; begin: (m: Mode, v?: Data) => void; select: (v: string) => void }) {
  const l = useLabels("inquiry"),
    ref = current.revision,
    input = obj(current.document.input),
    r = obj(current.document.result);
  const buttonFor = (key: string, fn: () => void) => (
    <button type="button" className={button} onClick={fn}>
      {l(key)}
    </button>
  );
  const start = (v: Data) => begin("inquiry", v);
  const plan = (case_ref: Field, previous = "") =>
    start({
      ...draft("inquiry", idea, history),
      case_ref,
      previous,
      expectations: [proposal(obj(history.find((d) => d.revision === case_ref)?.document.input))],
    });
  if (is("facts")(current)) {
    const cases = history.filter((d) => is("thesis")(d) && (!d.idea_id || d.idea_id === idea.idea_id));
    const source: Data = { instrument: current.document.subject, as_of: new Date().toISOString(),
      claim: idea.thesis || idea.title || "", alternative: "", facts: [ref], window: [] };
    return (
      <div className="flex flex-wrap gap-2">
        {cases.length === 0 && facts([current], source).map((f, i) => (
          <button key={"start-"+i} type="button" className={button} onClick={() => start({ action: "plan",
            case_ref: "", baseline: source, anomaly: f, dependencies: [], expectations: [proposal(source)] })}>
            {l("testAnomaly")} · {l(String(f.metric))} · {String(f.period)}
          </button>
        ))}
        {cases.map((c) => {
          const doc = obj(c.document.input);
          const items = facts([current], doc);
          if (!items.length) return null;
          return (
            <details key={c.revision}>
              <summary className={button}>
                {l("testAnomaly")} · {String(doc.claim)} · {c.revision}
              </summary>
              {items.map((f, i) => (
                <button
                  className={button}
                  key={i}
                  type="button"
                  onClick={() =>
                    start({
                      ...draft("inquiry", idea, history),
                      case_ref: c.revision,
                      anomaly: f,
                      expectations: [proposal(doc)],
                    })
                  }
                >
                  {l(String(f.metric))} · {String(f.period)} · {String(f.scope)}
                </button>
              ))}
            </details>
          );
        })}
      </div>
    );
  }
  if (is("thesis")(current)) {
    const previous = input.review_ref
      ? history.find((d) => is("inquiry")(d) && obj(d.document.input).review === input.review_ref)
      : null;
    return buttonFor(previous ? "followTest" : "openPlan", () => plan(ref, previous?.revision));
  }
  if (is("review")(current))
    return (
      <>
        {history
          .filter(
            (d) =>
              is("inquiry")(d) &&
              obj(d.document.input).case_ref === input.case_ref &&
              obj(d.document.result).selected,
          )
          .map((d) => (
            <button
              key={d.revision}
              type="button"
              className={button}
              onClick={() => start({ action: "evaluate", plan: d.revision, review: ref })}
            >
              {l("checkEvidence")} · {d.revision}
            </button>
          ))}
      </>
    );
  if (!is("inquiry")(current)) return null;
  const review = history.find((d) => d.revision === input.review);
  const next = history.find((d) => is("thesis")(d) && obj(d.document.input).review_ref === input.review);
  const base = obj(history.find((d) => d.revision === r.case_ref)?.document.input);
  const pins = [
    input.case_ref,
    input.previous,
    input.plan,
    input.review,
    input.assessment,
    ...((obj(input.baseline).facts || []) as string[]),
    ...((input.observations || []) as string[]),
    ...list(r.dependencies).map((d) => d.revision),
    ...list(r.rows).map((d) => d.revision),
    ...list(r.rows).flatMap((row) => list(row.components).map((v) => v.revision)),
  ];
  return (
    <section className="space-y-3 rounded-md border p-3 text-sm break-words">
      <div className="flex flex-wrap gap-2">
        {Array.from(new Set(pins)).map((p) =>
          typeof p === "string" && p ? (
            <button key={p} className={button} onClick={() => select(p)}>
              ↩ {p}
            </button>
          ) : null,
        )}
      </div>
      {input.action === "plan" && (
        <>
          <p>
            {String(r.claim)} / {String(r.alternative)}
          </p>
          <Ledger
            scope="inquiry"
            rows={list(r.tests)}
            columns="metric scope definition material claim alternative tolerance distance prior_samples repeated"
          />
          {r.selected ? (
            <div className="space-y-2">
              <b>
                {l("testChoice")} · {l(String(obj(r.selected).metric))} · {String(obj(r.selected).material)}
              </b>
              <Ledger rows={list(r.window)} columns="start end due" />
              {input.case_ref && buttonFor("review", () =>
                begin("review", { ...draft("review", idea, history), case_ref: input.case_ref }),
              )}
              {buttonFor("checkEvidence", () => start({ action: "evaluate", plan: ref, review: "",
                ...(!input.case_ref ? { observations: [], as_of: new Date().toISOString() } : {}) }))}
            </div>
          ) : (
            <p>{l("testLater")}</p>
          )}
        </>
      )}
      {obj(r.baseline).reconstruction === true && <p>{l("reconstruction")}</p>}
      {r.historical && (
        <p>
          {l("historicalCheck")} · {String(r.planned_at)}
        </p>
      )}
      {!!r.simulated && (
        <>
          <b>{l("localScenario")}</b> · {String(input.rationale)}
          <p>{l("forkBoundary")}</p>
          <Ledger scope="inquiry"
            rows={[r]}
            columns="before after scale currency baseline_per_share per_share delta explicit terminal equity prior_mean mean gaps"
          />
        </>
      )}
      {!!r.outcome && (
        <>
          <strong>
            {l(String(r.outcome) + "Result")} · {typeof r.mean === "number" ? (r.mean * 100).toFixed(3) + "%" : "—"}
          </strong>
          <Ledger scope="inquiry" rows={list(r.rows).map(row => ({ ...row, formula: row.calculation }))}
            columns="period value issue quote formula published revision locator" />
          {list(r.rows).filter((row) => list(row.components).length > 0).map((row, i) => (
            <details key={i}>
              <summary>{String(row.period)} · {l("deriveQuarter")}</summary>
              <Ledger scope="inquiry" rows={list(row.components)}
                columns="metric start end value currency revision locator published source" />
            </details>
          ))}
        </>
      )}
      {list(r.dependencies).map((d, i) => (
        <article className="border-l-2 pl-3" key={i}>
          <strong>{String(d.statement)}</strong> · {l(String(d.metric))} · {String(d.period)} ·{" "}
          {String(d.value)} {String(d.currency || d.unit)}
          <details>
            <summary className="cursor-pointer text-primary">{l("source")} · {String(d.locator)}</summary>
            <blockquote className="max-h-64 overflow-auto whitespace-pre-wrap p-2">{String(d.quote || "")}</blockquote>
          </details>
          {!!d.status && (
            <p>
              {l(String(d.status) + "Status")} {String(obj(d.correction).delta ?? "")}
            </p>
          )}
          {Array.isArray(d.new_period) && d.new_period.length > 0 && (
            <p>
              {l("periodUpdate")} ·{" "}
              {d.new_period.map((p) => (
                <button className={button} key={String(p)} onClick={() => select(String(p))}>
                  {String(p)}
                </button>
              ))}
            </p>
          )}
        </article>
      ))}
      {(review || (input.action === "evaluate" && r.baseline)) && (
        <div className="flex flex-wrap gap-2">
          {buttonFor("localScenario", () =>
            start({
              action: "scenario",
              assessment: ref,
              kind: "assumption",
              field: r.baseline ? obj(r.selected).metric : base.driver,
              value: null,
              rationale: "",
            }),
          )}
          {r.baseline ? buttonFor("followTest", () => start({ action: "plan", case_ref: "", previous: ref,
            baseline: { ...obj(r.baseline), as_of: obj(r.baseline).reconstruction ? r.as_of : new Date().toISOString(),
              facts: Array.from(new Set([...((obj(r.baseline).facts || []) as string[]), ...((r.observations || []) as string[])])), window: [] },
            expectations: [Object.fromEntries(["metric", "material", "scope", "definition", "claim", "alternative", "tolerance"]
              .map(k => [k, obj(r.selected)[k]]))], dependencies: [] })) : next
            ? buttonFor("followTest", () => plan(next.revision, ref))
            : review && buttonFor("revision", () => begin("thesis", revise(review, history)))}
        </div>
      )}
    </section>
  );
}
