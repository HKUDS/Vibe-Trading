import { RotateCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { request, api, type ProjectIdea, type ProjectIdeaSummary, type ProjectSummary } from "@/lib/api";
import { errorText } from "@/lib/projects";
import type { Entry } from "../research/Evidence";
import {
  draft,
  modeFor,
  displayDate,
  recordName,
  revise,
  is,
  list,
  obj,
  schemas,
  type Mode,
  type DocumentRow,
  type Data,
} from "./researchInputs";
import { Raw, ReviewResults, Stages, Valuation, Observed } from "./ResearchResults";
import Editor from "./ResearchEditor";

const control =
  "min-w-0 max-w-full rounded-md border bg-background px-2 py-1.5 text-xs hover:bg-muted disabled:opacity-50";
const primary = "rounded-md bg-primary px-3 py-2 text-primary-foreground disabled:opacity-50";
const endpoint = (idea: string) => "/api/projects/ideas/" + encodeURIComponent(idea) + "/research";
export function ResearchBook({
  idea,
  entries = [],
  changed,
  factors,
}: {
  idea: ProjectIdea;
  entries?: Entry[];
  changed?: () => void;
  factors?: string[];
}) {
  const { t } = useTranslation();
  const [data, setData] = useState<Data>();
  const [mode, setMode] = useState<Mode>(idea.kind === "hypothesis" ? "facts" : "factors");
  const [editing, edit] = useState(false);
  const editor = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (editing) editor.current?.scrollIntoView?.({ block: "start" });
  }, [editing, mode]);
  const [text, setText] = useState("");
  const [asOf, setAsOf] = useState("");
  const [raw, setRaw] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, fail] = useState("");
  const [notice, setNotice] = useState("");
  const [previous, setPrevious] = useState("");
  const [watch, setWatch] = useState<Data>();
  const [version, refresh] = useState(0);
  const [selected, select] = useState(
    () => new URLSearchParams(window.location.search).get("revision") ?? "",
  );
  const path = endpoint(idea.idea_id);
  const history = (data?.documents ?? []) as unknown as DocumentRow[];
  useEffect(() => {
    let live = true;
    request<Data>(path)
      .then((r) => {
        if (live) setData(r);
      })
      .catch((e) => {
        if (live) fail(errorText(e, t("projects.loadError")));
      });
    return () => {
      live = false;
    };
  }, [path, t, version]);
  function begin(key: Mode, initial?: Data, prior = "") {
    setMode(key);
    setAsOf("");
    setPrevious(prior);
    const values = initial ?? draft(key, idea, history, entries);
    if (key === "factors" && factors && factors.length >= 2) {
      values.base = factors.slice(0, -1);
      values.candidate = factors[factors.length - 1];
    }
    setText(JSON.stringify(values, null, 2));
    setRaw(false);
    edit(true);
    setNotice("");
    fail("");
    setWatch(undefined);
  }
  const modes: Mode[] =
    idea.kind === "hypothesis"
      ? [
          "facts",
          "filing",
          "compare",
          "thesis",
          "review",
          "watch",
          "forecast",
          "settle",
          "macro",
          "coverage",
          "arms",
        ]
      : [
          "factors",
          ...(idea.kind === "strategy" ? ["pair" as Mode] : []),
          "macro",
          "coverage",
          "verify",
          "arms",
          "watch",
        ];
  async function submit() {
    setBusy(true);
    fail("");
    setNotice("");
    try {
      const input = watch ?? JSON.parse(text);
      if (mode === "factors" && !input.test_end) delete input.test_end;
      if (
        mode === "factors" &&
        input.membership?.length === 1 &&
        !input.membership[0].day &&
        !input.membership[0].known_on &&
        input.membership[0].members?.every((v: string) => !v)
      )
        input.membership = [];
      if (mode === "thesis") {
        for (const key of ["dcf", "opening", "drivers"]) {
          for (const [name, value] of Object.entries(input[key] ?? {})) {
            if (value == null || (Array.isArray(value) && value.every((x) => x == null)))
              delete input[key][name];
          }
        }
        for (const key of ["baseline_basis", "basis"]) if (!input[key]) input[key] = null;
      }
      if (mode === "thesis" && input.kind === "direction" && !input.review_ref) {
        input.scenarios = [];
        input.opening = {};
        input.dcf = {};
        input.drivers = {};
        input.mapped = [];
        input.basis = null;
        input.baseline_basis = null;
      }
      if (mode === "thesis" && input.kind === "direction") input.scenarios = [];
      if (mode === "forecast" && !input.market_at) input.market_at = null;
      const result = await request<Data>(path, {
        method: "POST",
        body: JSON.stringify({
          schema: schemas[mode],
          input,
          confirm: !!watch,
          ...(previous ? { previous } : {}),
          ...(mode === "facts" ? { as_of: asOf || new Date().toISOString() } : {}),
        }),
      });
      if (mode === "watch" && !watch) {
        setWatch(result);
        return;
      }
      setNotice(
        mode === "verify" ? t("casebook.integrity") + " · " + String(result.sha256) : t("projects.save"),
      );
      edit(false);
      setWatch(undefined);
      refresh((v) => v + 1);
      select(String(result.revision ?? ""));
      changed?.();
    } catch (e) {
      fail(errorText(e, t("projects.saveError")));
    } finally {
      setBusy(false);
    }
  }
  const current = history.find((r) => r.revision === selected) ?? history[0];
  let form: Data | undefined;
  try {
    form = JSON.parse(text);
  } catch {
    /* Raw input stays editable. */
  }
  const doc = current?.document;
  const input = obj(doc?.input);
  const calibration = obj(data?.calibration);
  return (
    <section className="min-w-0 space-y-4 rounded-xl border border-stone-300/70 bg-[#fffcf5] p-3 text-xs leading-relaxed shadow-sm dark:border-border dark:bg-card [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center justify-between gap-1">
        <h3 className="flex items-center gap-2 text-sm font-semibold">
          {editing
            ? t("casebook." + mode, { defaultValue: mode })
            : idea.kind === "strategy"
              ? t("casebook.stages")
              : current
                ? t("casebook." + (modeFor(current.schema) ?? "watch"), { defaultValue: t("casebook.book") })
                : t("casebook.addData")}
        </h3>
        <button
          type="button"
          className="text-muted-foreground hover:underline"
          onClick={() => {
            fail("");
            refresh((v) => v + 1);
          }}
        >
          <RotateCw size={13} className="me-1 inline" /> {t("projects.refresh")}
        </button>
      </div>
      {data && idea.kind === "strategy" && <Stages data={data} />}
      {!current && !editing && (
        <div className="flex flex-wrap gap-2">
          <select
            disabled={busy || !data || editing}
            className={control + " flex-1"}
            aria-label={t("projects.kind")}
            value={mode}
            onChange={(e) => begin(e.target.value as Mode)}
          >
            {modes.map((m) => (
              <option value={m} key={m}>
                {t("casebook." + m, { defaultValue: String(m) })}
              </option>
            ))}
          </select>
          {!editing && (
            <button type="button" className={primary} onClick={() => begin(mode)} disabled={!data}>
              {t("casebook.add")}
            </button>
          )}
        </div>
      )}
      {editing && (
        <div ref={editor} className="scroll-mt-12 space-y-3 rounded-lg border bg-muted/20 p-3">
          <div className="flex flex-wrap items-center gap-2">
            <label className="cursor-pointer underline">
              {t("casebook.import")}
              <input
                className="sr-only"
                type="file"
                accept=".json"
                onChange={async (e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (!file) return;
                  try {
                    const parsed = JSON.parse(await file.text());
                    const imported = modes.find((m) => schemas[m] === parsed.schema);
                    if (parsed.schema && !imported) throw new Error("schema");
                    if (imported) setMode(imported);
                    setPrevious(imported ? (parsed.previous ?? "") : previous);
                    setAsOf(imported ? (parsed.as_of ?? "") : "");
                    setText(JSON.stringify(imported ? parsed.input : parsed, null, 2));
                    fail("");
                    setRaw(false);
                    setWatch(undefined);
                  } catch {
                    fail(t("projects.saveError"));
                  }
                }}
              />
            </label>
            <button type="button" className="ms-auto underline" onClick={() => setRaw(!raw)}>
              {raw ? t("projects.edit") : "JSON"}
            </button>
          </div>

          {mode === "facts" && (
            <label className="block">
              {t("casebook.as_of")}
              <input
                className={control + " mt-1 w-full"}
                placeholder={new Date().toISOString()}
                value={asOf}
                onChange={(e) => setAsOf(e.target.value)}
              />
            </label>
          )}
          {mode === "thesis" && <p>{t("casebook.modelHint")}</p>}
          {mode === "arms" && <p>{t("casebook.armHint")}</p>}
          {mode === "review" && <p>{t("casebook.reviewHint")}</p>}
          {mode === "watch" && <p>{t("casebook.watchHint")}</p>}
          {watch ? (
            <Raw value={watch} title={t("casebook.watch")} />
          ) : !raw &&
            (mode === "arms" || mode === "verify" || (mode === "factors" && list(form?.bars).length > 25)) ? (
            <p className="rounded-md border border-dashed p-4">
              {form && Object.keys(form).length > 0 && !(mode === "verify" && !form.sha256)
                ? "✓ " + t("casebook.import")
                : t("casebook.import")}
            </p>
          ) : raw || !form ? (
            <textarea
              dir="ltr"
              className="h-72 w-full rounded border bg-background p-2 font-mono"
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          ) : (
            <Editor
              name=""
              value={form}
              history={history}
              change={(v) => setText(JSON.stringify(v, null, 2))}
            />
          )}
          {watch && (
            <p>
              + {String(watch.added)}　− {String(watch.removed)}　{String(watch.rule)}
            </p>
          )}
          <div className="sticky bottom-0 flex flex-wrap gap-3 border-t bg-background p-2 shadow-sm">
            {watch && (
              <button
                type="button"
                className={control}
                onClick={() => {
                  setWatch(undefined);
                  fail("");
                }}
              >
                {t("casebook.retryDraft")}
              </button>
            )}
            <button type="button" className={primary} disabled={busy} onClick={() => void submit()}>
              {t(
                mode === "watch" && !watch
                  ? "casebook.preview"
                  : mode === "verify"
                    ? "casebook.verify"
                    : "projects.save",
              )}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                edit(false);
                setWatch(undefined);
                fail("");
              }}
            >
              {t("projects.close")}
            </button>
          </div>
        </div>
      )}
      {error && (
        <p role="alert" className="break-words text-destructive">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="break-all text-emerald-800 dark:text-emerald-300">
          ✓ {notice}
        </p>
      )}
      {!editing && current && doc && (
        <>
          {!is("thesis")(current) && recordName(current) && (
            <p className="text-sm text-muted-foreground">{recordName(current)}</p>
          )}
          {is("compare")(current) && <ReviewResults value={doc} />}
          {is("filing")(current) && (
            <details>
              <summary className="cursor-pointer font-medium">
                {String(input.subject)} · {String(input.section)}
              </summary>
              <a target="_blank" rel="noreferrer" className="underline" href={String(input.url)}>
                {String(input.method)} ↗
              </a>
              <blockquote className="max-h-72 overflow-y-auto whitespace-pre-line border-s-2 ps-2">
                {String(input.excerpt)}
              </blockquote>
            </details>
          )}
          {!editing && (is("facts")(current) || is("filing")(current)) && (
            <button
              type="button"
              className={control}
              onClick={() =>
                begin("compare", draft("compare", idea, [current, ...history.filter((d) => d !== current)]))
              }
            >
              {t("casebook.compare")}
            </button>
          )}
          {is("facts")(current) && (
            <>
              <strong>{String(doc.subject)}</strong>
              {list(doc.sources).map((s, i) => (
                <blockquote className="max-h-52 overflow-y-auto whitespace-pre-line border-s-2 ps-2" key={i}>
                  <a className="underline" href={String(s.url)} rel="noreferrer" target="_blank">
                    {String(s.id)} ↗
                  </a>{" "}
                  {String(s.excerpt ?? "")}
                </blockquote>
              ))}
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  className={control}
                  onClick={() => begin("facts", doc, current.revision)}
                >
                  {t("casebook.correction")}
                </button>
                {idea.kind === "hypothesis" && (
                  <button
                    type="button"
                    className={control}
                    onClick={() => begin("thesis", draft("thesis", idea, [current, ...history]))}
                  >
                    {t("casebook.thesis")}
                  </button>
                )}
              </div>
            </>
          )}
          {is("thesis")(current) && (
            <>
              <p className="text-sm font-medium">{String(input.claim)}</p>
              <p className="text-muted-foreground">
                {t("casebook.alternative")} · {String(input.alternative)}
              </p>
              {list(input.evidence_refs).map((e, i) => (
                <blockquote key={i} className="border-s-2 ps-2">
                  <button className="underline" type="button" onClick={() => select(String(e.revision))}>
                    {t(e.side === "for" ? "casebook.option_for" : "casebook.option_against")}
                  </button>
                  <span className="ms-2">{String(e.quote)}</span>
                </blockquote>
              ))}
              <p>
                {fmtKind(String(input.kind))} · {String(input.basis ?? "")}
              </p>
              <Valuation value={obj(doc.valuation)} />
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  className={control}
                  onClick={() =>
                    begin("review", { ...draft("review", idea, history), case_ref: current.revision })
                  }
                >
                  {t("casebook.review")}
                </button>
                <Link
                  className={control}
                  to={"/scheduled?project=" + idea.project_id + "&review=" + current.revision}
                >
                  {t("projects.review")}
                </Link>
              </div>
            </>
          )}
          {is("review")(current) && (
            <>
              <button type="button" className="underline" onClick={() => select(String(input.case_ref))}>
                {t("casebook.claim")}
              </button>
              <ReviewResults value={doc} />
              <Valuation value={obj(doc.valuation)} />
              <button
                type="button"
                className={control}
                onClick={() => begin("thesis", revise(current, history))}
              >
                {t("casebook.revise")}
              </button>
            </>
          )}
          {is("watch")(current) && (
            <>
              <p>
                {String(doc.rule)} · {String(doc.members)}
              </p>
              <Link
                className={control}
                to={"/scheduled?project=" + idea.project_id + "&watch=" + current.revision}
              >
                {t("projects.review")}
              </Link>
            </>
          )}
          {(is("forecast")(current) || is("settle")(current)) && (
            <>
              <p>
                {String(input.event ?? input.result)} · {String(input.probability ?? input.forecast)}
              </p>
              <p>
                Brier · {String(calibration.paired_brier ?? "—")} / {String(calibration.market_brier ?? "—")}
                　n = {String(calibration.paired)}
              </p>
              <p>
                {t("casebook.pending")} {String(calibration.pending)} · {t("casebook.option_cancelled")}{" "}
                {String(calibration.cancelled)} · {t("casebook.market")} {t("casebook.missing")}{" "}
                {String(calibration.missing_market)} · Brier {String(calibration.brier ?? "—")}
              </p>
              <Observed value={calibration} />
              <Raw title={t("casebook.forecast")} value={calibration} />
            </>
          )}
          {doc.result != null && <Summary value={obj(doc.result)} />}
          {current.comparison && <Summary value={current.comparison} />}
          <div className="flex flex-wrap items-center gap-2 border-t pt-3">
            {!editing &&
              (is("compare")(current) ||
                is("macro")(current) ||
                is("factors")(current) ||
                is("coverage")(current) ||
                is("arms")(current)) && (
                <button
                  type="button"
                  className={control}
                  onClick={() =>
                    begin(
                      (Object.keys(schemas) as Mode[]).find((m) => is(m)(current))!,
                      input,
                    )
                  }
                >
                  {t("casebook.retryDraft")}
                </button>
              )}

            <select
              className={control + " flex-1"}
              aria-label={t("casebook.addData")}
              value=""
              onChange={(e) => begin(e.target.value as Mode)}
            >
              <option disabled value="">
                {t("casebook.addData")}
              </option>
              {modes.map((m) => (
                <option key={m} value={m}>
                  {t("casebook." + m, { defaultValue: m })}
                </option>
              ))}
            </select>
          </div>
          {history.length > 1 && (
            <label className="flex flex-wrap items-center gap-2 text-muted-foreground">
              {t("casebook.history")}
              <select
                className={control + " flex-1 text-foreground"}
                value={current.revision}
                onChange={(e) => select(e.target.value)}
              >
                {history.map((d, i) => (
                  <option key={d.revision} value={d.revision}>
                    {[
                      history.length - i,
                      t("casebook." + (modeFor(d.schema) ?? "watch"), { defaultValue: t("casebook.book") }),
                      recordName(d),
                      displayDate(d.created_at),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </option>
                ))}
              </select>
            </label>
          )}
          <Raw title={t("casebook.viewDetails")} value={{ revision: current.revision, ...doc }} />
        </>
      )}
      {Object.keys(obj(data?.prices)).length > 0 && <Raw title={t("casebook.price")} value={data?.prices} />}
    </section>
  );
  function fmtKind(k: string) {
    return t("casebook." + k, { defaultValue: k });
  }
}
function Summary({ value }: { value: Data }) {
  const { t } = useTranslation();
  return (
    <>
      <Observed value={value} />
      {Array.isArray(value.coverage) && (
        <details open={value.status !== "measured"}>
          <summary className="cursor-pointer">
            {t("casebook.coverage")} · {value.coverage.length}
          </summary>
          <div className="max-h-56 overflow-y-auto">
            {list(value.coverage).map((r) => (
              <p key={String(r.day)} className="border-b py-1 tabular-nums">
                {String(r.day)} · {typeof r.coverage === "number" ? (r.coverage * 100).toFixed(1) + "%" : "—"}{" "}
                · n = {String(r.member_count ?? (Array.isArray(r.members) ? r.members.length : 0))}
                {[r.missing, r.unavailable].map(
                  (items, i) =>
                    Array.isArray(items) &&
                    items.length > 0 && (
                      <span key={i} className="text-amber-900 dark:text-amber-300">
                        {" "}
                        · {i ? t("casebook.factors") : t("casebook.missing")} {items.join(", ")}
                      </span>
                    ),
                )}
              </p>
            ))}
          </div>
        </details>
      )}
      {list(value.gaps).map((g, i) => (
        <p className="text-amber-900 dark:text-amber-300" key={i}>
          {t("casebook.gap")} · {String(g.day ?? g.row)} · {String(g.reason)} · {String(g.source ?? "—")}
        </p>
      ))}
      {value.comparable != null && (
        <p
          className={
            value.comparable ? "text-emerald-800 dark:text-emerald-300" : "text-amber-900 dark:text-amber-300"
          }
        >
          {t("casebook.coverage")} · {String(value.last ?? "—")} · {t("casebook.gap")}{" "}
          {list(value.gaps).length}
        </p>
      )}
      <dl className="space-y-1">
        {value.biased === true && (
          <p className="text-amber-900 dark:text-amber-300">{t("casebook.biased")}</p>
        )}
        {value.duplicate != null && (
          <p className="text-amber-900 dark:text-amber-300">
            {t("casebook.duplicate")} · {String(value.duplicate)}
          </p>
        )}
        {value.status != null && value.status !== "measured" && (
          <p className="font-medium">
            {t("casebook." + value.status, { defaultValue: t("casebook.blocked") })}
          </p>
        )}
        {value.status === "insufficient" && <p>{t("casebook.blocked")}</p>}
        {Array.isArray(value.selected) && !value.selected.length && <p>{t("casebook.missing")}</p>}
        {Array.isArray(value.tasks) && (
          <Raw title={t("casebook.arms") + " · " + value.tasks.length} value={value.tasks} />
        )}
      </dl>
    </>
  );
}
export function WorkspaceBook({ entries, factors }: { entries: Entry[]; factors?: string[] }) {
  const { t } = useTranslation();
  const [projects, setProjects] = useState<ProjectSummary[]>();
  const [ideas, setIdeas] = useState<ProjectIdeaSummary[]>([]);
  const [idea, setIdea] = useState<ProjectIdea>();
  const [failed, fail] = useState(false);
  return (
    <details
      className="my-2 rounded-lg border p-2 text-xs"
      onToggle={(e) => {
        if (e.currentTarget.open && !projects)
          api
            .listProjects()
            .then((r) => setProjects(r.projects))
            .catch(() => fail(true));
      }}
    >
      <summary className="cursor-pointer font-medium">
        {t(factors ? "casebook.factors" : "casebook.book")}
      </summary>
      <a href="/projects" className="my-2 block underline">
        {t("projects.addIdea")}
      </a>
      <select
        className={control + " mb-2 w-full"}
        aria-label={t("projects.linkedProjects")}
        onChange={(e) => {
          setIdea(undefined);
          setIdeas([]);
          if (e.target.value)
            api
              .getProject(e.target.value)
              .then((p) =>
                setIdeas(
                  p.ideas.filter((i) => (factors ? i.kind !== "hypothesis" : i.kind === "hypothesis")),
                ),
              )
              .catch(() => fail(true));
        }}
      >
        <option value="">{t("projects.linkedProjects")}</option>
        {projects?.map((p) => (
          <option key={p.project_id} value={p.project_id}>
            {p.name}
          </option>
        ))}
      </select>
      {!!ideas.length && (
        <select
          aria-label={t("projects.ideas")}
          className={control + " w-full"}
          onChange={(e) => {
            setIdea(undefined);
            if (e.target.value)
              api
                .getProjectIdea(e.target.value)
                .then((r) => setIdea(r.idea))
                .catch(() => fail(true));
          }}
        >
          <option value="">{t("projects.ideas")}</option>
          {ideas.map((i) => (
            <option key={i.idea_id} value={i.idea_id}>
              {i.title}
            </option>
          ))}
        </select>
      )}
      {failed && <p role="alert">{t("projects.loadError")}</p>}
      {idea && <ResearchBook key={idea.idea_id} idea={idea} entries={entries} factors={factors} />}
    </details>
  );
}
