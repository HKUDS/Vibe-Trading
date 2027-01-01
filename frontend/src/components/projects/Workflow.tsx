import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useTranslation } from "react-i18next";
import { api, request, type ProjectIdea } from "@/lib/api";
import { PaperPicker, withoutPaper } from "../portfolio/PaperPicker";
import { SelectionDraft } from "./SelectionDraft";
import { sourceHref } from "./Experiment";
import { SelectIdea } from "../portfolio/PortfolioReview";
import { Ledger, useLabels } from "../portfolio/ReviewLedger";
import { Inputs } from "../portfolio/Inputs";
import { draft, is, list, modeFor, obj, type DocumentRow, type Data, type Mode } from "./researchInputs";

const button = "max-w-full rounded-md border bg-background px-3 py-2 text-sm hover:bg-muted break-all";
const endpoint = (id: string) => "/api/projects/ideas/" + encodeURIComponent(id) + "/research";
const path = (project: string, idea: string, revision: string) =>
  "/projects/" + encodeURIComponent(project) + "?" + new URLSearchParams({ idea, revision });
const now = () => new Date().toISOString();
const events = ["quarter", "stream", "guidance", "ownership", "news", "consensus"];
function Ancestors({
  form,
  change,
  fail,
}: {
  form: Data;
  change: (v: Data) => void;
  fail: (s: string) => void;
}) {
  const [source, set] = useState<Data>({}),
    [docs, show] = useState<DocumentRow[]>([]);
  const label = useLabels();
  useEffect(() => {
    let live = true;
    show([]);
    if (source.idea)
      request<{ documents: DocumentRow[] }>(endpoint(String(source.idea)))
        .then((v) => {
          if (live) show(v.documents.filter(is("factorSearch")));
        })
        .catch((e) => fail(String(e)));
    return () => {
      live = false;
    };
  }, [source, fail]);
  return (
    <details>
      <summary>{label("ancestor")}</summary>
      <SelectIdea change={set} />
      {docs.map((d) => (
        <details key={d.revision}>
          <summary>{d.revision}</summary>
          {list(obj(d.document.result).attempts).map((a, i) => (
            <button
              type="button"
              key={i}
              className={button + " w-full [overflow-wrap:anywhere]"}
              aria-label={[i + 1, obj(a.spec).candidate, label(String(a.status)), a.expression].join(" · ")}
              aria-pressed={obj(form.ancestor).revision === d.revision && obj(form.ancestor).round === i + 1}
              disabled={!obj(a.spec).candidate || !!obj(a.spec).features}
              onClick={() =>
                change({
                  ...form,
                  ancestor: { ...source, revision: d.revision, round: i + 1 },
                  candidates: [obj(a.spec).candidate, ...(form.candidates as string[]).slice(1)],
                })
              }
            >
              {i + 1} · {String(obj(a.spec).candidate || a.expression)} · {label(String(a.status))} {String(a.reason || "")}
            </button>
          ))}
        </details>
      ))}
    </details>
  );
}

