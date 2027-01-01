import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { ArrowRight, ChevronDown, Loader2 } from "lucide-react";
import { paperApi, request, type ProjectIdea } from "@/lib/api";
import { list, obj, type DocumentRow } from "./researchInputs";

type Fill = { day: string; side: string; qty: number; price: number };
type Period = {
  benchmark: number | null;
  start: string;
  end: string;
  total_return: number;
  drawdown: number;
  fills: number;
  examples: Fill[];
  run: string;
  report: string;
  first_target: number;
};
type Account = {
  binding: string;
  paper_version: string;
  account: string;
  total_return: number | null;
  reason: string | null;
  end: string | null;
};
export type Trial = {
  revision: string;
  created_at: string;
  schema: string;
  input: Record<string, string | number>;
  result: {
    accounts?: Account[];
    flags?: string[];
    strategy: string;
    symbol: string;
    price: number;
    claim: string;
    risk: string;
    available: string;
    close: number;
    margin: number;
    weight: number;
    currency: string;
    provider: string;
    backtest: Period;
    replay: Period;
  };
  check?: { flags: string[]; accounts: Account[]; error?: string };
};
const control = "min-w-0 w-full rounded-md border bg-background px-2 py-2 text-sm tabular-nums";
const button = "rounded-md border bg-background px-3 py-2 font-medium hover:bg-muted disabled:opacity-50";
const primary =
  "inline-flex items-center justify-center gap-1.5 rounded-md bg-primary px-3 py-2 text-primary-foreground font-medium disabled:opacity-50";
const dateAgo = (days: number) => new Date(Date.now() - days * 86400000).toISOString().slice(0, 10);
const fmt = (x: number) => x.toLocaleString(undefined, { maximumFractionDigits: 2 });
const percent = (x: number) => fmt(x * 100) + "%";

