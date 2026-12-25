import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { request, api, type ProjectIdea, type ProjectIdeaSummary, type ProjectSummary } from "@/lib/api";
import { errorText } from "@/lib/projects";
import type { Entry } from "../research/Evidence";
import {
  draft,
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
    setPrevious(prior);
    const values = initial ?? draft(key, idea, history, entries);
    if (key === "factors" && factors && factors.length >= 2) {
      values.base = factors.slice(0, -1);
      values.candidate = factors[factors.length - 1];
    }
    setText(JSON.stringify(values, null, 2));
    setRaw(key === "arms" || key === "verify");
    edit(true);
    setNotice("");
    fail("");
    setWatch(undefined);
  }
  const modes: Mode[] =
    idea.kind === "hypothesis"
      ? ["facts", "thesis", "review", "watch", "forecast", "settle", "macro", "coverage", "arms"]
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
          ...(mode === "facts"
            ? { as_of: input.sources?.[0]?.retrieved_at || new Date().toISOString() }
            : {}),
        }),
      });
      if (mode === "watch" && !watch) {
        setWatch(result);
        return;
      }
      setNotice(mode === "verify" ? String(result.sha256) : String(result.revision));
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
    <section className="min-w-0 space-y-3 border-t pt-4 text-xs leading-relaxed [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center justify-between gap-1">
        <h3 className="text-sm font-semibold">
          {t(
            idea.kind === "strategy"
              ? "casebook.stages"
              : idea.kind === "factor"
                ? "casebook.factors"
                : "casebook.book",
          )}
        </h3>
        <button
          type="button"
          className="text-muted-foreground hover:underline"
          onClick={() => {
            fail("");
            refresh((v) => v + 1);
          }}
        >
          {t("projects.refresh")}
        </button>
      </div>
      {data && idea.kind === "strategy" && <Stages data={data} />}
      <div className="flex flex-wrap gap-2">
        <select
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
      {editing && (
        <div ref={editor} className="scroll-mt-12 space-y-3 rounded-lg border bg-muted/20 p-3">
          <div className="flex flex-wrap items-center gap-2">
            <strong>{t("casebook." + mode, { defaultValue: String(mode) })}</strong>
            <label className="cursor-pointer underline">
              {t("casebook.import")}
              <input
                className="sr-only"
                type="file"
                accept=".json"
                onChange={async (e) => {
                  const file = e.target.files?.[0];
                  if (!file) return;
                  try {
                    const parsed = JSON.parse(await file.text());
                    setText(JSON.stringify(parsed.schema === schemas[mode] ? parsed.input : parsed, null, 2));
                    setRaw(true);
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
          {previous && <p>{previous}</p>}
          {mode === "thesis" && <p>{t("casebook.modelHint")}</p>}
          {mode === "arms" && <p>{t("casebook.armHint")}</p>}
          {mode === "review" && <p>{t("casebook.reviewHint")}</p>}
          {mode === "watch" && <p>{t("casebook.watchHint")}</p>}
          {watch ? (
            <Raw value={watch} title={t("casebook.watch")} />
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
          <div className="flex gap-3">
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
        <p role="status" className="break-all text-success">
          ✓ {notice}
        </p>
      )}
      {!!history.length && (
        <select
          className={control + " w-full"}
          aria-label={t("casebook.history")}
          value={current?.revision}
          onChange={(e) => select(e.target.value)}
        >
          {history.map((d) => (
            <option value={d.revision} key={d.revision}>
              {t(
                "casebook." + (Object.keys(schemas).find((k) => schemas[k as Mode] === d.schema) ?? "watch"),
                { defaultValue: d.schema },
              )}{" "}
              ·{" "}
              {[
                d.document.subject ?? obj(d.document.input).instrument ?? obj(d.document.input).candidate,
                d.revision,
              ]
                .filter(Boolean)
                .join(" · ")}
            </option>
          ))}
        </select>
      )}
      {current && doc && (
        <>
          <p className="select-all break-all font-mono text-[10px] text-muted-foreground">
            {is("thesis")(current) ? "thesis:" : is("facts")(current) ? "facts:" : ""}
            {current.revision}
          </p>
          {is("facts")(current) && (
            <>
              <strong>{String(doc.subject)}</strong>
              {list(doc.sources).map((s, i) => (
                <blockquote className="border-s-2 ps-2" key={i}>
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
                    {t(e.side === "for" ? "desk.bull" : "desk.bear")} · {String(e.locator)}
                  </button>
                  　{String(e.quote)}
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
                {String(input.case_ref)}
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
              <Observed value={calibration} />
              <Raw title={t("casebook.forecast")} value={calibration} />
            </>
          )}
          {doc.result != null && <Summary value={obj(doc.result)} />}
          {current.comparison && <Summary value={current.comparison} />}
          <Raw title={t("projects.col_detail")} value={doc} />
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
      <dl className="divide-y">
        {Object.entries(value)
          .filter(
            ([k, v]) =>
              v != null &&
              !(k === "biased" && !v) &&
              !(value.added && ["added", "original", "delta", "calendar"].includes(k)),
          )
          .map(([k, v]) => (
            <div key={k} className="break-words py-1">
              {v && typeof v === "object" ? (
                <Raw title={t("casebook." + k, { defaultValue: k })} value={v} />
              ) : (
                <>
                  <dt className="inline font-medium">{t("casebook." + k, { defaultValue: k })}　</dt>
                  <dd className="inline">
                    {typeof v === "boolean"
                      ? t(v ? "casebook.option_yes" : "casebook.option_no")
                      : k === "status"
                        ? t("casebook." + v, { defaultValue: String(v) })
                        : String(v ?? "—")}
                  </dd>
                </>
              )}
            </div>
          ))}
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