export function WorkflowEditor({
  mode,
  form,
  history,
  idea,
  change,
  fail,
  stages,
}: {
  mode: Mode;
  form: Data;
  history: DocumentRow[];
  idea: ProjectIdea;
  change: (v: Data) => void;
  fail: (s: string) => void;
  stages: Data[];
}) {
  const label = useLabels(),
    own = history.filter((d) => !d.idea_id || d.idea_id === idea.idea_id);
  const refs = (form.revisions || []) as string[];
  const modelPins = own.filter(is("modelPair")).flatMap((d) =>
    list(obj(d.document.result).rows)
      .filter((r) => r.eligible)
      .map((r) => ({ stage: "model", revision: d.revision, model: r.revision })),
  );
  const choices: Data[] =
    mode === "explain"
      ? own.filter(is("trainedModel")).map((r) => ({ revision: r.revision }))
      : [
          ...modelPins,
          ...stages
            .filter((s) => ["shadow", "backtest"].includes(String(s.stage)) && !s.reason)
            .map(({ stage, source, version, report }) => ({ stage, source, version, report: report || "" })),
        ];
  return (
    <>
      {["rolling", "sequence"].includes(mode) && form.action === "preview" && !obj(form.rule).chart && (
        <>
          <select
            className={button}
            value={String(obj(form.rule).revision || "")}
            onChange={(e) => change({ ...form, rule: { ...obj(form.rule), revision: e.target.value } })}
          >
            <option value="">—</option>
            {own
              .filter((d) =>
                (mode === "rolling"
                  ? ["trainedModel"]
                  : ["quarter", "impact", "guidance", "stream"]
                ).includes(modeFor(d.schema) || ""),
              )
              .map((d) => (
                <option key={d.revision}>{d.revision}</option>
              ))}
          </select>
          {mode === "rolling" && !obj(form.rule).samples && (
            <button
              className={button}
              type="button"
              onClick={() =>
                change({
                  ...form,
                  rule: {
                    ...obj(form.rule),
                    samples: [{ at: "", label_at: "", values: [null, null], label: null }],
                  },
                })
              }
            >
              + {label("samples")}
            </button>
          )}
        </>
      )}
      {["relations", "impact"].includes(mode) && <PaperPicker {...{ form, change, fail }} />}
      {mode === "relations" && (
        <button
          type="button"
          className={button}
          onClick={async () => {
            try {
              const r = await api.getPortfolio();
              change({ ...withoutPaper(form), snapshot_id: r.snapshot?.snapshot_id || "", as_of: now() });
            } catch (e) {
              fail(String(e));
            }
          }}
        >
          {label("holdings")}
        </button>
      )}
      {mode === "factorSearch" && !!form.candidates && <Ancestors {...{ form, change, fail }} />}
      {mode === "quarter" && !(form.local as Data[]).length && (
        <button
          className={button}
          type="button"
          onClick={() =>
            change({
              ...form,
              local: [
                {
                  kind: "call",
                  source: "",
                  version: "1",
                  published: "",
                  received: now(),
                  excerpt: "",
                  partial: false,
                },
              ],
            })
          }
        >
          + {label("docLocal")}
        </button>
      )}
      {["grid", "reaction"].includes(mode) && (
        <div className="max-h-48 space-y-1 overflow-auto">
          {history
            .filter((d) =>
              (mode === "grid"
                ? ["quarter", "facts", "filing", "guidance", "news", "stream"]
                : events
              ).includes(modeFor(d.schema) || ""),
            )
            .map((d) => (
              <label className="block text-sm" key={d.revision}>
                <input
                  type="checkbox"
                  checked={refs.includes(d.revision)}
                  onChange={(e) =>
                    change({
                      ...form,
                      revisions: e.target.checked
                        ? [...refs, d.revision]
                        : refs.filter((r) => r !== d.revision),
                    })
                  }
                />{" "}
                {String(obj(d.document.input).instrument || obj(d.document.input).subject || d.document.subject || "")} ·{" "}
                {label(modeFor(d.schema)!)} · {d.revision}
              </label>
            ))}
        </div>
      )}
      {mode === "grid" && Object.entries(obj(form.edits)).map(([key, text]) => {
        const old = history.find(d => d.revision === form.previous);
        const cell = list(obj(old?.document.result).rows).find(r => r.key === key);
        return <label key={key} className="block break-words">{label("manual")} · {String(cell?.symbol || "")} · {String(cell?.question || "")}
          <textarea className="w-full rounded border p-2" value={String(text ?? "")}
            onChange={e => change({ ...form, edits: { ...obj(form.edits), [key]: e.target.value } })} />
        </label>;
      })}
      {mode === "reaction" && <Bars form={form} change={change} fail={fail} />}
      {["divergence", "explain"].includes(mode) &&
        ["left", "right"].map((k) => (
          <label key={k}>
            {label(k)}{" "}
            <select
              className={button}
              value=""
              onChange={(e) => {
                const pin = choices[+e.target.value];
                change({ ...form, [k]: mode === "explain" ? pin.revision : pin });
              }}
            >
              <option value="" disabled>
                —
              </option>
              {choices.map((s, i) => (
                <option key={i} value={i}>
                  {Object.values(s).join(" · ")}
                </option>
              ))}
            </select>
          </label>
        ))}
      {mode === "explain" &&
        own.filter(is("modelPair")).map((d) => (
          <div key={d.revision}>
            {d.revision}{" "}
            {list(obj(d.document.input).days).map((b) => (
              <span key={String(b.day)}>
                {String(b.day)}{" "}
                {["first", "second"].map((k) => (
                  <button
                    type="button"
                    className={button}
                    key={k}
                    onClick={() => change({ ...form, [k]: { at: b.cutoff, values: b.values } })}
                  >
                    {label(k)}
                  </button>
                ))}
              </span>
            ))}
          </div>
        ))}
    </>
  );
}
function Bars({ form, change, fail }: { form: Data; change: (v: Data) => void; fail: (s: string) => void }) {
  return (
    <label className="block text-xs">
      CSV · day,asset,benchmark,suspended,at
      <input
        type="file"
        accept=".csv"
        className="block w-full"
        onChange={async (e) => {
          const f = e.target.files?.[0];
          if (!f) return;
          try {
            const [header, ...body] = (await f.text()).trim().split(/\r?\n/);
            if (!["day,asset,benchmark", "day,asset,benchmark,suspended,at"].includes(header))
              throw Error(header);
            change({
              ...form,
              source: f.name,
              bars: body.map((line) => {
                const [day, a, b, s = "false", at = ""] = line.split(",");
                if (
                  !a?.trim() ||
                  !b?.trim() ||
                  !Number.isFinite(+a) ||
                  !Number.isFinite(+b) ||
                  !["true", "false", "1", "0"].includes(s)
                )
                  throw Error(line);
                return { day, asset: +a, benchmark: +b, suspended: ["true", "1"].includes(s), at };
              }),
            });
          } catch (e) {
            fail(String(e));
          }
        }}
      />
    </label>
  );
}