export function ThesisStrategy({
  initial,
  idea,
  history,
  trials,
  refresh,
}: {
  initial: string;
  idea: ProjectIdea;
  history: DocumentRow[];
  trials: Trial[];
  refresh: () => void;
}) {
  const { t } = useTranslation();
  const tr = (key: string) => t(("thesisTrade." + key) as "thesisTrade.title");
  const tests = trials.filter((d) => d.schema === "thesis-strategy/v1");
  const top = useRef<HTMLElement>(null);
  const show = () => top.current?.scrollIntoView?.({ block: "start" });
  useEffect(() => {
    if (initial) show();
  }, [initial]);
  const [selected, select] = useState(() =>
    String(trials.find((v) => v.revision === initial)?.input.test ?? initial),
  );
  const trial = tests.find((d) => d.revision === selected || d.result.strategy === selected) ?? tests[0];
  const result = trial?.result;
  const feedback = trials.filter(
    (d) => d.input.test === trial?.revision && d.schema === "strategy-feedback/v1",
  );
  const prior = trials.find((row) => row.revision === trial?.input.prior_feedback);
  const earlier = tests.find((row) => row.revision === prior?.input.test);
  const comparable =
    earlier &&
    !earlier.check?.error &&
    earlier.result.replay.start === result.replay.start &&
    earlier.result.replay.end === result.replay.end &&
    earlier.input.cash === trial.input.cash;
  const choices = history.flatMap((d) => {
    const input = obj(d.document.input);
    const original = history.find((doc) => doc.revision === input.case_ref);
    const symbol = String(input.instrument ?? obj(original?.document.input).instrument ?? "");
    if (list(obj(d.document.valuation).gaps).length) return [];
    return list(obj(d.document.valuation).scenarios)
      .filter((s) => Number(s.per_share) > 0)
      .map((s) => ({
        ref: d.revision,
        id: String(s.id),
        value: Number(s.per_share),
        day: String(input.as_of ?? d.created_at).slice(0, 10),
        claim: String(obj(original?.document.input).claim ?? input.claim ?? ""),
        risk: String(obj(original?.document.input).alternative ?? input.alternative ?? ""),
        label: symbol || idea.title,
        symbol,
      }));
  });
  const [mode, setMode] = useState<"summary" | "edit" | "paper" | "review">("summary");
  const [busy, setBusy] = useState(false);
  const [error, fail] = useState("");
  const [pendingAccount, pending] = useState("");
  const [values, change] = useState<Record<string, string>>({});
  const [choice, setChoice] = useState("");
  const scenario = choices.find((x) => x.ref + ":" + x.id === choice);
  const [parent, lineage] = useState("");
  const [decision, decide] = useState("keep");
  const [judgment, judge] = useState("");
  const [reason, explain] = useState("");
  const [automatic, track] = useState(false);
  const start = (previous?: Trial) => {
    const last = previous?.input;
    const priceRef = last?.case_ref ? String(last.case_ref) + ":" + String(last.scenario) : "";
    setChoice(previous ? priceRef : choices.length ? choices[0].ref + ":" + choices[0].id : "");
    lineage(previous && feedback[0] ? feedback[0].revision : "");
    change({
      symbol: idea.instruments?.[0] ?? "",
      claim: idea.thesis || idea.title,
      risk: idea.invalidation_notes || "",
      source: "",
      available: "",
      start: dateAgo(90),
      end: dateAgo(1),
      cash: "10000",
      entry: "10",
      full: "25",
      cap: "25",
      review_loss: "10",
      ...Object.fromEntries(Object.entries(last ?? {}).map(([k, v]) => [k, String(v)])),
      ...(previous && feedback[0] ? { claim: String(feedback[0].input.updated_claim) } : {}),
    });
    setMode("edit");
    fail("");
    show();
  };
  const value = scenario?.value ?? Number(values.eps) * Number(values.multiple);
  const ticker = (scenario?.symbol ?? values.symbol ?? "").toUpperCase().trim();
  const currency = ticker.endsWith(".HK")
    ? "HKD"
    : /\.(SH|SZ|SS)$/.test(ticker)
      ? "CNY"
      : ticker
        ? "USD"
        : "";
  const field = (key: string, type = "number", hint = "") => {
    const props = {
      value: values[key] ?? "",
      required: true,
      disabled: busy,
      placeholder: hint,
      className: control,
      onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
        change({ ...values, [key]: e.target.value }),
    };
    return (
      <label key={key} className="grid min-w-0 content-between gap-1">
        {tr(key)}
        {key === "cash" && currency ? " · " + currency : ""}
        {type === "textarea" ? (
          <textarea {...props} rows={2} />
        ) : (
          <input
            {...props}
            type={type}
            {...(type === "number"
              ? {
                  min: key === "entry" ? 0 : ["lot_size", "cash"].includes(key) ? 1 : 0.000001,
                  step: ["lot_size", "cash"].includes(key) ? 1 : "any",
                  max: ["entry", "full", "cap", "review_loss"].includes(key) ? 100 : undefined,
                }
              : {})}
          />
        )}
      </label>
    );
  };
  const run = async (task: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    fail("");
    try {
      await task();
      setMode("summary");
      refresh();
      show();
    } catch (e) {
      const detail = e instanceof Error ? e.message : "";
      const key = [
        "missing_valuation",
        "check_test_dates",
        "short_history",
        "check_instrument_currency",
        "incomplete_session",
        "missing_raw_bars",
        "invalid_evidence",
        "missing_lot_size",
        "check_thresholds",
      ].find((s) => detail.includes(s));
      fail(tr(key ?? (mode === "paper" ? "paperError" : "tryAgain")));
    } finally {
      setBusy(false);
    }
  };
  const save = async (schema: string, input: object) => {
    const r = await request<{ revision: string }>("/api/projects/ideas/" + idea.idea_id + "/research", {
      method: "POST",
      body: JSON.stringify({ schema, input }),
    });
    if (schema === "thesis-strategy/v1") select(r.revision);
  };
  const submit = async () => {
    const core = {
      start: values.start,
      end: values.end,
      cash: Number(values.cash),
      entry: Number(values.entry),
      full: Number(values.full),
      cap: Number(values.cap),
      review_loss: Number(values.review_loss),
      ...(ticker.endsWith(".HK") && values.lot_size ? { lot_size: Number(values.lot_size) } : {}),
      ...(parent ? { prior_feedback: parent } : {}),
    };
    if (
      core.start <= (scenario?.day ?? values.available) ||
      core.start >= core.end ||
      core.end > dateAgo(0)
    ) {
      throw new Error("check_test_dates");
    }
    if (core.entry >= core.full || core.full >= 100) throw new Error("check_thresholds");
    if (choice && !scenario) throw new Error("missing_valuation");
    await save(
      "thesis-strategy/v1",
      scenario
        ? { ...core, case_ref: scenario.ref, scenario: scenario.id }
        : {
            ...core,
            symbol: values.symbol.trim().toUpperCase(),
            claim: values.claim,
            risk: values.risk,
            source: values.source,
            available: values.available,
            eps: Number(values.eps),
            multiple: Number(values.multiple),
          },
    );
  };
  const openPaper = async () => {
    const preview = await paperApi.preview(result.replay.run, result.replay.report);
    const account = await paperApi.write({
      action: "create",
      request_id: "thesis-" + trial.revision,
      label:
        result.symbol +
        " · " +
        result.price.toFixed(2) +
        " " +
        result.currency +
        " · " +
        trial.input.entry +
        "% → " +
        trial.input.full +
        "%",
      strategy_ref: result.replay.run,
      report_sha256: result.replay.report,
      base_currency: result.currency,
      cash: trial.input.cash,
      automatic,
    });
    if (
      !account.id ||
      !account.binding_id ||
      account.versions?.find((v) => v.binding_id === account.binding_id)?.sha256 !== preview.version
    )
      throw new Error();
    pending(account.id);
    await request("/api/projects/links", {
      method: "POST",
      body: JSON.stringify({
        id: result.strategy,
        runs: [{ paper_account_id: account.id, binding_id: account.binding_id, version: preview.version }],
      }),
    });
    pending("");
  };
  const close = () => {
    fail("");
    setMode("summary");
  };
  const cancel = (
    <button type="button" disabled={busy} className={button} onClick={close}>
      {tr("cancel")}
    </button>
  );
  const money = (x: number) => fmt(x) + " " + result.currency;
  const accounts = trial?.check?.accounts ?? [];
  return (
    <section
      ref={top}
      className="scroll-mt-8 min-w-0 space-y-3 border-b border-current/15 pb-4 text-[13px] leading-relaxed"
      aria-label={tr("title")}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-base">{tr("title")}</h3>
        {mode === "summary" && (
          <button type="button" className={primary} onClick={() => start(trial)}>
            {tr(trial ? "again" : "startTest")}
            <ArrowRight className="size-4" />
          </button>
        )}
      </div>
      {mode === "summary" && !trial && <p className="text-muted-foreground">{tr("intro")}</p>}
      {mode === "edit" && (
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            void run(submit);
          }}
        >
          {choices.length > 0 && (
            <label className="grid gap-1">
              {tr("method")}
              <select
                disabled={busy}
                className={control}
                value={choice}
                onChange={(e) => setChoice(e.target.value)}
              >
                {choices.map((x, i) => (
                  <option key={i} value={x.ref + ":" + x.id}>
                    {x.label} · {x.day} · {x.id} · {fmt(x.value)}
                  </option>
                ))}
                <option value="">{tr("manual")}</option>
              </select>
            </label>
          )}
          {!scenario && (
            <>
              {field("symbol", "text", "AAPL.US")}
              {field("claim", "textarea")}
              {field("risk", "textarea")}
              {field("source", "text")}
              <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,134px),1fr))] gap-2">
                {field("available", "date")}
                {field("eps")}
                {field("multiple")}
              </div>
            </>
          )}
          {scenario && (
            <div className="border-s-2 border-primary ps-3">
              <p>{parent ? values.claim : scenario.claim}</p>
              <p className="text-muted-foreground">
                {tr("risk")} {scenario.risk}
              </p>
            </div>
          )}
          {ticker.endsWith(".HK") && field("lot_size")}
          <p className="text-muted-foreground">{tr("assumption")}</p>
          {value > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2 border-y py-3 tabular-nums">
              <span>
                {tr("fair")}{" "}
                <b>
                  {fmt(value)} {currency}
                </b>
              </span>
              <span>
                {tr("below")} <b>{fmt(value * (1 - Number(values.entry) / 100))}</b>
              </span>
              <span>
                {tr("maxAt")} <b>{fmt(value * (1 - Number(values.full) / 100))}</b>
              </span>
            </div>
          )}
          <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,125px),1fr))] gap-2">
            {field("entry")}
            {field("full")}
            {field("cap")}
            {field("review_loss")}
          </div>
          <p className="text-muted-foreground">{tr("rule")}</p>
          <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,136px),1fr))] gap-2">
            {field("start", "date")}
            {field("end", "date")}
            {field("cash")}
          </div>
          <p className="text-muted-foreground">{tr("split")}</p>
          <div className="flex flex-wrap gap-2">
            {cancel}
            <button className={primary} disabled={busy}>
              {busy && <Loader2 className="size-4 animate-spin" />}
              {tr(busy ? "running" : "run")}
            </button>
          </div>
        </form>
      )}
      {trial && mode !== "edit" && (
        <>
          {tests.length > 1 && (
            <select
              className={control}
              value={trial.revision}
              disabled={mode !== "summary"}
              aria-label={tr("history")}
              onChange={(e) => {
                select(e.target.value);
                fail("");
                pending("");
              }}
            >
              {tests.map((v, i) => (
                <option value={v.revision} key={v.revision}>
                  #{tests.length - i} · {v.result.symbol} · {fmt(v.result.price)} {v.result.currency} · {v.created_at.slice(0, 10)}
                </option>
              ))}
            </select>
          )}
          <p className="font-medium">
            {result.symbol} · {result.claim}
          </p>
          <p className="text-muted-foreground">
            {tr("risk")} {result.risk}
          </p>
          <div className="border-s-2 border-primary ps-3 space-y-1">
            <p>
              {tr("fair")} <b>{money(result.price)}</b> · {tr("close")} {money(result.close)}
            </p>
            <p>
              {tr("discount")} <b>{fmt(result.margin)}%</b> · {tr("target")} <b>{fmt(result.weight)}%</b>
            </p>
            <p className="text-xs text-muted-foreground">
              {result.replay.end} · {result.provider === "sina" ? "Sina" : result.provider} · {tr("raw")}
            </p>
          </div>
          <details>
            <summary className="cursor-pointer">{tr("basis")}</summary>
            <p className="mt-1">
              {result.available} · {trial.input.source ?? trial.input.scenario}{" "}
              {trial.input.eps && " · " + trial.input.eps + " × " + trial.input.multiple}
            </p>
            <p>
              {tr("entry")} {trial.input.entry} · {tr("full")} {trial.input.full} · {tr("cap")}{" "}
              {trial.input.cap} · {tr("review_loss")} {trial.input.review_loss}
            </p>
            <p>
              {tr("rule")} {tr("split")}
            </p>
          </details>
          <div className="divide-y border-y">
            {(["backtest", "replay"] as const).map((k) => {
              const r = result[k];
              return (
                <details key={k} className="py-2">
                  <summary className="cursor-pointer list-none">
                    <div className="flex items-center gap-1">
                      <span className="flex-1 font-medium">{tr(k)}</span>
                      <b className="tabular-nums">{percent(r.total_return)}</b>
                      <ChevronDown className="size-4" />
                    </div>
                    <span className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
                      <span>{r.start} – {r.end}</span>
                      <span>{tr("draw")} {percent(Math.abs(r.drawdown))}</span>
                      <span>{tr("fills")} {r.fills}</span>
                    </span>
                  </summary>
                  <p className="pt-2">
                    {tr("cash")} {money(Number(trial.input.cash))} · {tr("target")} {percent(r.first_target)}{" "}
                    ({r.start})
                  </p>
                  {r.examples.length > 0 && <p className="mt-2 text-muted-foreground">{tr("latest")}</p>}
                  {r.examples.map((f, i) => (
                    <div className="flex justify-between tabular-nums gap-2" key={i}>
                      <span>
                        {f.day} · {tr(f.side)}
                      </span>
                      <span>
                        {f.qty} × {money(f.price)}
                      </span>
                    </div>
                  ))}
                  {r.benchmark != null && (
                    <p>
                      {t("casebook.benchmark")} · {result.symbol} {percent(r.benchmark)}
                    </p>
                  )}
                  <Link className="underline" to={"/runs/" + r.run + "?report_sha256=" + r.report}>
                    {tr(k)} · {r.start} →
                  </Link>
                </details>
              );
            })}
          </div>
          {earlier && (
            <div className="space-y-1">
              {comparable && !trial.check?.error && (
                <p>
                  {tr("change")}{" "}
                  <b>{fmt((result.replay.total_return - earlier.result.replay.total_return) * 100)}</b>
                </p>
              )}
              <button
                className="underline"
                type="button"
                disabled={mode !== "summary"}
                onClick={() => {
                  select(earlier.revision);
                  show();
                }}
              >
                {tr("previous")}
              </button>
            </div>
          )}
          <Link className="block underline" to={"/portfolio?idea=" + encodeURIComponent(idea.idea_id) + "&trial=" + encodeURIComponent(trial.revision) + "#review"}>{t("portfolioReview.title")}</Link>
          <Link className="block underline" to={"/projects/" + idea.project_id + "?idea=" + result.strategy}>
            {tr("stages")}
          </Link>
          {trial.check?.error ? (
            <p role="alert">{tr("invalid_evidence")}</p>
          ) : (
            <>
              {accounts.map((a) => (
                <Link
                  key={a.account}
                  className="block underline"
                  to={
                    "/paper-trading?" +
                    new URLSearchParams({
                      account: a.account,
                      binding: a.binding,
                      version: a.paper_version,
                      project: idea.project_id,
                      thesis: idea.idea_id,
                      trial: trial.revision,
                    })
                  }
                >
                  {tr("account")} ·{" "}
                  {a.reason
                    ? tr(a.reason === "missing_closes" ? "waiting" : "excluded")
                    : a.end + " · " + percent(a.total_return!)}
                </Link>
              ))}
              <div className="space-y-1">
                {trial.check?.flags.map((f) => (
                  <p className="font-medium text-amber-800 dark:text-amber-300" key={f}>
                    {tr(f)}
                  </p>
                ))}
              </div>
              {feedback.map((f, i) => (
                <details
                  open={!i || f.revision === initial}
                  className="border-s-2 border-primary/50 ps-3"
                  key={f.revision}
                >
                  <summary className="cursor-pointer font-medium">
                    {f.created_at.slice(0, 10)} · {tr(String(f.input.decision))}
                  </summary>
                  <p>{f.input.updated_claim}</p>
                  <p className="text-muted-foreground">{f.input.reason}</p>
                  <p className="text-muted-foreground text-xs">
                    {tr("atReview")} · {tr("backtest")} {percent(result.backtest.total_return)} ·{" "}
                    {tr("replay")} {percent(result.replay.total_return)}
                  </p>
                  {f.result.accounts?.map((a) => (
                    <p className="text-xs" key={a.account}>
                      {a.reason
                        ? tr(a.reason === "missing_closes" ? "waiting" : "excluded")
                        : a.end + " · " + percent(a.total_return!)}
                    </p>
                  ))}
                </details>
              ))}
              {mode === "summary" && (
                <div className="flex gap-2 flex-wrap">
                  {!accounts.length && (
                    <button
                      type="button"
                      className={button}
                      onClick={() => {
                        setMode("paper");
                        if (!pendingAccount) track(false);
                      }}
                    >
                      {tr("paper")}
                    </button>
                  )}
                  <button
                    type="button"
                    className={primary}
                    onClick={() => {
                      setMode("review");
                      decide("keep");
                      judge(String(feedback[0]?.input.updated_claim ?? result.claim));
                      explain("");
                    }}
                  >
                    {tr("review")}
                  </button>
                </div>
              )}
              {mode === "paper" && (
                <div className="space-y-2">
                  <p>
                    {result.symbol} · {money(Number(trial.input.cash))} · {tr("cap")} {trial.input.cap}
                  </p>
                  <p>{tr("paperHint")}</p>
                  <p>
                    {tr("fair")} {money(result.price)} · {result.available} · {tr("assumption")}
                  </p>
                  <label className="flex gap-2">
                    <input
                      type="checkbox"
                      checked={automatic}
                      disabled={busy || !!pendingAccount}
                      onChange={(e) => track(e.target.checked)}
                    />
                    {tr("tracking")}
                  </label>
                  <div className="flex gap-2">
                    {cancel}
                    <button
                      type="button"
                      className={primary}
                      disabled={busy}
                      onClick={() => void run(openPaper)}
                    >
                      {tr(busy ? "running" : "confirm")}
                    </button>
                  </div>
                </div>
              )}
              {mode === "review" && (
                <form
                  className="space-y-2"
                  onSubmit={(e) => {
                    e.preventDefault();
                    void run(() =>
                      save("strategy-feedback/v1", {
                        test: trial.revision,
                        decision,
                        reason,
                        updated_claim: judgment,
                      }),
                    );
                  }}
                >
                  <p>{tr("reviewHint")}</p>
                  <select
                    className={control}
                    aria-label={tr("review")}
                    value={decision}
                    onChange={(e) => decide(e.target.value)}
                  >
                    {["keep", "revise", "pause"].map((x) => (
                      <option key={x} value={x}>
                        {tr(x)}
                      </option>
                    ))}
                  </select>
                  <label className="block">
                    {tr("updated")}
                    <textarea
                      className={control}
                      required
                      value={judgment}
                      onChange={(e) => judge(e.target.value)}
                    />
                  </label>
                  <label className="block">
                    {tr("reason")}
                    <textarea
                      className={control}
                      required
                      value={reason}
                      onChange={(e) => explain(e.target.value)}
                    />
                  </label>
                  <div className="flex gap-2">
                    {cancel}
                    <button type="submit" className={primary} disabled={busy}>
                      {tr("save")}
                    </button>
                  </div>
                </form>
              )}
            </>
          )}
        </>
      )}
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {pendingAccount && (
        <Link className="underline" to={"/paper-trading?account=" + pendingAccount}>
          {tr("account")}
        </Link>
      )}
    </section>
  );
}
