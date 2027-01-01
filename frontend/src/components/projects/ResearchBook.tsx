import { withoutPaper } from "../portfolio/PaperPicker";
import { REPLAY_TIMEOUT_MS } from "@/lib/apiTransport";
import { InquiryEditor, InquiryResult } from "./Inquiry";
import { ExtensionEditor, ExtensionResult } from "./ResearchExtensions";
import { PanelEditor, PanelResult, DriverEditor } from "./PanelTools";
import { WorkflowEditor, WorkflowResult } from "./Workflow";
import { downloadBlob } from "@/lib/download";
import { Ledger, useLabels } from "../portfolio/ReviewLedger";
import { Inputs } from "../portfolio/Inputs";
import { Experiment, experimentModes } from "./Experiment";
import { ThesisStrategy, type Trial } from "./ThesisStrategy";
import { RotateCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router";
import { useTranslation } from "react-i18next";
import { ApiError, request, api, type ProjectIdea, type ProjectIdeaSummary, type ProjectSummary } from "@/lib/api";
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
  type Field,
  type Data,
} from "./researchInputs";
import { AccountChoices } from "./ResearchChoices";
import {
  FactValue,
  useResearchLabel,
  Raw,
  ReviewResults,
  Stages,
  Valuation,
  Observed,
} from "./ResearchResults";
import Editor from "./ResearchEditor";

const control =
  "min-w-0 max-w-full rounded-md border bg-background px-2 py-1.5 text-xs hover:bg-muted disabled:opacity-50";