function EventResult({ result }: { result: Data }) {
  const label = useLabels();
  return (
    <>
      <p className="text-xs text-muted-foreground">{label("eventMethod")}</p>
      <Ledger
        scope="reaction"
        rows={[result]}
        columns="benchmark clock frequency samples distribution overlap caar p_value reason"
      />
      <Ledger
        scope="reaction"
        rows={list(result.rows)}
        columns="event revision version published received reaction partial entry car abnormal reason"
      />
    </>
  );
}
export function EventPanel() {
  const [query] = useSearchParams(),
    label = useLabels();
  const id = query.get("eventIdea"),
    ref = query.get("eventRevision");
  const [form, set] = useState<Data>(),
    [error, fail] = useState(""),
    [project, assign] = useState(""),
    [saved, show] = useState<Data>(),
    [busy, start] = useState(false);
  useEffect(() => {
    let live = true;
    set(undefined);
    show(undefined);
    if (id && ref)
      Promise.all([api.getProjectIdea(id), request<{ documents: DocumentRow[] }>(endpoint(id))])
        .then(([{ idea }, { documents }]) => {
          if (!live) return;
          const d = documents.find((r) => r.revision === ref && events.includes(modeFor(r.schema) || ""));
          if (!d) throw Error(ref);
          assign(idea.project_id);
          set({
            ...draft("reaction", idea, documents),
            instrument: obj(d.document.input).instrument,
            revisions: [ref],
          });
        })
        .catch((e) => fail(String(e)));
    return () => {
      live = false;
    };
  }, [id, ref]);
  if (!id || !ref) return null;
  const change = (d: Data) => {
    show(undefined);
    set(d);
  };
  return (
    <section className="min-w-0 space-y-3 rounded-lg border bg-card p-4">
      <h2>{label("reaction")}</h2>
      {error && <p role="alert">{error}</p>}
      {form && (
        <>
          <Link className="underline" to={path(project, id, ref)}>
            {ref} ↗
          </Link>
          <Bars {...{ form, change, fail }} />
          <div className="max-h-96 overflow-auto">
            <Inputs name="reaction" value={form} change={(v) => change(obj(v))} />
          </div>
          <button
            className={button}
            disabled={busy}
            onClick={async () => {
              start(true);
              fail("");
              try {
                show(
                  await request<Data>(endpoint(id), {
                    method: "POST",
                    body: JSON.stringify({ schema: "event-reaction/v1", input: form }),
                  }),
                );
              } catch (e) {
                fail(String(e));
              } finally {
                start(false);
              }
            }}
          >
            {label("reaction")}
          </button>
          {saved && (
            <>
              <EventResult result={obj(obj(saved.document).result)} />
              <Link className="underline" to={path(project, id, String(saved.revision))}>
                ↩ {String(saved.revision)}
              </Link>
            </>
          )}
        </>
      )}
    </section>
  );
}
export function WorkflowResult({
  current,
  idea,
  begin,
  select,
  history,
}: {
  current: DocumentRow;
  idea: ProjectIdea;
  begin: (m: Mode, d?: Data) => void;
  select: (v: string) => void;
  history: DocumentRow[];
}) {
  const label = useLabels(),
    { t } = useTranslation(),
    [query] = useSearchParams();
  const mode = modeFor(current.schema)!,
    input = obj(current.document.input),
    result = obj(current.document.result),
    rows = list(result.rows),
    ref = current.revision;
  const back = path(idea.project_id, idea.idea_id, ref);
  const materialKind = (kind: unknown) =>
    label(({ call: "docCall", filing: "docFiling", release: "docRelease" } as Record<string, string>)[String(kind)] || String(kind));
  const pin = (row: Data) => ({ stage: "model", revision: ref, model: row.revision });
  const days = list(input.days),
    points = days.map((r) => ({ at: r.cutoff, values: r.values }));
  const change = (metric: string, symbol = input.instrument, cells?: string[]) =>
    begin("impact", {
      instrument: symbol,
      revisions: [ref],
      as_of: now(),
      logic: "all",
      tests: [{ metric, op: "ge", value: 1 }],
      ...(cells ? { cells } : {}),
    });
  const chosen = query.get("cell");
  useEffect(() => {
    if (chosen) document.getElementById(chosen)?.scrollIntoView?.({ block: "center" });
  }, [chosen, current]);
  const explanation = (r: Data) => (
    <>
      <Ledger rows={[r]} columns="at version value baseline consensus" />
      <Ledger scope="feature" rows={list(r.contributions)} columns="feature input mean scale coefficient contribution" />
    </>
  );
  return (
    <div className="min-w-0 space-y-2">
      {["rolling", "sequence", "workflow"].includes(mode) && (
        <>
          <Ledger
            scope={mode}
            rows={list(result.runs)}
            columns="through start end finished completed available_samples required_samples status version reason"
          />
          {mode !== "workflow" && (
            <>
              <Ledger
                scope={mode}
                rows={rows}
                columns="day at close held streak status version value shift drift error target allowed reasons backfill"
              />
              <Ledger scope={mode} rows={[result]} columns="event symbol scope tickets" />
            </>
          )}
          <button
            className={button}
            onClick={() =>
              begin(mode, { action: result.status === "enabled" ? "pause" : "enable", previous: ref })
            }
          >
            {result.status === "enabled" ? t("automation.pause") : label("enable")}
          </button>
          {result.status === "enabled" && mode !== "workflow" && !obj(result.rule).chart && (
            <button
              className={button}
              onClick={() =>
                begin(mode, {
                  action: "update",
                  previous: ref,
                  rule:
                    mode === "rolling"
                      ? { points: [list(obj(result.rule).points).slice(-1)[0]] }
                      : { closes: [list(obj(result.rule).closes).slice(-1)[0]] },
                })
              }
            >
              + {t("casebook.refreshInputs")}
            </button>
          )}
        </>
      )}
      {["quarter", "guidance", "impact", "trainedModel"].includes(mode) && (
        <button
          className={button}
          onClick={() => {
            const key = mode === "trainedModel" ? "rolling" : "sequence";
            const d = draft(key, idea, history);
            begin(key, { ...d, rule: { ...obj(d.rule), revision: ref } });
          }}
        >
          {label(mode === "trainedModel" ? "rolling" : "sequence")}
        </button>
      )}
      {mode === "relations" && (
        <>
          <Ledger
            rows={rows}
            scope="relations"
            columns="supplier customer issuer active issue percent related direct holdings potential_holdings quote locator source revision"
          />
          <Ledger rows={[result]} columns="paper_account holdings_as_of snapshot_id" />
          <button className={button} onClick={() => change("relationship")}>
            {label("impact")}
          </button>
        </>
      )}
      {events.includes(mode) && (
        <Link
          className={button + " inline-block"}
          to={"/research-lab?" + new URLSearchParams({ eventIdea: idea.idea_id, eventRevision: ref })}
        >
          {label("reaction")} ↗
        </Link>
      )}
      {mode === "reaction" && <EventResult result={result} />}
      {mode === "quarter" && (
        <>
          <Ledger
            rows={rows.map((v) => ({
              docKind: materialKind(v.kind),
              status:
                v.status === "received"
                  ? "docReceived"
                  : v.status === "corrected"
                    ? "docCorrected"
                    : v.status,
              docVersions: v.versions,
              version: v.version,
              source: v.source,
              docLate: v.late,
              docPartial: v.partial,
              docIssue: v.issue,
            }))}
            columns="docKind status docVersions version source docLate docPartial docIssue"
          />
          {list(result.materials).map((r, i) => (
            <details key={i}>
              <summary>
                {materialKind(r.kind)}{" "}
                · {String(r.version)}
                {Boolean(r.published || r.published_date) && <> · {label("published")} {String(r.published || r.published_date)}</>}
                {!r.published && <> · {label("unknown_publication_time")}</>}
                {Boolean(r.received) && <> · {label("received")} {String(r.received)}</>}
              </summary>
              <Ledger rows={[r]} columns="published received source" />
              {sourceHref(r.source) && <a href={sourceHref(r.source)} className="break-all underline"
                target="_blank" rel="noopener noreferrer">{String(r.source)} ↗</a>}
              <blockquote className="max-h-56 overflow-auto whitespace-pre-wrap">
                {String(r.excerpt)}
              </blockquote>
            </details>
          ))}
          <button
            className={button}
            onClick={() =>
              begin("quarter", {
                instrument: input.instrument,
                period_end: input.period_end,
                due: input.due,
                required: input.required,
                cik: input.cik || "",
                local: [],
                previous: ref,
              })
            }
          >
            {label("resume")}
          </button>
          <button
            className={button}
            onClick={() => begin("grid", { ...draft("grid", idea, history), revisions: [ref] })}
          >
            {label("grid")}
          </button>
          {rows
            .filter((r) => r.versions)
            .map((r) => (
              <button className={button} key={String(r.kind)} onClick={() => change(String(r.kind))}>
                {label("impact")} · {String(r.kind)}
              </button>
            ))}
        </>
      )}
      {mode === "grid" && (
        <>
          <Ledger rows={[result]} columns="recomputed version" />
          <button
            className={button}
            onClick={() => begin("grid", { ...input, previous: ref, as_of: now(), edits: {} })}
          >
            {label("resume")}
          </button>
          {rows.map((r) => (
            <article
              id={String(r.key)}
              key={String(r.key)}
              className={"rounded-md border p-3 text-sm " + (chosen === r.key ? "ring-2 ring-primary" : "")}
            >
              <h4 className="font-semibold">
                {String(r.symbol)} · {String(r.question)} ·{" "}
                {label("doc" + String(r.status).replace(/^./, (c) => c.toUpperCase()))}
              </h4>
              <Ledger
                rows={list(r.evidence)}
                columns="quote value currency unit speaker role source locator"
              />
              <Ledger
                rows={[{ docManual: r.manual, docReview: r.needs_review, docReused: r.reused }]}
                columns="docManual docReview docReused"
              />
              {list(r.evidence)
                .filter((v) => v.role !== "analyst")
                .map((v, i) => (
                  <button
                    className={button}
                    key={i}
                    onClick={() =>
                      begin("relations", {
                        ...draft("relations", idea, history),
                        links: [
                          {
                            revision: r.revision,
                            supplier: r.symbol,
                            customer: "",
                            quote: v.quote,
                            name: "",
                            locator: v.locator,
                            start: "",
                            end: "",
                            percent: null,
                          },
                        ],
                      })
                    }
                  >
                    {label("relations")} · {String(v.locator)}
                  </button>
                ))}
              <Link className="underline" to={path(idea.project_id, String(r.idea), String(r.revision))}>
                {String(r.revision)} ↗
              </Link>
              <button
                className={button}
                onClick={() =>
                  begin("grid", { ...input, previous: ref, edits: { [String(r.key)]: r.manual || "" } })
                }
              >
                {label("manual")}
              </button>
              {r.status === "verified" && (
                <>
                  <button
                    className={button}
                    onClick={() => change(String(r.question), r.symbol, [String(r.key)])}
                  >
                    {label("impact")}
                  </button>
                  <button
                    className={button}
                    onClick={() => {
                      const d = draft("thesis", idea, history);
                      begin("thesis", {
                        ...d,
                        instrument: r.symbol,
                        evidence_refs: [
                          { side: "for", revision: ref, locator: r.key, quote: (r.answer as string[])[0] },
                          list(d.evidence_refs)[1],
                        ],
                      });
                    }}
                  >
                    {t("casebook.thesis")}
                  </button>
                </>
              )}
              <SelectionDraft
                value={{ revision: ref, cell: r }}
                project={idea.project_id}
                path={back + "&cell=" + r.key}
              />
            </article>
          ))}
        </>
      )}
      {mode === "factorSearch" && (
        <>
          {!!result.evaluation && (
            <Ledger scope="factorSearch" rows={[obj(result.evaluation)]}
              columns="training_through validation_start validation_end holdout_start" />
          )}
          <Ledger scope="factorSearch" rows={[result]} columns="independent context" />
          {list(result.lineage).map((a) => (
            <div key={String(a.revision)}>
              <Link className="underline" to={path(String(a.project), String(a.idea), String(a.revision))}>
                {String(a.revision)} ↗
              </Link>
              <Ledger scope="factorSearch" rows={[a]} columns="round expression context status reason holdout_start" />
            </div>
          ))}
        </>
      )}
      {mode === "divergence" && (
        <>
          <Ledger scope="divergence" rows={[obj(result.first)]} columns="day stage expected actual" />
          <Ledger scope="divergence" rows={rows} columns="day changes gaps cash_gap residual expected actual" />
          {[input.left, input.right].map((s, i) =>
            obj(s).revision ? (
              <button className={button} key={i} onClick={() => select(String(obj(s).revision))}>
                {String(obj(s).revision)}
              </button>
            ) : null,
          )}
          <Link
            className={button}
            to={"/portfolio?" + new URLSearchParams({ idea: idea.idea_id, revision: ref })}
          >
            {label("allocation")} ↗
          </Link>
        </>
      )}
      {mode === "explain" && (
        <>
          <Ledger rows={[result]} columns="input_change version_change delta" />
          {[input.left, input.right].map((v, i) => (
            <button className={button} key={i} onClick={() => select(String(v))}>
              {String(v)}
            </button>
          ))}
        </>
      )}
      {["trainedModel", "explain"].includes(mode) && rows.map((r, i) => <div key={i}>{explanation(r)}</div>)}
      {mode === "modelPair" && days.length > 1 && (
        <>
          <button
            className={button}
            onClick={() =>
              begin("explain", {
                left: rows[0].revision,
                right: rows[1].revision,
                first: points[0],
                second: points[1],
              })
            }
          >
            {label("explain")}
          </button>
          <button
            className={button}
            onClick={() =>
              begin("divergence", {
                left: pin(rows[0]),
                right: pin(rows[0]),
                start: days[0].day,
                end: days[days.length - 1].day,
              })
            }
          >
            {label("divergence")}
          </button>
          {rows.map((r) => (
            <details key={String(r.revision)}>
              <summary>{String(r.revision)}</summary>
              {list(r.rows).map((d) => (
                <div key={String(d.day)}>
                  {String(d.day)}
                  {explanation(obj(d.explanation))}
                </div>
              ))}
            </details>
          ))}
        </>
      )}
    </div>
  );
}