const primary = "rounded-md bg-primary px-3 py-2 text-primary-foreground disabled:opacity-50";
const endpoint = (idea: string) => "/api/projects/ideas/" + encodeURIComponent(idea) + "/research";
function SheetReview({result}: {result: Data}) {
  const { t } = useTranslation();
  const rows = list(result.rows);
  const first = rows[0];
  const impact = obj(first?.valuation);
  return <>
    <Ledger scope="sheetImport" rows={rows}
      columns="locator cell metric period_end status scope actual_scope value unit currency prior delta surprise reason" />
    {Boolean(result.xbrl) && <Ledger rows={[obj(result.xbrl)]} columns="accession locator value unit" />}
    {Boolean(result.source) && <p className="break-all text-xs">{String(result.source)}</p>}
    {!!first?.valuation && <div className="space-y-1">
      <p className="text-sm">{t("casebook.sheetSensitivity")}</p>
      <Ledger scope="sheetImport" rows={[{...first, ...impact}]}
        columns="valuation_date annual_revenue unit currency baseline_per_share scenario_per_share delta explicit terminal equity" />
      {Array.isArray(first.valuation) && <p>{first.valuation.join(" · ")}</p>}
    </div>}
  </>;
}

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
  const recoveryLabel = useLabels("recoverTrial");
  const label = useResearchLabel();
  const [data, setData] = useState<Data>();
  const [mode, setMode] = useState<Mode>(idea.kind === "hypothesis" ? "facts" : "factors");
  const [editing, edit] = useState(false);
  const editor = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (editing) editor.current?.scrollIntoView?.({ block: "start" });
  }, [editing, mode]);
  const [text, setText] = useState("");
  const [importVersion, importedFile] = useState(0);
  const [asOf, setAsOf] = useState("");
  const [preview, setPreview] = useState<Data>();
  const [sheets, setSheets] = useState<string[]>([]);
  const change = (v: unknown) => {
    setPreview(undefined);
    setText(JSON.stringify(v, null, 2));
  };
  const [raw, setRaw] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, fail] = useState("");
  const [notice, setNotice] = useState("");
  const [previous, setPrevious] = useState("");
  const [watch, setWatch] = useState<Data>();
  const [version, refresh] = useState(0);
  const [query] = useSearchParams();
  const [selected, select] = useState(() => query.get("revision") ?? "");
  const linkedRevision = query.get("revision");
  useEffect(() => {
    if (linkedRevision) select(linkedRevision);
  }, [linkedRevision, query]);
  const path = endpoint(idea.idea_id);
  const history = (data?.documents ?? []) as unknown as DocumentRow[];
  const own = history.filter((r) => !r.idea_id || r.idea_id === idea.idea_id);
  const top = useRef<HTMLElement>(null);
  const reveal = () => top.current?.scrollIntoView?.({ block: "start" });
  const [posted, post] = useState(false);
  useEffect(() => {
    if (posted && !editing) {
      reveal();
      post(false);
    }
  }, [posted, editing]);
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
    setPreview(undefined);
    setSheets([]);
    setAsOf(key === "facts" ? new Date().toISOString() : "");
    setPrevious(prior);
    const values =
      initial?.theme && key === "factorSearch"
        ? { ...draft(key, idea, history, entries), ...initial }
        : (initial ?? draft(key, idea, history, entries));
    if (!initial && key === "factors" && factors && factors.length >= 2) {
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
  const location = useLocation();
  const opened = useRef("");
  useEffect(() => {
    if (!data || opened.current === location.key || idea.kind !== "strategy") return;
    const state = location.state;
    const panel = query.get("panel");
    const trial = query.get("annotate"),
      start = query.get("start"),
      end = query.get("end");
    if (
      trial &&
      start &&
      end &&
      history.some(
        (d) =>
          d.revision === trial &&
          is("panelTrial")(d) &&
          obj(d.document.result).report === query.get("report_sha256"),
      )
    ) {
      opened.current = location.key;
      begin("annotation", { ...draft("annotation", idea, history), trial, start, end, day: end });
      reveal();
    } else if (panel && history.some((d) => d.revision === panel && is("panel")(d))) {
      opened.current = location.key;
      begin("rulebook", { ...draft("rulebook", idea, history), panel });
      reveal();
    } else if (state?.idea === idea.idea_id && state.simulation) {
      opened.current = location.key;
      begin("pause", { losses: 2, drawdown: 0.05, cooldown: 2, decay: false, simulation: state.simulation });
    }
  }, [location.key, data, idea.idea_id]);
  const modes: Mode[] =
    idea.kind === "hypothesis"
      ? [
          "inquiry",
          "quarter",
          "stream",
          "grid",
          "panel",
          "feed",
          "workflow",
          "reaction",
          "relations",
          "sequence",
          "facts",
          "filing",
          "compare",
          "guidance",
          "news",
          "ownership",
          "sheetImport",
          "theme",
          "impact",
          "recall",
          "recommend",
          "consensus",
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
          "factorSearch",
          "panel",
          "theme",
          "borrow",
          "impact",
          ...(idea.kind === "strategy"
            ? ([
                "feed",
                "basket",
                "annotation",
                "attributionReview",
                "recoverTrial",
                "rulebook",
                "panelTrial",
                "panelPaper",
                "batch",
                "trainedModel",
                "modelPair",
                "explain",
                "divergence",
                "rolling",
                "pair",
                "pause",
                "recommend",
              ] as Mode[])
            : []),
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
      if (mode === "feed" && input.rule?.sources)
        input.rule.sources = Object.fromEntries(
          Object.entries(input.rule.sources).filter(([, v]) => v !== ""),
        );
      if (mode === "basket" && input.flows)
        for (const f of input.flows) if (!f.actual_day) delete f.actual_day;
      if (mode === "recoverTrial" && input.action === "rerun" && !window.confirm(label("rerun"))) return;
      if (
        ["rolling", "sequence", "workflow", "feed"].includes(mode) &&
        ["enable", "pause"].includes(input.action) &&
        !window.confirm((input.action === "pause" ? t("automation.pause") : label(input.action)) + " · " + input.previous)
      )
        return;
      const requireFields = (row: Data, keys: string[]) => {
        const missing = keys.filter(
          (k) => row[k] == null || row[k] === "" || (Array.isArray(row[k]) && !(row[k] as unknown[]).length),
        );
        if (missing.length)
          throw new Error(t("casebook.checkFields") + " · " + missing.map(label).join(" / "));
      };
      if (!raw) {
        const fields: Partial<Record<Mode, string[]>> = {
          forecast: ["event", "probability", "closes", "rule", "source", "locator"],
          settle: ["forecast", "published", "source", "locator"],
          coverage: ["symbol", "source", "start", "end"],
          watch: ["rule"],
          pair: ["original", "replacement", "start", "end", "min_sessions", "margin"],
          macro: ["series", "source", "license", "definition", "unit", "zone", "rows"],
          facts: "sec_accession" in input ? ["subject", "sec_accession"] : ["subject", "sources", "facts"],
          filing: "sec_accession" in input ? ["subject", "sec_accession", "item"] : ["subject", "url", "available_at", "method", "section", "excerpt"],
          compare: ["revisions"],
          review: ["case_ref"],
          thesis: ["instrument", "currency", "claim", "alternative", "valuation_date"],
          factors: ["candidate", "locked_through", "test_start", "cost_bps"],
        };
        requireFields(input, fields[mode] ?? []);
        if (mode === "facts") {
          for (const r of list(input.sources))
            requireFields(r, ["url", "available_at", "retrieved_at", "method", "excerpt"]);
          for (const f of list(input.facts))
            requireFields(f, [
              "metric",
              "definition",
              ...(f.period_kind === "instant" ? ["as_of_date"] : ["period_start", "period_end"]),
              ...(f.verification_status === "verified" ? ["value", "source_section"] : []),
            ]);
        }
        if (mode === "verify" && !input.sha256) throw new Error(t("casebook.chooseReport"));
        if (
          mode === "forecast" &&
          (input.probability < 0 || input.probability > 1 || input.market < 0 || input.market > 1)
        )
          throw new Error(t("casebook.probability") + " · 0 – 100%");
        if (
          mode === "pair" &&
          !(
            input.start > new Date().toISOString().slice(0, 10) &&
            input.end > input.start &&
            input.min_sessions >= 2 &&
            input.margin >= 0
          )
        )
          throw new Error(
            t("casebook.checkFields") +
              " · " +
              t("casebook.start") +
              " > " +
              new Date().toISOString().slice(0, 10) +
              " · " +
              t("casebook.min_sessions") +
              " ≥ 2",
          );
        if (mode === "macro")
          for (const r of list(input.rows))
            requireFields(
              r,
              ["period", "vintage"].map((k) => String(obj(input.fields)[k] ?? k)),
            );
        if (mode === "coverage") {
          input.observed = input.observed.filter(Boolean);
          if (input.start > input.end || input.observed.some((d: string) => !/^\d{4}-\d{2}-\d{2}$/.test(d)))
            throw new Error(t("casebook.checkFields") + " · " + t("casebook.observed") + " (2026-01-05)");
        }
      }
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
      if (mode === "relations")
        input.links = list(input.links).map((link) => ({
          ...link, start: link.start || null, end: link.end || null,
        }));
      if (mode === "forecast" && !input.market_at) input.market_at = null;
      const result = await request<Data>(path, {
        method: "POST",
        body: JSON.stringify({
          schema: schemas[mode],
          input,
          confirm: !!watch || !!preview,
          ...(preview ? { digest: preview.digest ?? preview.key } : {}),
          ...(previous ? { previous } : {}),
          ...(mode === "facts" ? { as_of: asOf || new Date().toISOString() } : {}),
        }),
      }, mode === "panelPaper" || mode === "basket" ? REPLAY_TIMEOUT_MS : undefined);
      if (mode === "recoverTrial") {
        if (result.manifest) {
          downloadBlob(
            new Blob([JSON.stringify(result)], { type: "application/json" }),
            "trial-manifest.json",
            1000,
          );
          setNotice(label("verifyTrial"));
        }
        setPreview(result.recovery ? obj(result.recovery) : result);
        return;
      }
      if (result.preview) {
        setPreview(obj(result.preview));
        return;
      }
      if (typeof result.copy === "string")
        downloadBlob(
          new Blob([Uint8Array.from(atob(result.copy), (c) => c.charCodeAt(0))]),
          "review.xlsx",
          1000,
        );
      if (mode === "watch" && !watch) {
        // A now-empty idea can still remove the last previously confirmed member.
        if (!input.account && !input.theme && !input.paper &&
            !(Array.isArray(result.members) && result.members.length) &&
            !(Array.isArray(result.removed) && result.removed.length))
          throw new Error(t("casebook.checkFields") + " · " + label("members"));
        setWatch(result);
        return;
      }
      setNotice(
        mode === "verify"
          ? t(result.scope === "linked_report" ? "casebook.linked_report" : "casebook.integrity")
          : t("casebook.saved"),
      );
      edit(false);
      post(true);
      setWatch(undefined);
      refresh((v) => v + 1);
      select(String(result.revision ?? ""));
      changed?.();
    } catch (e) {
      if ((mode === "facts" || mode === "filing") && form && "sec_accession" in form && e instanceof ApiError && e.status === 422) {
        fail(t("casebook.checkFiling"));
      } else {
        fail(e instanceof Error && e.constructor === Error ? e.message : errorText(e, t("casebook.inputGap")));
      }
    } finally {
      setBusy(false);
    }
  }
  const current = own.find((r) => r.revision === selected) ?? own[0];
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
    <section
      ref={top}
      className="scroll-mt-10 min-w-0 space-y-4 rounded-xl border border-stone-300/70 bg-[#fffcf5] p-3 text-xs leading-relaxed shadow-sm dark:border-border dark:bg-card [overflow-wrap:anywhere]"
    >
      {data && !editing && idea.kind === "hypothesis" && (
        <ThesisStrategy
          key={query.get("trial") ?? ""}
          initial={query.get("trial") ?? ""}
          idea={idea}
          history={own}
          trials={(data.trials ?? []) as unknown as Trial[]}
          refresh={() => {
            refresh((v) => v + 1);
            changed?.();
          }}
        />
      )}
      {idea.kind === "strategy" && idea.derived_from?.startsWith("idea_") && (
        <Link
          className="block text-sm underline"
          to={`/projects/${idea.project_id}?idea=${idea.derived_from}&trial=${idea.idea_id}`}
        >
          {t("thesisTrade.review")}
        </Link>
      )}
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
        {!editing && idea.kind === "hypothesis" && idea.instruments?.some((v) => v.endsWith(".US")) && (
          <><button type="button" className={control}
            onClick={() => begin("facts", { subject: idea.instruments?.find((v) => v.endsWith(".US")) || "", sec_accession: "" })}>
            + SEC 10-Q / 10-K
          </button>
          <button type="button" className={control}
            onClick={() => begin("filing", { subject: idea.instruments?.find((v) => v.endsWith(".US")) || "", sec_accession: "", item: "" })}>
            + SEC · {label("filing")}
          </button></>
        )}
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
      {!editing && current && (
        <div className="flex flex-wrap gap-2">
          <select
            className={control + " flex-1"}
            aria-label={t("casebook.addData")}
            value=""
            onChange={(e) => begin(e.target.value as Mode)}
          >
            <option value="" disabled>
              {t("casebook.addData")}
            </option>
            {modes.map((m) => (
              <option key={m} value={m}>
                {label(m)}
              </option>
            ))}
          </select>
          {own.length > 1 && (
            <select
              className={control + " flex-1"}
              aria-label={t("casebook.history")}
              value={current.revision}
              onChange={(e) => {
                select(e.target.value);
                setNotice("");
              }}
            >
              {own.map((d, i) => (
                <option key={d.revision} value={d.revision}>
                  {[
                    label(modeFor(d.schema) ?? "watch"),
                    recordName(d),
                    displayDate(d.created_at),
                    "#" + (own.length - i),
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </option>
              ))}
            </select>
          )}
        </div>
      )}
      {notice && (
        <p
          role="status"
          className="rounded-md bg-emerald-500/10 p-2 text-sm text-emerald-800 dark:text-emerald-300"
        >
          ✓ {notice}
        </p>
      )}
      {data && idea.kind === "strategy" && !editing && (
        <Stages data={data} onVerify={(bundle) => begin("verify", bundle)} />
      )}
      {idea.kind === "strategy" && current && !editing && (
        <h4 className="border-t pt-3 text-sm font-semibold">{label(modeFor(current.schema) ?? "watch")}</h4>
      )}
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
          {!watch && (
            <details open={mode === "verify" || mode === "arms"}>
              <summary className="cursor-pointer text-muted-foreground">
                {t(
                  mode === "verify"
                    ? "casebook.chooseReport"
                    : mode === "arms"
                      ? "casebook.import"
                      : "casebook.advanced",
                )}
              </summary>
              <div className="mt-2 flex flex-wrap items-center gap-2">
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
                        if (
                          (imported && (!parsed.input || typeof parsed.input !== "object")) ||
                          !parsed ||
                          typeof parsed !== "object" ||
                          Array.isArray(parsed)
                        )
                          throw Error();
                        setPreview(undefined);
                        if (imported) setMode(imported);
                        importedFile((n) => n + 1);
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
            </details>
          )}

          {mode === "facts" && form && !("sec_accession" in form) && (
            <Editor history={history} name="as_of" value={asOf} change={(v) => setAsOf(String(v))} />
          )}
          {mode === "thesis" && <p>{t("casebook.modelHint")}</p>}
          {mode === "arms" && <p>{t("casebook.armHint")}</p>}
          {mode === "review" && <p>{t("casebook.reviewHint")}</p>}
          {mode === "watch" && <p>{t("casebook.watchHint")}</p>}
          {watch ? (
            <div className="space-y-2 text-sm">
              <strong>{String(watch.rule)}</strong>
              {!!watch.paper && (
                <p>
                  {String(watch.scope)} · {String(watch.through)}
                </p>
              )}
              {["members", "added", "removed"].map((k) => (
                <p key={k}>
                  {label(k)} · {Array.isArray(watch[k]) ? watch[k].join(", ") || "—" : "—"}
                </p>
              ))}
            </div>
          ) : !raw && (mode === "arms" || mode === "verify") ? (
            form && Object.keys(form).length > 0 ? (
              <p>
                ✓ {mode === "verify" ? t("reports.fullReport") : t("casebook.arms")} ·{" "}
                {mode === "verify"
                  ? String(
                      obj(obj(form.summary).metrics).total_return != null
                        ? t("projects.col_return") +
                            " " +
                            Number(obj(obj(form.summary).metrics).total_return).toLocaleString(undefined, {
                              style: "percent",
                              maximumFractionDigits: 2,
                            })
                        : t("casebook.backtest"),
                    )
                  : String(Object.keys(form).length)}
              </p>
            ) : null
          ) : raw || !form ? (
            <textarea
              dir="ltr"
              className="h-72 w-full rounded border bg-background p-2 font-mono"
              value={text}
              onChange={(e) => {
                setPreview(undefined);
                setText(e.target.value);
              }}
            />
          ) : !raw && form && mode === "inquiry" ? (
            <InquiryEditor {...{form, history, idea, change}} />
          ) : !raw && form && experimentModes.includes(mode) ? (
            <div className="space-y-3">
              <ExtensionEditor {...{ mode, form, history, idea, change, fail }} />
              <PanelEditor {...{ mode, form, history, idea, change, fail }} />
              <WorkflowEditor {...{ mode, form, history, idea, change, fail }} stages={list(data?.stages)} />
              {JSON.stringify(form).match(/Synthetic|synthetic/) && (
                <p className="text-warning">{t("portfolioReview.directionHint")}</p>
              )}
              {mode === "trainedModel" &&
                form.samples != null &&
                data &&
                list(data.stages)
                  .filter((s) => s.stage === "backtest" && !s.reason && s.run && s.report && s.version)
                  .map((s) => (
                    <button
                      key={String(s.run)}
                      type="button"
                      className="underline"
                      onClick={() =>
                        change({ ...form, lab: { run: s.run, report: s.report, version: s.version } })
                      }
                    >
                      {t("casebook.backtest")} · {String(s.run)}
                    </button>
                  ))}
              {mode === "pause" && (
                <button
                  type="button"
                  className="underline"
                  onClick={async () => {
                    try {
                      const example = obj((await api.reviewPortfolio({ example: true })).input);
                      change({
                        losses: form.losses,
                        drawdown: form.drawdown,
                        cooldown: form.cooldown,
                        decay: form.decay ?? false,
                        simulation: example.simulation,
                      });
                    } catch (err) {
                      fail(errorText(err, t("casebook.inputGap")));
                    }
                  }}
                >
                  {t("portfolioReview.simulation")} · {t("portfolioReview.sample")}
                </button>
              )}
              {["guidance", "consensus", "recommend", "impact", "recall"].includes(mode) &&
                own.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {(mode === "recommend"
                      ? ["revision"]
                      : mode === "impact"
                        ? ["revisions"]
                        : mode === "recall"
                          ? []
                          : ["facts", "review_ref", "forecast"]
                    ).map((k) => {
                      const filtered = own.filter((d) =>
                        k === "review_ref"
                          ? is("review")(d)
                          : k === "forecast"
                            ? is("forecast")(d)
                            : k === "facts"
                              ? is("facts")(d)
                              : d.revision,
                      );
                      if (!filtered.length) return null;
                      return (
                        <label className="min-w-0 text-sm" key={k}>
                          {t(
                            "casebook." +
                              (k === "review_ref" ? "review" : k === "revisions" ? "revision" : k),
                            { defaultValue: k },
                          )}
                          <select
                            className="block max-w-full rounded border p-2"
                            value=""
                            onChange={(e) => {
                              const ref = e.target.value,
                                next = { ...form };
                              if (!ref) delete next[k];
                              else if (k === "facts" || k === "revisions")
                                next[k] = [
                                  ...new Set([
                                    ...(Array.isArray(form[k]) ? form[k] : []).filter(Boolean),
                                    ref,
                                  ]),
                                ];
                              else next[k] = ref;
                              change(next);
                            }}
                          >
                            <option value="">—</option>
                            {filtered.map((d) => (
                              <option key={d.revision} value={d.revision}>
                                {d.schema} · {d.revision}
                              </option>
                            ))}
                          </select>
                        </label>
                      );
                    })}
                  </div>
                )}
              {mode === "impact" && (
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    className="underline"
                    onClick={async () => {
                      try {
                        const current = await api.getPortfolio();
                        if (!current.snapshot) throw Error(t("portfolio.page.emptyTitle"));
                        change({ ...withoutPaper(form), snapshot_id: current.snapshot.snapshot_id, disclosures: [] });
                      } catch (e) {
                        fail(String(e));
                      }
                    }}
                  >
                    {t("portfolioReview.book")} ↩
                  </button>
                  <button
                    type="button"
                    className="underline"
                    onClick={async () => {
                      try {
                        const d = obj((await api.reviewPortfolio({ example: true })).input);
                        change({ ...withoutPaper(form), snapshot_id: "sample", disclosures: d.disclosures });
                      } catch (e) {
                        fail(String(e));
                      }
                    }}
                  >
                    {t("portfolioReview.sample")}
                  </button>
                  {(form.snapshot_id != null || Boolean(form.paper_account)) && (
                    <button
                      type="button"
                      onClick={() =>
                        change({
                          ...form,
                          disclosures: [
                            ...list(form.disclosures),
                            {
                              fund: "",
                              kind: "equity_etf",
                              source: "",
                              available_at: "",
                              as_of: "",
                              holdings: [{ symbol: form.instrument, pct_of_net_assets: 0 }],
                            },
                          ],
                        })
                      }
                    >
                      + {t("portfolioReview.lookthrough")}
                    </button>
                  )}
                  {["snapshot_id", "ticket"].map((k) => (
                    <button
                      type="button"
                      key={k}
                      className="underline"
                      onClick={() => {
                        const next = { ...form };
                        if (k in next) delete next[k];
                        else next[k] = "";
                        change(next);
                      }}
                    >
                      {k in form ? "−" : "+"}{" "}
                      {k === "ticket" ? t("portfolioReview.received") : t("portfolioReview.book")} · {k}
                    </button>
                  ))}
                </div>
              )}
              {mode === "sheetImport" && (
                <>
                  <label className="block">
                    {t("casebook.sheetImport")}{" "}
                    <input
                      type="file"
                      accept=".xlsx"
                      onChange={async (e) => {
                        const file = e.target.files?.[0];
                        if (!file) return;
                        setBusy(true);
                        fail("");
                        try {
                          const reader = new FileReader();
                          const workbook = await new Promise<string>((resolve, reject) => {
                            reader.onload = () => resolve(String(reader.result).split(",")[1]);
                            reader.onerror = reject;
                            reader.readAsDataURL(file);
                          });
                          const res = await request<Data>(path, {
                            method: "POST",
                            body: JSON.stringify({ schema: schemas.sheetImport, input: { workbook } }),
                          });
                          const names = res.sheets as string[];
                          setSheets(names);
                          if (form.reopen && res.fingerprint !== obj(doc?.result).fingerprint) {
                            change({ ...form, workbook: "" });
                            fail(t("casebook.sameSheet"));
                            return;
                          }
                          change({ ...form, workbook, sheet: names.includes(String(form.sheet)) ? form.sheet : names[0] });
                        } catch (err) {
                          fail(errorText(err, t("casebook.inputGap")));
                        } finally {
                          setBusy(false);
                        }
                      }}
                    />
                  </label>
                  {!!sheets.length && (
                    <select
                      value={String(form.sheet)}
                      className="rounded border p-2"
                      onChange={(e) => change({ ...form, sheet: e.target.value })}
                    >
                      {sheets.map((s) => (
                        <option key={s}>{s}</option>
                      ))}
                    </select>
                  )}
                </>
              )}
              {mode === "modelPair" && (
                <button
                  type="button"
                  className="underline"
                  onClick={() =>
                    change(
                      form.candidate != null
                        ? draft(mode, idea, history)
                        : { ...draft("pair", idea, history), tools: [], budget: 50 },
                    )
                  }
                >
                  {t("casebook.pair")} / {t("casebook.modelPair")}
                </button>
              )}
              {mode === "modelPair" && form.candidate != null && data ? (
                <>
                  <AccountChoices pair idea={idea} form={form} data={data} change={change} />
                  <Inputs
                    name="budget"
                    value={form.budget ?? 50}
                    change={(budget) => change({ ...form, budget, tools: [] })}
                  />
                </>
              ) : mode === "trainedModel" && form.revision && Array.isArray(form.features) ? (
                <div className="space-y-2">
                  <p className="text-sm break-words">{String(form.revision)} · {form.features.join(" → ")}</p>
                  {list(form.predict).map((point, i) => {
                    const update = (changes: Data) => change({ ...form, predict: list(form.predict).map((p, j) =>
                      j === i ? { ...p, ...changes } : p) });
                    const values = Array.isArray(point.values) ? point.values : [];
                    return (
                      <fieldset className="space-y-2 rounded border p-2" key={i}>
                        <Inputs name="at" value={point.at} change={(at) => update({ at })} />
                        {values.map((value, col) => (
                          <Inputs key={col} name={String((form.features as Field[])[col])} value={value}
                            change={(v) => update({ values: values.map((x, k) => col === k ? v : x) })} />
                        ))}
                        {Boolean(point.consensus) && <p>{String(point.consensus)}</p>}
                      </fieldset>
                    );
                  })}
                </div>
              ) : mode === "grid" ? (
                <Inputs name="grid" value={Object.fromEntries(Object.entries(form).filter(([k]) => !["edits", "previous", "revisions"].includes(k)))}
                  change={v => change({ ...form, ...obj(v) })} />
              ) : ["rolling", "sequence", "workflow"].includes(mode) && ["pause", "enable"].includes(String(form.action)) ? (
                <p className="break-all text-sm">{form.action === "pause" ? t("automation.pause") : label("enable")} · {String(form.previous)}</p>
              ) : mode === "attributionReview" && form.basket ? null : mode === "pause" && form.basket ? (
                <Inputs name="pause" value={{ losses: form.losses, drawdown: form.drawdown, cooldown: form.cooldown, decay: form.decay }}
                  change={v => change({ ...form, ...obj(v) })} />
              ) : (
                <div className="max-h-[32rem] overflow-auto p-1">
                  <Inputs key={mode + importVersion} name={mode} value={form} change={change} />
                </div>
              )}
              {preview && (
                <div className="rounded border p-2">
                  <strong>
                    {mode === "recoverTrial" ? recoveryLabel(String(preview.status || "export")) :
                      [t("casebook.preview"), preview.status === "formula_unverified"
                        ? t("casebook.formula_unverified") : preview.status].filter(Boolean).join(" · ")}
                  </strong>
                  {mode === "sheetImport" ? <SheetReview result={preview} /> : <Ledger
                    rows={list(preview.rows)}
                    columns="locator revision metric cell period_end value unit currency prior delta surprise valuation quote source reason field matched expected actual"
                  />}
                  {!!preview.run && (
                    <Link to={"/runs/" + preview.run + "?report_sha256=" + preview.report}>
                      {String(preview.run)} ↗
                    </Link>
                  )}
                  <p className="break-all">
                    {String(preview.gaps || preview.checksum || preview.quote || "")}
                  </p>
                  {mode === "recoverTrial" && preview.status === "ready" && (
                    <button
                      type="button"
                      className={control}
                      onClick={() => change({ ...form, action: "rerun" })}
                    >
                      {label("rerun")}
                    </button>
                  )}
                  <Ledger rows={list(preview.checks)} columns="metric op value actual matched" />
                  <Ledger rows={list(preview.affected)} columns="idea revision claim features" />
                </div>
              )}
            </div>
          ) : mode === "watch" && (form?.theme || form?.paper) ? (
            <Inputs name="watch" value={form} change={change} />
          ) : mode === "pair" || mode === "watch" ? (
            <AccountChoices
              key={mode}
              pair={mode === "pair"}
              form={form}
              data={data ?? {}}
              idea={idea}
              change={change}
            />
          ) : (
            <>
              {mode === "thesis" && form && <DriverEditor form={form} change={change} />}
              <Editor key={mode + importVersion} name="" value={form} history={history} change={change} />
              {mode === "factors" && (
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={!!form.paper}
                    onChange={(e) => {
                      const next = { ...form };
                      if (e.target.checked)
                        next.paper = {
                          page: 1,
                          formula: "",
                          pages: { "1": "" },
                          universe: form.universe,
                          published: "",
                          holding: "",
                          cost_bps: form.cost_bps,
                          missing: "",
                          benchmark: "",
                          claimed_return: null,
                          start: form.test_start,
                          end: form.test_end,
                          rule: "",
                          citations: Object.fromEntries(
                            "universe published holding cost_bps missing benchmark claimed_return start end rule"
                              .split(" ")
                              .map((k) => [k, 1]),
                          ),
                        };
                      else delete next.paper;
                      change(next);
                    }}
                  />
                  {t("casebook.paper")}
                </label>
              )}
            </>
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
                {t("projects.edit")}
              </button>
            )}
            {error && (
              <p role="alert" className="w-full text-destructive">
                {error}
              </p>
            )}
            <button
              type="button"
              className={primary}
              disabled={busy || (mode === "verify" && !form?.sha256)}
              onClick={() => void submit()}
            >
              {t(
                busy && (mode === "panelPaper" || mode === "basket") ? "thesisTrade.running" :
                (mode === "watch" && !watch) || (["sheetImport", "impact"].includes(mode) && !preview)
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
      {error && !editing && (
        <p role="alert" className="break-words text-destructive">
          {error}
        </p>
      )}
      {!editing && current && doc && (
        <>
          {!["thesis", "facts", "filing", "forecast", "settle", "watch", "pair"].some(
            (m) => modeFor(current.schema) === m,
          ) &&
            recordName(current) && <p className="text-sm text-muted-foreground">{recordName(current)}</p>}
          {is("sheetImport")(current) && (
            <section className="min-w-0 space-y-2">
              <h4>{String(input.instrument)} · {String(input.sheet)} · {t(obj(doc.result).confirmed
                ? "casebook.sheetCopyReady" : "casebook.preview")}</h4>
              <SheetReview result={obj(doc.result)} />
              {typeof obj(input.roll).valuation === "string" && !!obj(input.roll).valuation &&
                <button type="button" className={control} onClick={() => select(String(obj(input.roll).valuation))}>
                  {label("thesis")} ↗
                </button>}
              <p className="text-sm">{t("casebook.sameSheet")} {t("casebook.formula_unverified")}</p>
              <button type="button" className={control}
                onClick={() => begin("sheetImport", { ...input, reopen: current.revision, workbook: "" })}>
                {t("casebook.sheetImport")} · {t("casebook.preview")}
              </button>
              {typeof obj(input.roll).facts === "string" &&
                <button type="button" className={control} onClick={() => select(String(obj(input.roll).facts))}>
                  {label("facts")} ↗
                </button>}
            </section>
          )}
          <InquiryResult {...{ current, idea, begin, select, history }} />
          <ExtensionResult {...{ current, idea, begin, select, history }} />
          <PanelResult {...{ current, idea, begin, select, history }} />
          <WorkflowResult {...{ current, idea, begin, select, history }} />
          <Experiment current={current} project={idea.project_id} idea={idea.idea_id} begin={begin} select={select} />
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
              {list(doc.facts).map((f, i) => (
                <p key={i}>
                  {label(f.metric)} · {String(f.period_end ?? f.as_of_date)} ·{" "}
                  <FactValue
                    fact={{ ...f, source: list(doc.sources).find((s) => s.id === f.source_id) ?? null }}
                  />
                </p>
              ))}
              {list(doc.sources).map((s, i) => (
                <blockquote className="max-h-52 overflow-y-auto whitespace-pre-line border-s-2 ps-2" key={i}>
                  <a className="underline" href={String(s.url)} rel="noreferrer" target="_blank">
                    {t("casebook.source")} {i + 1} ↗
                  </a>{" "}
                  {s.method === "SEC Companyfacts XBRL" && (
                    <span className="block break-all">
                      {String(s.id)} · {String(s.method)} · {label("available_at")} {String(s.available_at)} ·{" "}
                      {label("retrieved_at")} {String(s.retrieved_at)}
                    </span>
                  )}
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
              {!!list(obj(doc.valuation).scenarios).length && !input.review_ref &&
                <button type="button" className={control} onClick={() => begin("thesis", {
                  ...input, reason: null, inverse: { price: null, low: 0, high: 1,
                    currency: input.currency, scale: input.scale, diluted_shares: obj(input.dcf).diluted_shares },
                })}>{t("casebook.inverse")}</button>}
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
              <ReviewResults
                value={doc}
                rule={obj(obj(history.find((d) => d.revision === input.case_ref)?.document.input).test)}
              />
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
          {current.schema === "watch-day/v1" && (
            <>
              <b>{String(doc.day ?? "")}</b>
              {["members", "added", "removed"].map((k) => (
                <p key={k}>
                  {label(k)} · {Array.isArray(doc[k]) ? doc[k].join(", ") || "—" : "—"}
                </p>
              ))}
            </>
          )}
          {is("watch")(current) && (
            <>
              <p>
                {String(doc.rule)} · {label("members")} · {String(doc.members) || "—"}
                {Array.isArray(doc.removed) && !!doc.removed.length && <> · {label("removed")} · {doc.removed.join(", ")}</>}
              </p>
              {doc.paper ? (
                <button onClick={() => select(String(doc.paper))}>
                  {String(doc.scope)} · {String(doc.through)}
                </button>
              ) : (
                <Link
                  className={control}
                  to={"/scheduled?project=" + idea.project_id + "&watch=" + current.revision}
                >
                  {t("projects.review")}
                </Link>
              )}
            </>
          )}
          {is("pair")(current) && (
            <p>
              {String(input.start)} – {String(input.end)} · {t("casebook.min_sessions")}{" "}
              {String(input.min_sessions)} · {t("casebook.margin")} {Number(input.margin) * 100}%
            </p>
          )}
          {(is("forecast")(current) || is("settle")(current)) &&
            (() => {
              const prediction = is("forecast")(current)
                ? current
                : own.find((r) => r.revision === input.forecast);
              const forecast = obj(prediction?.document.input);
              const outcome = obj(
                own.find((r) => is("settle")(r) && obj(r.document.input).forecast === prediction?.revision)
                  ?.document.input,
              );
              const pct = (v: unknown) =>
                typeof v === "number"
                  ? v.toLocaleString(undefined, { style: "percent", maximumFractionDigits: 2 })
                  : "—";
              const score = (v: unknown) => (typeof v === "number" ? v.toFixed(4) : "—");
              return (
                <>
                  <p className="font-medium text-sm">{String(forecast.event ?? "—")}</p>
                  <p>
                    {t("casebook.probability")} <b>{pct(forecast.probability)}</b> ·{" "}
                    {t("casebook.marketPrice")} {pct(forecast.market)}
                  </p>
                  <p>
                    {String(forecast.rule ?? "")} · {displayDate(String(forecast.closes ?? ""))}
                  </p>
                  {outcome.result ? (
                    <p>
                      {t("casebook.result")} · {label("option_" + outcome.result)} · {String(outcome.source)}
                    </p>
                  ) : Date.parse(String(forecast.closes)) <= Date.now() ? (
                    <button
                      type="button"
                      className={primary}
                      onClick={() =>
                        begin("settle", {
                          ...draft("settle", idea, own),
                          forecast: current.revision,
                          published: new Date().toISOString(),
                        })
                      }
                    >
                      {t("casebook.settle")}
                    </button>
                  ) : (
                    <p>{t("casebook.pending")}</p>
                  )}
                  <p className="border-t pt-2">
                    {t("casebook.pending")} {String(calibration.pending ?? 0)} · {t("casebook.resolved")}{" "}
                    {String(calibration.settled)} · {t("casebook.option_cancelled")}{" "}
                    {String(calibration.cancelled)}
                    {!!calibration.missing_market && (
                      <>
                        {" "}
                        · {t("casebook.marketPrice")} {t("casebook.missing")}{" "}
                        {String(calibration.missing_market)}
                      </>
                    )}
                  </p>
                  {!!calibration.settled && (
                    <>
                      <p>
                        {t("casebook.myScore")} · {score(calibration.brier)} (Brier)
                      </p>
                      <p>{t("casebook.scoreHelp")}</p>
                      {!!calibration.paired && (
                        <p>
                          {t("casebook.sampleCount")} {String(calibration.paired)} · {t("casebook.myScore")}{" "}
                          {score(calibration.paired_brier)} · {t("casebook.marketScore")}{" "}
                          {score(calibration.market_brier)}
                        </p>
                      )}
                      <Observed value={calibration} />
                    </>
                  )}
                </>
              );
            })()}
          {is("macro")(current) && (
            <p>
              {String(input.definition)} · {String(input.unit)} · {String(input.source)}
              <br />
              {t("casebook.as_of")} · {displayDate(String(input.as_of))}
            </p>
          )}
          {is("factors")(current) && (
            <p>
              {String(input.universe)} · {String(input.base)} + {String(input.candidate)} ·{" "}
              {String(input.cost_bps)} bp
              <br />
              {String(input.test_start)} –{" "}
              {String(input.test_end || list(obj(doc.result).coverage).slice(-1)[0]?.day || "—")}
            </p>
          )}
          {doc.result != null &&
            !is("pair")(current) &&
            !experimentModes.includes(modeFor(current.schema) ?? "") && <Summary value={obj(doc.result)} />}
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
                  {t(is("arms")(current) ? "casebook.importAnswers" : "casebook.retryDraft")}
                </button>
              )}
          </div>
          <Raw title={t("casebook.viewDetails")} value={{ revision: current.revision, ...doc }} />
        </>
      )}
      {Object.keys(obj(data?.prices)).length > 0 && <Raw title={t("casebook.price")} value={data?.prices} />}
    </section>
  );
  function fmtKind(k: string) {
    return t("casebook." + (k === "forecast" ? "option_forecast" : k), { defaultValue: k });
  }
}
function Summary({ value }: { value: Data }) {
  const { t } = useTranslation();
  const label = useResearchLabel();
  return (
    <>
      <Observed value={value} />
      {value.comparable != null && (
        <p>
          {t("casebook.source")} · {String(value.source)}{" "}
          {value.fallback ? " · " + t("casebook.fallback") + " · " + String(value.fallback) : ""}
          <br />
          {t("casebook.expectedSessions")} · {Array.isArray(value.expected) ? value.expected.length : "—"}
          {" · "}{t(value.comparable ? "casebook.windowReady" : "casebook.windowIncomplete")}
          <br />
          {t("casebook.closedDays")} · {Array.isArray(value.closed) ? value.closed.join(", ") || "—" : "—"}
        </p>
      )}
      {Array.isArray(value.coverage) && (
        <details open={value.status !== "measured"}>
          <summary className="cursor-pointer">
            {t("casebook.coverage")} · {value.coverage.length}
          </summary>
          <div className="max-h-56 overflow-y-auto">
            {list(value.coverage).map((r) => (
              <div key={String(r.day)} className="border-b py-1 tabular-nums">
                {String(r.day)} · {typeof r.coverage === "number" ? (r.coverage * 100).toFixed(1) + "%" : "—"}{" "}
                · {t("casebook.members")}{" "}
                {String(r.member_count ?? (Array.isArray(r.members) ? r.members.length : 0))}
                {Array.isArray(r.members) && r.members.length > 0 && (
                  <details>
                    <summary className="cursor-pointer text-primary">
                      {r.members.slice(0, 4).join(", ")}
                      {r.members.length > 4 ? " …" : ""}
                    </summary>
                    {r.members.join(", ")}
                  </details>
                )}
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
              </div>
            ))}
          </div>
        </details>
      )}
      {list(value.gaps).map((g, i) => (
        <p className="break-words [overflow-wrap:anywhere] text-amber-900 dark:text-amber-300" key={i}>
          {t("casebook.gap")} · {String(g.day ?? g.row)} ·{" "}
          {value.comparable != null && g.reason === "halt" ? t("casebook.sessionHalt") : label(g.reason)} ·{" "}
          {String(g.source ?? "—")}
        </p>
      ))}
      {value.comparable != null && (
        <p
          className={
            value.comparable ? "text-emerald-800 dark:text-emerald-300" : "text-amber-900 dark:text-amber-300"
          }
        >
          {t("casebook.latestPrice")} · {String(value.last ?? "—")} · {t("casebook.gap")}{" "}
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
            {value.status === "review"
              ? t("casebook.reviewStrategy")
              : value.status === "failed"
                ? [t("casebook.inputGap"), value.factor].filter(Boolean).join(" · ")
                : t("casebook." + value.status, { defaultValue: t("casebook.blocked") })}
          </p>
        )}
        {value.status === "insufficient" && <p>{t("casebook.blocked")}</p>}
        {Array.isArray(value.selected) && !value.selected.length && <p>{t("casebook.missing")}</p>}
        {Array.isArray(value.tasks) && (
          <details open>
            <summary>
              {t("casebook.arms")} · {value.tasks.length}
            </summary>
            <ol className="ms-5 list-decimal space-y-2">
              {list(value.tasks).map((item, i) => (
                <li key={i}>
                  {String(item.prompt ?? "").replace(
                    /^Use only this snapshot\. Return a JSON value in field answer or null to abstain\. (?:Classify as supported, unsupported, contradicted, wrong_issuer or insufficient\. )?/,
                    "",
                  )}
                </li>
              ))}
            </ol>
          </details>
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
