import { extensions, accountInputs, riskInputs } from "./accountTemplates";
import { markTemplate } from "./PaperPicker";
import { chainCsv } from "./chainCsv";
import { Link } from "react-router";
import tapeExample from "../projects/examples/tape.json";
import { Inputs } from "./Inputs";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  api,
  paperApi,
  type PaperSummary,
  request,
  type PortfolioSnapshot,
  type ProjectSummary,
  type ProjectIdeaSummary,
} from "@/lib/api";
import { list, obj, type Data, type Field } from "../projects/researchInputs";
import { Ledger, Results, useLabels } from "./ReviewLedger";

const field = "w-full min-w-0 rounded-md border bg-background px-2 py-1.5 text-sm";
const button = "rounded-md border px-3 py-2 text-sm hover:bg-muted disabled:opacity-50";
const tabs = [
  "book",
  "quotes",
  "funds",
  "plan",
  "options",
  "chain",
  ...extensions,
  "accounts",
  "execution",
  "imports",
  "simulation",
  "tape",
  "history",
  "journal",
  "relative",
  "research",
].filter(name => ["book","research","imports","execution","simulation","tape","history","journal","transfers"].includes(name));
export function SelectIdea({
  change,
  strategyOnly = false,
}: {
  change: (v: Data) => void;
  strategyOnly?: boolean;
}) {
  const { t } = useTranslation();
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [ideas, setIdeas] = useState<ProjectIdeaSummary[]>([]);
  const [project, setProject] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api
      .listProjects()
      .then((r) => {
        if (live) setProjects(r.projects);
      })
      .catch((e) => {
        if (live) setError(String(e));
      });
    return () => {
      live = false;
    };
  }, []);
  useEffect(() => {
    let live = true;
    if (project)
      api
        .getProject(project)
        .then((r) => {
          if (live) setIdeas(r.ideas);
        })
        .catch((e) => {
          if (live) setError(String(e));
        });
    return () => {
      live = false;
    };
  }, [project]);
  return (
    <div className="flex flex-wrap gap-2">
      {error && <p role="alert">{error}</p>}
      <select
        className={field}
        aria-label={t("projects.title")}
        value={project}
        onChange={(e) => {
          setIdeas([]);
          setProject(e.target.value);
          change({ idea: "" });
        }}
      >
        <option value="">{t("projects.title")}</option>
        {projects.map((p) => (
          <option key={p.project_id} value={p.project_id}>
            {p.name}
          </option>
        ))}
      </select>
      {project && (
        <select
          className={field}
          aria-label={t("projects.ideas")}
          defaultValue=""
          onChange={(e) => change({ idea: e.target.value, project })}
        >
          <option value="">{t("projects.ideas")}</option>
          {ideas
            .filter(
              (i) =>
                i.lifecycle !== "disabled" &&
                (strategyOnly
                  ? i.kind === "strategy"
                  : ["strategy", "hypothesis", "factor"].includes(i.kind)),
            )
            .map((i) => (
              <option key={i.idea_id} value={i.idea_id}>
                {i.title}
              </option>
            ))}
        </select>
      )}
    </div>
  );
}

function projectBasketOnly(input: Data) {
  return Object.keys(input).length > 0 && Object.keys(input).every(
    (k) => ["execution", "journal", "relative"].includes(k) && obj(input[k]).basket,
  );
}

export function PortfolioReview({
  snapshot,
  proposal,
}: {
  snapshot: PortfolioSnapshot | null;
  proposal?: Record<string, number>;
}) {
  const query = new URLSearchParams(window.location.search);
  const idea = query.get("idea"),
    revision = query.get("trial") ?? query.get("revision");
  const [decision, decide] = useState("");
  const [savedReview, reviewed] = useState("");
  const [verified, capture] = useState<Data>();
  const execution = tabs.includes("execution") && query.get("execution") === "basket" && idea && revision;
  const attribution = tabs.includes("relative") && query.get("relative") === "basket" && idea && revision;
  const initial = idea ? { idea, ...(revision ? { revision } : {}) } : undefined;
  const label = useLabels(),
    { t } = useTranslation();
  const [open, setOpen] = useState(!!idea || (tabs.includes("plan") && query.has("overlay")) || query.has("paper_account"));
  const [accounts, listAccounts] = useState<PaperSummary[]>([]);
  const [paperInput, selectPaper] = useState<Data>({});
  const picking = useRef(0);
  const [tab, setTab] = useState(execution ? "execution" : attribution ? "relative" : idea ? "research" : (tabs.includes("plan") && query.has("overlay")) ? "plan" : "book");
  const [input, setInput] = useState<Data>(execution ? { execution: {
    basket: { idea: idea!, revision: revision! },
    ...(query.get("reference") ? {reference: {idea: idea!, revision: query.get("reference")!}} : {}),
    ...(query.get("restart") ? {restart_from: {idea: idea!, revision: query.get("restart")!}} : {}),
  } } : attribution ? {relative: {
    basket: {idea: idea!, revision: revision!}, currency: "USD", source: revision!,
    benchmark: "", benchmark_source: "", benchmark_closes: [{day: "", close: null}],
  }} : initial ? { research: initial } : {});
  const [report, setReport] = useState<Data>({});
  const [edit, setEdit] = useState(!!idea);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [serial, setSerial] = useState(0);
  const [raw, setRaw] = useState<string | null>(null);
  const [origin, setOrigin] = useState<Data | null>(null);
  const [sleeves, setSleeves] = useState<Data[]>([]);
  const [destination, setDestination] = useState<Data>({});
  const section = useRef<HTMLElement>(null);
  useEffect(() => {
    if (tabs.includes("plan") && proposal) {
      setOpen(true);
      setInput({ plan: { ...fresh(), targets: proposal } });
      setTab("plan");
      setEdit(true);
      setReport({});
      setOrigin(null);
      setSerial((n) => n + 1);
    }
  }, [proposal]);
  const sample = input.snapshot_id === "sample";
  const paperId = String(input.paper_account || "");
  const sid = sample ? "sample" : paperId ? String(input.snapshot_id || "") : snapshot?.snapshot_id;
  const key = tab === "book" ? "disclosures" : tab === "quotes" && input.close_check ? "close_check" : tab;
  const traded = obj(obj(report.execution).basket_evidence).traded_symbols;
  const loaded = Boolean(report[tab === "plan" ? "allocation" : tab]);
  const fresh = (): Data => {
    if (paperId) {
      const book = obj(report.book),
        targets: Data = {},
        shocks: Data = {};
      if (report.snapshot_id !== input.snapshot_id || !book.nav_usd || !Array.isArray(book.rows)) return {};
      for (const r of list(book.rows)) {
        targets[String(r.id)] = Number(targets[String(r.id)] || 0) + Number(r.weight);
        shocks[String(r.id)] = null;
      }
      return {
        targets: { ...targets, CASH: book.cash_weight },
        shocks,
        turnover_limit: 0.1,
        fee_bps: 0,
        max_weight: 1,
        min_cash: 0,
        no_sell: false,
        band: null,
        new_cash: null,
      };
    }
    const nav = snapshot?.totals.usd;
    if (!nav || !snapshot?.combined_holdings) return {};
    const targets: Data = {},
      shocks: Data = {};
    for (const row of snapshot.combined_holdings)
      if (row.canonical_id) {
        targets[row.canonical_id] = row.market_value_usd / nav;
        shocks[row.canonical_id] = null;
      }
    targets.CASH = snapshot.valuation?.cash_usd == null ? null : snapshot.valuation.cash_usd / nav;
    return {
      targets,
      shocks,
      turnover_limit: 0.1,
      fee_bps: 0,
      min_cash: 0,
      max_weight: 1,
      no_sell: false,
      band: null,
      new_cash: null,
    };
  };
  const generation = useRef(0);
  const [past, setPast] = useState<Data>();
  const accountKey = paperId
    ? "paper:" + paperId
    : snapshot?.accounts.length && snapshot.accounts.every((a) => a.source_id && a.environment)
      ? JSON.stringify(snapshot.accounts.map((a) => [a.source_id, a.environment, a.profile_id, a.broker]))
      : "";
  const previousAccounts = useRef(accountKey);
  const previousSnapshot = useRef(snapshot?.snapshot_id);
  useEffect(() => {
    if (previousSnapshot.current === snapshot?.snapshot_id) return;
    previousSnapshot.current = snapshot?.snapshot_id;
    if (paperId || projectBasketOnly(input)) return;
    generation.current++;
    setBusy(false);
    if (!sample) {
      if (report.allocation)
        setPast({ ...report, accountKey: previousAccounts.current, choices: obj(verified?.plan) });
      previousAccounts.current = accountKey;
      setReport({});
      capture(undefined);
      setInput({});
      setSleeves([]);
      setRaw(null);
      reviewed("");
      setOrigin(null);
    }
  }, [snapshot?.snapshot_id]);
  function replace(d: Data) {
    generation.current++;
    picking.current++;
    capture(undefined);
    reviewed("");
    setBusy(false);
    setInput(d);
    setSerial((n) => n + 1);
    setError("");
    setReport({});
    setRaw(null);
    setOrigin(null);
  }
  function change(v: Field) {
    capture(undefined);
    reviewed("");
    setInput({ ...input, [key]: v });
    setError("");
    setReport({});
    if (tab === "plan") setOrigin(null);
  }
  async function run(d: Data) {
    const serial = ++generation.current;
    setBusy(true);
    setError("");
    setReport({});
    try {
      let request: Data = {
        ...structuredClone(d),
        ...(d.paper_account || projectBasketOnly(d)
          ? {}
          : d.snapshot_id === "sample"
            ? { snapshot_id: "sample" }
            : snapshot
              ? { snapshot_id: snapshot.snapshot_id }
              : {}),
      };
      if (request.income) for (const e of list(obj(request.income).events)) if (!e.pay) delete e.pay;
      if (request.income)
        for (const flow of list(obj(request.income).periods)) if (!flow.actual_day) delete flow.actual_day;
      if (request.budget)
        request.budget = Object.fromEntries(Object.entries(obj(request.budget)).filter(([, v]) => v !== ""));
      if (request.imports)
        request.imports = Object.fromEntries(
          Object.entries(obj(request.imports)).filter(([, v]) => v !== "" && v != null),
        );
      if (
        request.imports &&
        !obj(request.imports).restored_at &&
        Object.keys(obj(obj(request.imports).restored_positions)).length === 0
      )
        delete obj(request.imports).restored_positions;
      if (request.flows)
        for (const schedule of list(request.flows))
          for (const p of list(schedule.periods)) if (!p.actual_day) delete p.actual_day;
      if (request.plan)
        request.plan = {
          ...obj(request.plan),
          shocks: Object.fromEntries(
            Object.entries(obj(obj(request.plan).shocks)).filter(([, v]) => v != null),
          ),
        };
      if (!request.snapshot_id && !Object.keys(d).length) throw Error(t("portfolio.page.emptyTitle"));
      const result = await api.reviewPortfolio(request);
      if (generation.current !== serial) return;
      if (request.paper_account) {
        if (
          result.paper_account !== request.paper_account ||
          !/^paper-[a-f0-9]{64}$/.test(String(result.snapshot_id)) ||
          (request.snapshot_id && request.snapshot_id !== result.snapshot_id)
        )
          throw Error(t("casebook.missing_or_changed"));
        request = { ...request, snapshot_id: result.snapshot_id };
        setInput({ ...d, snapshot_id: result.snapshot_id });
      } else if ((result.snapshot_id ?? undefined) !== request.snapshot_id)
        throw Error(t("casebook.missing_or_changed"));
      if (snapshot && request.snapshot_id === snapshot.snapshot_id && Array.isArray(result.accounts)) {
        result.accounts = list(result.accounts).map((r, i) => ({
          ...r,
          account: snapshot.accounts[i]?.label || r.account,
        }));
      }
      capture(request);
      reviewed("");
      setReport(result);
      setEdit(false);
      setRaw(null);
    } catch (e) {
      if (serial === generation.current) {
        setError(String(e));
        setEdit(true);
      }
    } finally {
      if (serial === generation.current) setBusy(false);
    }
  }
  async function demo() {
    const serial = ++generation.current;
    setBusy(true);
    try {
      const example = obj((await api.reviewPortfolio({ example: true })).input);
      if (serial !== generation.current) return;
      replace(example);
      setTab("book");
      await run(example);
    } catch (e) {
      if (serial !== generation.current) return;
      setError(String(e));
      setBusy(false);
    }
  }
  function choose(next: string) {
    setTab(next);
    setRaw(null);
    setError("");
    setEdit(!report[next === "plan" ? "allocation" : next]);
    if (next === "plan" && !input.plan && (snapshot || paperId) && !sample)
      setInput({ ...input, plan: fresh() });
  }
  function relative(row: Data) {
    const { start, end, currency, total_return, versions, stage, report: pin, binding, version } = row;
    const relative: Data = {
      currency,
      benchmark: "",
      source: "",
      periods: [
        {
          start,
          end,
          weights: { Total: 1 },
          benchmark_weights: { Total: 1 },
          returns: { Total: total_return },
          benchmark_returns: { Total: null },
        },
      ],
    };
    if (versions) relative.versions = versions;
    else {
      relative.version = version;
      if (stage === "shadow") relative.binding = binding;
      else relative.report = pin;
    }
    replace({ ...(!versions && input.research ? { research: input.research } : {}), relative });
    setOpen(true);
    setTab("relative");
    setEdit(true);
    section.current?.scrollIntoView?.({ block: "start" });
  }
  useEffect(() => {
    function onRelative(e: Event) {
      relative((e as CustomEvent<Data>).detail);
    }
    if (!tabs.includes("relative")) return;
    window.addEventListener("portfolio-relative", onRelative);
    return () => window.removeEventListener("portfolio-relative", onRelative);
  }, [input]);
  function stageBudget(r: Data) {
    const pin: Data = { idea: obj(report.research).idea };
    for (const name of ["revision", "binding", "version"]) if (r[name]) pin[name] = r[name];
    if (r.binding || r.origin === "assumption") pin.day = String(r.as_of).slice(0, 10);
    const label = String(r.revision ?? r.binding) + " / " + String(r.symbol);
    const next = [
      ...sleeves.filter((s) => s.label !== label),
      {
        label,
        pin,
        share: 1,
        mode: r.mode ?? "absolute",
        day: String(r.as_of).slice(0, 10),
        symbol: r.symbol,
        weight: r.raw_weight ?? r.weight,
      },
    ];
    setSleeves(next.map((s) => ({ ...s, share: 1 / next.length })));
  }
  function makeBudget() {
    const base = sample ? obj(input.plan) : fresh();
    const objInput = { ...input };
    delete objInput.research;
    if (sample) {
      const disclosures = structuredClone(list(input.disclosures));
      list(disclosures[0].holdings)[0].pct_of_net_assets = 18;
      objInput.disclosures = disclosures;
    }
    const group = sample
      ? [0.08, 0.06].map((weight, n) => ({
          label: "Sample " + (n + 1),
          share: 0.5,
          day: "2026-12-23",
          symbol: "DEMO.US",
          mode: "absolute",
          weight,
        }))
      : sleeves;
    const caps: Data = {};
    for (const s of group) {
      const parts = String(s.symbol).split(".");
      const market = parts.pop();
      caps[market + ":" + parts.join(".")] = 0.1;
    }
    const payload = { ...objInput, plan: base, budget: { sleeves: group, caps, inactive: "block" } };
    replace(payload);
    setTab("plan");
    setEdit(true);
    if (sample) void run(payload);
  }
  async function template() {
    try {
      const template = obj((await api.reviewPortfolio({ example: true })).input);
      const next = template[key];
      if (next == null) return;
      function blank(x: Field, name: string): Field {
        if (Array.isArray(x)) return x.map((v) => blank(v, name));
        if (x && typeof x === "object")
          return Object.fromEntries(Object.entries(x).map(([k, v]) => [k, blank(v, k)]));
        if (typeof x === "number") return null;
        if (typeof x === "boolean") return false;
        if (
          [
            "environment",
            "format",
            "kind",
            "side",
            "delivery",
            "stage",
            "event",
            "cancel",
            "adjustment",
            "currency",
            "timezone",
            "unit",
            "session",
          ].includes(name)
        )
          return x;
        return "";
      }
      replace({ ...input, [key]: blank(next, key) });
      setEdit(true);
    } catch (err) {
      setError(String(err));
    }
  }
  function replay(r: Data) {
    const demo =
      sample && r.origin === "execution" && r.order === "leg1" && r.symbol === "DEMO.US" && r.quantity === 10;
    const data = demo
      ? structuredClone(tapeExample)
      : {
          origin: r.origin,
          order: r.order,
          source: "",
          initial_cash: r.capital ?? null,
          depth: {
            tick: null,
            fee_per_unit: null,
            route: { venue: "", latency_ns: null },
            observations: [
              {
                at: "",
                decided_at: r.at ? String(Date.parse(String(r.at))) + "000000" : "",
                target: Number(r.quantity) * (r.side === "buy" ? 1 : -1),
                bids: [[null, null]],
                asks: [[null, null]],
              },
            ],
          },
        };
    replace({ ...input, tape: data });
    setTab("tape");
    setEdit(true);
  }
  function journalOf(symbol: string) {
    const imported = tab !== "execution";
    const base = obj(report[imported ? "imports" : "execution"]);
    if (obj(base.basket_evidence).basket) {
      replace({ journal: { basket: obj(base.basket_evidence).basket, symbol, currency: "USD", source: "project_basket" } });
      setTab("journal");
      setEdit(true);
      return;
    }
    const journal: Data = {
      source: base.source ?? base.actual,
      currency: base.currency,
      symbol,
      use_import: imported,
      use_execution: !imported,
      use_history: tab === "history",
      lots: {},
      bars: [],
    };
    if (tab === "history") journal.end = obj(report.history).through;
    replace({ ...input, journal });
    setTab("journal");
    setEdit(true);
  }
  function apply(r: Data) {
    const plan = fresh(),
      targets = obj(plan.targets),
      id = String(r.id);
    if (!(id in targets) || targets.CASH == null) return;
    targets.CASH = Number(targets.CASH) + Number(targets[id]) - Number(r.weight);
    targets[id] = r.weight;
    const draft = { ...input, plan };
    if ("budget" in draft) delete draft.budget;
    replace(draft);
    setOrigin(r);
    setTab("plan");
    setEdit(true);
  }
  function parse(text: string) {
    try {
      const file = JSON.parse(text);
      const wrapped = file && typeof file === "object" && ("review" in file || "request" in file);
      let parsed = file;
      if (wrapped) {
        // Only hydrate inputs. A saved tool response is neither a live snapshot nor a validation result.
        const card = "request" in file;
        const allowed = card
          ? ["artifact_type", "generated_by_tool", "mode", "generated_run_dir", "request", "response", "interpretation"]
          : ["review", "_meta", "description", "source_receipt", "occ_reference", "assumptions", "results", "notes"];
        const meta = file._meta ?? {};
        const payload = card ? file.request?.review : file.review;
        if (
          ("notes" in file && typeof file.notes !== "string" &&
            (!file.notes || typeof file.notes !== "object" || Array.isArray(file.notes) ||
              Object.values(file.notes).some((value) => typeof value !== "string"))) ||
          Object.keys(file).some((key) => !allowed.includes(key) &&
            (card || !/^engine_results(?:_\d{4}-\d{2}-\d{2})?$/.test(key))) ||
          (card && (Object.keys(obj(file.request)).length !== 1 ||
            file.generated_by_tool !== "portfolio_summary" || file.mode !== "read_only")) ||
          typeof meta !== "object" || Array.isArray(meta) ||
          !payload || typeof payload !== "object" || Array.isArray(payload) || !Object.keys(payload).length ||
          (meta.paper_account != null && meta.paper_account !== payload.paper_account) ||
          (meta.snapshot_id != null && payload.snapshot_id != null && payload.snapshot_id !== meta.snapshot_id)
        )
          throw Error(t("casebook.missing_or_changed"));
        parsed = { ...payload };
        if (meta.snapshot_id != null) parsed.snapshot_id = meta.snapshot_id;
      }
      if (
        !parsed ||
        typeof parsed !== "object" ||
        Array.isArray(parsed) ||
        Object.keys(parsed).some(k => ![...tabs, "mode", "disclosures", "snapshot_id", "paper_account", "paper_marks"].includes(k)) ||
        ("mode" in parsed && parsed.mode !== "read_only") ||
        (parsed.paper_account && paperId && parsed.paper_account !== paperId) ||
        (parsed.paper_marks && !parsed.paper_account) ||
        (parsed.paper_account != null
          ? typeof parsed.paper_account !== "string" ||
            !parsed.paper_account.trim() ||
            (parsed.snapshot_id != null && !/^paper-[a-f0-9]{64}$/.test(parsed.snapshot_id))
          : parsed.snapshot_id &&
            parsed.snapshot_id !== "sample" &&
            parsed.snapshot_id !== snapshot?.snapshot_id)
      )
        throw Error(t("casebook.missing_or_changed"));
      replace(parsed);
      if (parsed.paper_account) {
        selectPaper(parsed);
        setSleeves([]);
        if (!wrapped) void run(parsed);
      }
      const included = (name: string) =>
        name === "book" ? parsed.disclosures : name === "quotes" ? parsed.quotes || parsed.close_check : parsed[name];
      setTab(included(tab) ? tab : tabs.find(included) ?? "book");
      setEdit(wrapped || !parsed.paper_account);
    } catch (e) {
      setError(String(e));
      setReport({});
    }
  }
  function candidate(row: Data = {}, sampleCap = false) {
    const symbol = String(row.symbol || "NEW.US"),
      parts = symbol.split("."),
      market = String(parts.pop());
    const id = market + ":" + parts.join(".").replace(/^0+(?=\d)/, "");
    const demo = sample && !row.revision;
    const plan = demo
      ? {
          ...obj(input.plan),
          turnover_limit: 1,
          fee_bps: 0,
          new_cash: null,
          targets: { "US:AAA": 0.2, "US:BBB": 0.1, "US:DEMO": 0.05, "US:TEST": 0.2, CASH: 0.45 },
        }
      : list(input.candidates).length
        ? obj(input.plan)
        : fresh();
    const targets = { ...obj(plan.targets) };
    if (!("CASH" in targets) || id in targets) return;
    const weight = Number(row.weight ?? (sampleCap ? 0.07 : 0.15));
    targets[id] = weight;
    targets.CASH = Number(targets.CASH) - weight;
    const pin: Data = row.revision
      ? { pin: { idea: row.idea || obj(report.research).idea, revision: row.revision } }
      : {};
    const next: Data = {
      ...input,
      plan: { ...plan, targets, ...(row.paper ? { find_alternative: true } : {}) },
      candidates: [
        ...list(input.candidates),
        {
          ...pin,
          symbol,
          currency:
            row.currency ||
            ({ US: "USD", HK: "HKD", SH: "CNY", SZ: "CNY" } as Record<string, string>)[market] ||
            "",
          source: demo ? "Sample" : "",
          price: demo ? (sampleCap ? 10 : 40) : null,
          at: demo ? "2026-12-24T21:00Z" : "",
          lot: demo ? (sampleCap ? 1 : 10) : null,
          account: "account_1",
          settled_usd: demo ? 4500 : null,
          eligible: demo,
          minimum_fee_usd: 0,
          cap: sampleCap ? 0.1 : 1,
        },
      ],
    };
    delete next.budget;
    if (sampleCap)
      next.disclosures = list(input.disclosures).map((d, i) => ({
        ...d,
        holdings: [
          { symbol, pct_of_net_assets: i ? 4 : 18 },
          { symbol: "OTHER.US", pct_of_net_assets: i ? 96 : 82 },
        ],
      }));
    replace(next);
    setTab("plan");
    setEdit(!demo);
    if (demo) void run(next);
  }
  function extend(kind: string) {
    try {
      const plan = structuredClone(input.plan ? obj(input.plan) : fresh());
      const targets = obj(plan.targets),
        key = Object.keys(targets).find((k) => k !== "CASH") || "";
      const next: Data = { ...input, plan };
      if (kind === "tree") {
        next.tree =
          sample && input.candidates
            ? [
                { id: "Equity", parent: "", share: 0.6, listing: "" },
                { id: "Overseas", parent: "Equity", listing: "US:NEW", share: 0.4, accounts: ["account_1"] },
                { id: "Domestic", parent: "Equity", listing: "US:TEST", share: 0.6 },
                { id: "Cash", parent: "", share: 0.4, listing: "CASH" },
              ]
            : Object.entries(targets).map(([listing, share]) => ({
                id: listing,
                parent: "",
                share,
                listing,
                accounts: ["account_1"],
              }));
      }
      if (kind === "flows") {
        const periods = ["2026-12-28", "2026-12-29", "2026-12-30"].map((day, i) => ({
          day: sample ? day : "",
          id: String(i + 1),
          amount_usd: [-100, 300, -150][i],
          ...(i === 1
            ? {
                receipt: sample ? "sample-2" : "",
                actual_usd: sample ? 200 : null,
                actual_day: sample ? day : "",
              }
            : {}),
        }));
        next.flows = [
          {
            account: "account_1",
            listing: sample ? "US:TEST" : key,
            settled_usd: sample ? 0 : null,
            reserve_usd: 0,
            lot: 1,
            sessions: 1,
            source: sample ? "Sample" : "",
            periods,
          },
        ];
        if (sample) plan.new_cash = null;
      }
      if (kind === "joint") {
        const o = obj(JSON.parse(query.get("overlay") || "{}"));
        const initial = list(o.legs);
        next.joint = {
          account: "account_1",
          days: 5,
          vol_change: 0.05,
          rate: o.rate ?? 0.05,
          fx_changes: { CNY: 0 },
          legs: (initial.length ? initial : [{ kind: "call", strike: 100, contracts: -1 }]).map((l, i) => ({
            contract: String(i + 1),
            symbol: sample ? "DEMO.US" : "",
            currency: "USD",
            expiry: sample ? "2027-01-15" : "",
            delivery: sample ? "physical" : "unknown",
            source: sample ? "Sample" : "",
            verified_at: sample ? "2026-12-24T20:00Z" : "",
            spot: o.spot ?? 100,
            volatility: o.volatility ?? 0.25,
            multiplier: o.multiplier ?? 100,
            ...l,
          })),
        };
        if (sample) plan.shocks = { "US:DEMO": 0.2, "US:AAA": 0, "US:BBB": 0, "US:TEST": -0.1 };
      }
      replace(next);
      setEdit(true);
      if (sample && !(tabs.includes("plan") && query.has("overlay"))) void run(next);
    } catch (e) {
      setError(String(e));
    }
  }
  async function wrapup() {
    if (!verified || !idea || !decision.trim()) return;
    const serial = generation.current;
    const review = Object.fromEntries(
      Object.entries(verified).filter(([k]) =>
        [
          "plan",
          "paper_account",
          "paper_marks",
          "snapshot_id",
          "disclosures",
          "candidates",
          "tree",
          "joint",
          "flows",
          "budget",
        ].includes(k),
      ),
    );
    try {
      const saved = await request<Data>("/api/projects/ideas/" + encodeURIComponent(idea) + "/research", {
        method: "POST",
        body: JSON.stringify({
          schema: "panel-review/v1",
          input: {
            paper: query.get("paper"),
            review,
            decision,
            ...(query.has("basketSymbol") ? { symbol: query.get("basketSymbol") } : {}),
          },
        }),
      });
      if (generation.current === serial) reviewed(String(saved.revision));
    } catch (e) {
      if (generation.current !== serial) return;
      setError(String(e));
    }
  }
  async function paperPlan(demo = false) {
    const serial = ++generation.current;
    setBusy(false);
    try {
      const pin = query.get("paper");
      const data = await request<Data>("/api/projects/ideas/" + encodeURIComponent(idea!) + "/research");
      const saved = obj(
        obj(
          list(data.documents).find(
            (r) =>
              r.revision === pin &&
              r.schema === (query.has("basketSymbol") ? "basket-replay/v1" : "panel-paper/v1"),
          )?.document,
        ).result,
      );
      const symbol = query.get("basketSymbol") || String(saved.symbol),
        id = "US:" + symbol.split(".")[0];
      const weight = query.has("basketSymbol")
        ? obj(saved.proposals)[symbol]
        : obj(list(saved.rows).slice(-1)[0]?.target)[symbol];
      const base = demo ? obj((await api.reviewPortfolio({ example: true })).input) : {};
      if (serial !== generation.current) return;
      const plan = demo ? obj(base.plan) : fresh();
      const targets = obj(plan.targets);
      if (typeof weight !== "number" || !Number.isFinite(weight))
        throw Error(label("missing") + " · " + symbol);
      if (!(id in targets)) {
        if (demo && weight > 0 && "CASH" in targets) {
          // A sample can illustrate the allocation. Its date and marks cannot establish
          // a contemporaneous link to the research account. Never invent a quote.
          plan.targets = { ...targets, [id]: weight, CASH: Number(targets.CASH) - weight };
          plan.new_cash = null;
          plan.turnover_limit = 1;
          plan.find_alternative = true;
          replace({
            snapshot_id: "sample", plan, disclosures: base.disclosures,
            candidates: [{ symbol, currency: "USD", account: "account_1", source: "", price: null,
              at: "", lot: 1, settled_usd: null, minimum_fee_usd: 0, eligible: false, cap: 1 }],
          });
          setTab("plan");
          setEdit(true);
          return;
        }
        if (!demo && weight > 0 && "CASH" in targets)
          return candidate({ symbol, weight, idea, revision: pin, paper: true });
        throw Error(label("candidates") + " · " + symbol);
      }
      targets.CASH = Number(targets.CASH) + Number(targets[id]) - weight;
      targets[id] = weight;
      plan.find_alternative = true;
      if (demo) {
        plan.new_cash = null;
        plan.turnover_limit = 1;
      }
      const next = { ...base, plan };
      replace(next);
      setTab("plan");
      setEdit(true);
      await run(next);
    } catch (e) {
      if (serial === generation.current) setError(String(e));
    }
  }
  function openPaper(d: Data) {
    replace(d);
    setPast(undefined);
    setSleeves([]);
    selectPaper(d);
    setTab("book");
    setEdit(false);
    if (d.paper_account) void run(d);
    else if (snapshot) void run({});
  }
  async function prepareMarks(id: string) {
    const ticket = ++picking.current;
    try {
      const a = await paperApi.get(id);
      if (ticket !== picking.current || id !== a.id) return;
      selectPaper(markTemplate(a));
    } catch (e) {
      if (ticket === picking.current) setError(String(e));
    }
  }
  useEffect(() => {
    if (!open) return;
    let live = true;
    paperApi
      .list()
      .then((rows) => {
        if (!live) return;
        listAccounts(rows);
        const id = query.get("paper_account");
        if (id && rows.some((r) => r.id === id) && !paperId && !input.snapshot_id)
          openPaper({ paper_account: id });
      })
      .catch(() => {
        if (live) listAccounts([]);
      });
    return () => {
      live = false;
    };
  }, [open]);
  const title = label("title");
  return (
    <section ref={section} id="review" className="min-w-0 rounded-xl border bg-card p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button
          className="flex items-center gap-2 font-semibold"
          aria-expanded={open}
          onClick={() => {
            setOpen(!open);
            if (!open && snapshot && !Object.keys(report).length && !Object.keys(input).length) void run({});
          }}
        >
          <span aria-hidden>{open ? "−" : "+"}</span>
          {title}
        </button>
        <div className="flex flex-wrap gap-2">
          {open && (
            <button
              className={button}
              disabled={busy}
              onClick={() => {
                setSleeves([]);
                replace({});
                setTab("book");
                setEdit(!snapshot);
                if (snapshot) void run({});
              }}
            >
              {label("reset")}
            </button>
          )}
          <button
            className={button}
            disabled={busy}
            onClick={() => {
              setOpen(true);
              void demo();
            }}
          >
            {label("sample")}
          </button>
        </div>
      </div>
      {open && (
        <div className="mt-3 min-w-0 space-y-4">
          <div
            className={
              "break-all text-xs " + (sample ? "font-semibold text-warning" : "text-muted-foreground")
            }
          >
            {sample ? label("sample") + " · " : ""}
            {sid} {String(report.as_of ?? "")} · {label("readOnly")}
          </div>
          {(accounts.length > 0 || !!paperId) && (
            <div className="space-y-2 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <select
                  className={button + " max-w-full bg-background"}
                  aria-label={label("paperBook")}
                  value={paperId}
                  onChange={(e) => openPaper(e.target.value ? { paper_account: e.target.value } : {})}
                >
                  <option value="">{label("paperBook")}</option>
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      Paper · {a.label} · {a.base_currency}
                    </option>
                  ))}
                  {paperId && !accounts.some((a) => a.id === paperId) && (
                    <option value={paperId}>Paper · {paperId}</option>
                  )}
                </select>
                {!!paperId && (
                  <>
                    <Link className="underline" to={"/paper-trading?account=" + encodeURIComponent(paperId)}>
                      Paper ↗
                    </Link>
                    <button className={button} onClick={() => openPaper({ paper_account: paperId })}>
                      {label("paperClose")}
                    </button>
                    <button className={button} onClick={() => prepareMarks(paperId)}>
                      {label("paperMarks")}
                    </button>
                  </>
                )}
              </div>
              {!!paperId && paperInput.paper_account === paperId && !!paperInput.paper_marks && (
                <div className="space-y-2">
                  <Inputs
                    name="paper_marks"
                    value={paperInput.paper_marks}
                    change={(v) => selectPaper({ ...paperInput, paper_marks: v })}
                  />
                  <button
                    className={button}
                    onClick={() => openPaper({ paper_account: paperId, paper_marks: paperInput.paper_marks })}
                  >
                    {label("paperMarks")} → {label("book")}
                  </button>
                </div>
              )}
            </div>
          )}
          {tabs.includes("plan") && query.has("paper") && (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <a
                className="underline"
                href={
                  "/projects/" + query.get("project") + "?idea=" + idea + "&revision=" + query.get("paper")
                }
              >
                Paper · {query.get("paper")}
              </a>
              <button className={button} disabled={!snapshot && !paperId} onClick={() => paperPlan()}>
                {label("find_alternative")}
              </button>
              <button className={button} onClick={() => paperPlan(true)}>
                {label("find_alternative")} · {label("sample")}
              </button>
              {Boolean(report.allocation) && (
                <>
                  <input
                    className={field}
                    placeholder={label("decision")}
                    value={decision}
                    onChange={(e) => decide(e.target.value)}
                  />
                  <button className={button} disabled={!decision.trim()} onClick={wrapup}>
                    {label("wrapup")}
                  </button>
                </>
              )}
              {savedReview && (
                <a
                  className="underline"
                  href={"/projects/" + query.get("project") + "?idea=" + idea + "&revision=" + savedReview}
                >
                  {savedReview} ↗
                </a>
              )}
            </div>
          )}
          <div className="flex flex-wrap gap-1 border-b pb-2">
            {tabs.map((k) => (
              <button
                key={k}
                disabled={busy}
                aria-pressed={tab === k}
                className={
                  "rounded-md px-3 py-2 text-sm " +
                  (tab === k ? "bg-primary text-primary-foreground" : "hover:bg-muted")
                }
                onClick={() => choose(k)}
              >
                {label(k)}
              </button>
            ))}
          </div>
          {busy ? (
            <p role="status">{t("paper.working")}</p>
          ) : (
            <>
              {error && (
                <p role="alert" className="whitespace-pre-wrap break-words text-sm text-danger">
                  {error}
                </p>
              )}
              {origin && tab === "plan" && (
                <p className="text-sm">
                  {label("origin")} · {String(origin.origin)} · {String(origin.as_of)} ·{" "}
                  {String(origin.revision ?? origin.binding)}
                </p>
              )}
              {loaded && tab === "simulation" && (
                <details
                  onToggle={(e) => {
                    if (!e.currentTarget.open) setDestination({});
                  }}
                >
                  <summary className="cursor-pointer text-sm text-primary">{label("pause")}</summary>
                  <SelectIdea strategyOnly change={setDestination} />
                  {Boolean(destination.idea) && (
                    <Link
                      className="text-sm underline"
                      state={{ idea: destination.idea, simulation: input.simulation }}
                      to={
                        "/projects/" +
                        encodeURIComponent(String(destination.project)) +
                        "?idea=" +
                        encodeURIComponent(String(destination.idea))
                      }
                    >
                      {label("pause")} · {String(obj(input.simulation).symbol)} ↗
                    </Link>
                  )}
                </details>
              )}
              {tab === "research" && !!input.research && (
                <label>
                  {label("as_of")}{" "}
                  <input
                    type="date"
                    className={button}
                    value={String(obj(input.research).day ?? "")}
                    onChange={(e) =>
                      replace({ ...input, research: { ...obj(input.research), day: e.target.value || null } })
                    }
                  />
                </label>
              )}
              {tabs.includes("plan") && tab === "research" && !!report.research && !!snapshot && (
                <div className="flex flex-wrap gap-2">
                  {[
                    ...list(obj(report.research).targets).filter((r) => r.candidate && r.revision),
                    ...list(obj(report.research).rows)
                      .filter((r) => r.visible && r.revision)
                      .flatMap((r) =>
                        [...(Array.isArray(r.members) ? r.members : []), r.symbol]
                          .filter(
                            (s) =>
                              typeof s === "string" &&
                              s.includes(".") &&
                              !(
                                String(s) in
                                Object.fromEntries(
                                  list(obj(report.book).rows).map((b) => [String(b.symbol), true]),
                                )
                              ),
                          )
                          .map((symbol) => ({ ...r, symbol }) as Data),
                      ),
                  ].map((r, i) => (
                    <button key={i} className={button} onClick={() => candidate(r)}>
                      + {label("candidates")} · {String(r.symbol)} · {String(r.revision)}
                    </button>
                  ))}
                </div>
              )}
              {tab === "relative" && !!obj(input.relative).basket && (
                <div className="space-y-2 text-sm">
                  <label className="block">
                    <input type="checkbox" checked={!!obj(input.relative).market_model}
                      onChange={(e) => change({...obj(input.relative), market_model: e.target.checked})} /> {label("realizedFactors")}
                  </label>
                  <label className="block">
                    {label("peerGroups")} · CSV (symbol,sector,as_of,source)
                    <input type="file" accept=".csv" className="block w-full" onChange={async (e) => {
                      const file = e.target.files?.[0];
                      if (!file) return;
                      const ticket = ++generation.current;
                      try {
                        if (file.size > 2_000_000) throw Error("CSV ≤ 2 MB");
                        const [header, ...rows] = (await file.text()).trim().split(/\r?\n/);
                        if (header !== "symbol,sector,as_of,source" || !rows.length || rows.length > 500)
                          throw Error("symbol,sector,as_of,source · 1–500");
                        const sector_tags = rows.map(row => {
                          const [symbol, sector, as_of, ...source] = row.split(",").map(x => x.trim());
                          if (!symbol || !sector || !/^\d{4}-\d{2}-\d{2}$/.test(as_of) || !source.join(","))
                            throw Error("symbol,sector,as_of,source · YYYY-MM-DD");
                          return {symbol, sector, as_of, source:source.join(",")};
                        });
                        if (ticket === generation.current) change({...obj(input.relative), sector_tags});
                      } catch (err) {
                        if (ticket === generation.current) setError(String(err));
                      }
                    }} />
                  </label>
                <label className="text-sm">
                  {label("benchmark")} · CSV (day,close)
                  <input type="file" accept=".csv" className="block w-full"
                    onChange={async (e) => {
                      const file = e.target.files?.[0];
                      if (!file) return;
                      const ticket = ++generation.current;
                      try {
                        if (file.size > 2_000_000) throw Error("CSV ≤ 2 MB");
                        const [head, ...rows] = (await file.text()).trim().split(/\r?\n/);
                        if (head.trim() !== "day,close" || !rows.length || rows.length > 1000) throw Error("day,close · 1–1000");
                        const benchmark_closes = rows.map((row) => {
                          const [day, price, extra] = row.split(",");
                          const close = Number(price);
                          if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || extra !== undefined || !Number.isFinite(close) || close <= 0)
                            throw Error("day,close · YYYY-MM-DD · > 0");
                          return {day, close};
                        });
                        if (ticket === generation.current) change({ ...obj(input.relative), benchmark_closes,
                          benchmark_source: obj(input.relative).benchmark_source || file.name });
                      } catch (err) {
                        if (ticket === generation.current) setError(String(err));
                      }
                    }} />
                </label>
                </div>
              )}
              {tab === "simulation" && Boolean(input.simulation) && (
                <button
                  className={button}
                  onClick={() => {
                    const sim = structuredClone(obj(input.simulation)),
                      bars = list(sim.bars),
                      last = bars[bars.length - 1];
                    if (sample) last.low = 80;
                    sim.detail = {
                      symbol: sim.symbol,
                      parent: sim.source,
                      source: sample ? "Sample 30m" : "",
                      minutes: 30,
                      end: last.at,
                      bars: sample
                        ? Array.from({ length: 7 }, (_, i) => ({
                            at: new Date(Date.parse(String(last.at)) - (6 - i) * 1800000).toISOString(),
                            high: i === 0 || i === 6 ? 112 : 103,
                            low: i === 1 ? 80 : 95,
                            close: i === 6 ? 111 : 100,
                            volume: i === 6 ? 80 : 70,
                          }))
                        : [{ at: "", high: null, low: null, close: null, volume: null }],
                    };
                    replace({ ...input, simulation: sim });
                    setEdit(true);
                  }}
                >
                  {label("detail")}
                </button>
              )}
              {past && (
                <details>
                  <summary>
                    {label("history")} · {String(past.snapshot_id)} · {label("readOnly")}
                  </summary>
                  <Ledger rows={[past]} columns="as_of" />
                  <Ledger rows={list(obj(past.alternative).rows)} columns="id quantity fee" />
                  {!!accountKey && accountKey === past.accountKey && !sample && (
                    <button
                      type="button"
                      className={button}
                      onClick={() => {
                        const plan: Data = fresh(),
                          targets = obj(plan.targets),
                          prior = obj(obj(past.choices).targets);
                        if (!Object.keys(targets).length || Object.keys(prior).some((k) => !(k in targets)))
                          return setError(label("candidates"));
                        const next = {
                          plan: {
                            ...plan,
                            ...Object.fromEntries(
                              Object.entries(obj(past.choices)).filter(([k]) =>
                                [
                                  "fee_bps",
                                  "turnover_limit",
                                  "no_sell",
                                  "max_weight",
                                  "min_cash",
                                  "band",
                                ].includes(k),
                              ),
                            ),
                            targets: { ...targets, ...prior },
                            find_alternative: true,
                          },
                        };
                        replace(next);
                        setTab("plan");
                        setEdit(true);
                      }}
                    >
                      {label("plan")} ↩
                    </button>
                  )}
                  <Ledger
                    rows={(!sample && accountKey && past.accountKey === accountKey
                      ? list(obj(report.alternative).rows)
                      : []
                    ).map((row) => {
                      const prior = list(obj(past.alternative).rows).find(
                        (a) => a.id === row.id && a.account === row.account,
                      );
                      return {
                        ...row,
                        qtyDelta: Number(row.quantity) - Number(prior?.quantity || 0),
                        feeDelta: Number(row.fee) - Number(prior?.fee || 0),
                      };
                    })}
                    columns="id quantity fee qtyDelta feeDelta"
                  />
                </details>
              )}
              {tab === "package" && !!input.package && (
                <button
                  className={button}
                  onClick={() => {
                    const pack = { ...obj(input.package) },
                      q = list(list(pack.marks)[0]?.quotes)[0];
                    if (pack.expiration) delete pack.expiration;
                    else
                      pack.expiration = {
                        day: q?.expiry || "",
                        source: pack.source,
                        stock_sell: 0,
                        stock_margin: 0.25,
                        cash: 0,
                        shares: 0,
                        spot: pack.spot,
                      };
                    replace({ ...input, package: pack });
                    setEdit(true);
                  }}
                >
                  {obj(input.package).expiration ? "−" : "+"} {label("delivery")}
                </button>
              )}
              {tab === "income" && !!report.income && !!input.plan && (
                <button
                  className={button}
                  onClick={() => {
                    const calendar = obj(input.income),
                      periods = list(obj(report.income).funding);
                    const flows = list(input.flows),
                      prior = flows.find((r) => r.account === calendar.account);
                    if (!periods.length) return setError(label("missing"));
                    const updated = {
                      ...(prior?.listings ? {} : { listing: sample
                        ? "US:TEST"
                        : Object.keys(obj(obj(input.plan).targets)).find((k) => k !== "CASH") || "" }),
                      lot: 1,
                      sessions: 1,
                      source: label("income"),
                      ...prior,
                      account: calendar.account,
                      settled_usd: calendar.settled_usd,
                      reserve_usd: Number(calendar.reserved_usd) + Number(calendar.margin_usd),
                      periods,
                    };
                    replace({ ...input, flows: [...flows.filter((r) => r !== prior), updated] });
                    setTab("plan");
                    setEdit(true);
                  }}
                >
                  {label("income")} → {label("flows")}
                </button>
              )}
              {extensions.includes(tab) && !input[tab] && (
                <button
                  className={button}
                  onClick={() => {
                    replace({ ...input, ...accountInputs(tab, input, sample) });
                    setEdit(true);
                  }}
                >
                  + {label(tab)}
                </button>
              )}
              {tab === "plan" && !!input.plan && (
                <>
                  <button
                    className={button}
                    onClick={() => {
                      const plan = { ...obj(input.plan) };
                      if (plan.active_risk) delete plan.active_risk;
                      else {
                        plan.active_risk = riskInputs(plan, sample);
                        plan.find_alternative = true;
                      }
                      replace({ ...input, plan });
                      setEdit(true);
                    }}
                  >
                    {obj(input.plan).active_risk ? "−" : "+"} {label("active_risk")}
                  </button>
                  <Ledger scope="sectorRecord"
                    rows={Object.entries(obj(obj(obj(report.alternative).active_risk).sector_evidence))
                      .map(([symbol, evidence]) => ({ symbol, ...obj(evidence) }))}
                    columns="symbol kind as_of available_at source cash unknown" />
                  {!!obj(report.alternative).active_risk && (
                    <Ledger
                      rows={[obj(obj(report.alternative).active_risk)]}
                      columns="projected_te active_sector eligible"
                    />
                  )}
                </>
              )}
              {tab === "chain" && (
                <label className={button}>
                  CSV · {label("chain")}{" "}
                  <input
                    type="file"
                    accept=".csv"
                    onChange={async (e) => {
                      const f = e.target.files?.[0];
                      if (!f) return;
                      try {
                        const marks = chainCsv(await f.text());
                        replace({
                          ...input,
                          chain: {
                            symbol: "",
                            kind: "call",
                            minimum_days: 3,
                            roll_days: 1,
                            quantity: 1,
                            cash: 10000,
                            rate: 0,
                            fee: 0,
                            freshness_minutes: 15,
                            ...obj(input.chain),
                            marks,
                            source: f.name,
                          },
                        });
                        setEdit(true);
                      } catch (err) {
                        setError(String(err));
                      }
                    }}
                  />
                </label>
              )}
              {tab === "chain" && !input.chain && (
                <button
                  className={button}
                  onClick={() => {
                    const at = "2026-12-21T21:00Z";
                    replace({
                      ...input,
                      chain: {
                        symbol: "DEMO.US",
                        source: "Sample",
                        kind: "call",
                        minimum_days: 3,
                        roll_days: 1,
                        quantity: 1,
                        cash: 10000,
                        rate: 0.04,
                        fee: 1,
                        freshness_minutes: 15,
                        marks: [
                          {
                            at,
                            spot: 100,
                            quotes: [
                              {
                                contract: "CALL100",
                                expiry: "2026-12-24",
                                kind: "call",
                                strike: 100,
                                multiplier: 100,
                                delivery: "cash",
                                listed: "2026-10-01T15:00Z",
                                received: at,
                                bid: 1,
                                ask: 1.1,
                                iv: 0.25,
                              },
                            ],
                          },
                        ],
                      },
                    });
                    setEdit(true);
                  }}
                >
                  + {label("chain")} · {label("sample")}
                </button>
              )}
              {tab === "plan" && (
                <>
                  {Boolean(input.plan) && (
                    <button
                      className={button}
                      onClick={() => {
                        const d = {
                          ...input,
                          plan: {
                            ...obj(input.plan),
                            find_alternative: true,
                            exposure_caps: obj(obj(input.plan).exposure_caps),
                          },
                        };
                        replace(d);
                        void run(d);
                      }}
                    >
                      {label("find_alternative")}
                    </button>
                  )}
                  {Boolean(report.alternative) && (
                    <>
                      <Ledger
                        rows={[obj(report.alternative)]}
                        columns="status reason weights shortfall violations"
                      />
                      <Ledger
                        rows={list(obj(report.alternative).rows)}
                        columns="id account lot quantity fee"
                      />
                    </>
                  )}
                  <div className="flex flex-wrap gap-2">
                    {["tree", "joint", "flows"].map((k) => (
                      <button
                        className={button}
                        key={k}
                        onClick={() => {
                          if (!input[k]) extend(k);
                          else {
                            const d = { ...input };
                            delete d[k];
                            replace(d);
                            setEdit(true);
                          }
                        }}
                      >
                        {input[k] ? "− " : "+ "}
                        {label(k)}
                      </button>
                    ))}
                    <a className={button} href="/options">
                      {t("options.builder.entrySpot")} ↗
                    </a>
                  </div>
                  {Boolean(report.tree) && (
                    <Ledger
                      rows={list(obj(report.tree).rows)}
                      columns="path listing allowed share weight current shortfall"
                    />
                  )}
                  {Boolean(report.joint) && (
                    <Ledger
                      scope="joint" rows={list(obj(report.joint).rows)}
                      columns="plan date feasible equity equity_fx_included options pnl nav cash_usd margin shortfall deliveries shares_after gaps"
                    />
                  )}
                  {[report.flows, obj(report.alternative).flows].map((block, index) => {
                    const flow = obj(block);
                    const rows = list(flow.rows);
                    if (!rows.length) return null;
                    return (
                      <section key={index} className="min-w-0 space-y-2">
                        <h4 className="font-medium">{label(index ? "altFlowTitle" : "wantedFlowTitle")}</h4>
                        {!!flow.target_weights && (
                          <Ledger scope="flows" rows={Object.entries(obj(flow.target_weights)).map(
                            ([listing, weight]) => ({ listing, weight }),
                          )} columns="listing weight" />
                        )}
                        <Ledger
                          rows={rows}
                          scope="flows"
                          columns={rows.some((r) => r.listings)
                            ? "plan day account listings flow flow_basis entries trades holdings weights nav fee fees due release settled_usd unsettled reserve_usd pending_withdrawal deviation reason quote_basis"
                            : "plan day account listing flow receipt quantity fee fees due release settled_usd unsettled shortfall deviation reason"}
                        />
                      </section>
                    );
                  })}
                  {sample && !input.candidates && (
                    <div className="flex flex-wrap gap-2">
                      <button className={button} onClick={() => candidate()}>
                        {label("candidates")} · 37.5 → 30
                      </button>
                      <button className={button} onClick={() => candidate({}, true)}>
                        ETF · 7% + 4%
                      </button>
                    </div>
                  )}
                  {Boolean(report.candidates) && (
                    <>
                      {list(report.candidates).map((row) => {
                        const pin = obj(row.pin);
                        if (!row.project || !pin.idea || !pin.revision) return null;
                        const dest = new URLSearchParams({ idea: String(pin.idea), revision: String(pin.revision) });
                        return (
                          <Link
                            className="block break-all text-sm underline"
                            key={String(row.id)}
                            to={"/projects/" + encodeURIComponent(String(row.project)) + "?" + dest}
                          >
                            {String(row.symbol)} · {label("source")} · {String(pin.revision)} ↗
                          </Link>
                        );
                      })}
                      <Ledger
                        scope="candidateLots"
                        rows={list(report.candidates)}
                        columns="symbol source at currency account price lot eligible settled_usd gaps"
                      />
                      <Ledger
                        scope="candidateLots"
                        rows={list(obj(report.lots).rows)}
                        columns="id account ideal quantity amount_usd weight fee shortfall remaining"
                      />
                    </>
                  )}
                </>
              )}
              {loaded && (
                <Results
                  report={report}
                  tab={tab}
                  apply={apply}
                  stageBudget={stageBudget}
                  relative={relative}
                />
              )}
              {tab === "research" && sleeves.length > 0 && (
                <div>
                  <Inputs name="sleeves" value={sleeves} change={(v) => setSleeves(list(v))} />
                  <button disabled={sleeves.length < 2} className={button} onClick={makeBudget}>
                    {label("sleeves")}
                  </button>
                </div>
              )}
              {tab === "plan" && sample && (
                <button className={button} onClick={makeBudget}>
                  {label("sleeves")} · 8% / 6%
                </button>
              )}
              {["execution", "simulation", "imports"].includes(tab) &&
                list(report.parents)
                  .filter((r) => r.origin === tab)
                  .map((r, n) => (
                    <button key={n} className={button} onClick={() => replay(r)}>
                      {label("tape")} · {String(r.order)} · {String(r.symbol)}
                    </button>
                  ))}
              {loaded &&
                ["execution", "imports", "history"].includes(tab) &&
                Array.from(
                  new Set(
                    (tab === "history"
                      ? [obj(report.history)]
                      : tab === "imports"
                        ? list(obj(report.imports).orders)
                        : Array.isArray(traded) ? traded.map((symbol): Data => ({ symbol }))
                        : list(obj(obj(input.execution).actual).events).filter((e) => e.stage === "fill")
                    )
                      .map((e) => String(e.symbol ?? ""))
                      .filter(Boolean),
                  ),
                ).map((symbol) => (
                  <button type="button" key={symbol} className={button} onClick={() => journalOf(symbol)}>
                    {label("journal")} · {symbol}
                  </button>
                ))}
              {tab === "tape" && (
                <>
                  <p className="text-sm text-muted-foreground">{label("depthHint")}</p>
                  {input.tape != null && (
                    <button
                      className={button}
                      onClick={() => {
                        const next = { ...input };
                        delete next.tape;
                        replace(next);
                        setTab(String(obj(input.tape).origin));
                        void run(next);
                      }}
                    >
                      ← {label(String(obj(input.tape).origin))} · {String(obj(input.tape).order)}
                    </button>
                  )}
                </>
              )}
              {tab === "quotes" && !sample && (
                <button
                  className={button}
                  onClick={() => {
                    const next = { ...input };
                    delete next.quotes;
                    replace({
                      ...next,
                      close_check: { symbol: "", day: "", currency: "USD", sources: ["sina", "yfinance"] },
                    });
                    setEdit(true);
                  }}
                >
                  {label("quotes")} · Sina / Yahoo
                </button>
              )}
              {tab === "plan" && input.budget != null && (
                <details open={edit}>
                  <summary className="cursor-pointer">{label("sleeves")}</summary>
                  <Inputs
                    name="budget"
                    value={{ study: "", report: "", ...obj(input.budget) }}
                    change={(v) => {
                      setReport({});
                      setInput({ ...input, budget: v });
                      setEdit(true);
                    }}
                  />
                  <a
                    className="text-sm underline"
                    href={
                      "/research-lab?allocations=" +
                      list(obj(input.budget).sleeves)
                        .map((r) => r.share)
                        .join(",")
                    }
                  >
                    {t("alphaRun.pool")} ↗
                  </a>
                </details>
              )}
              {tab !== "accounts" && (
                <div className="space-y-3 border-t pt-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <button className={button} aria-expanded={edit} onClick={() => setEdit(!edit)}>
                      {label("edit")}
                    </button>
                    <label className={button + " cursor-pointer"}>
                      {t("casebook.import")}
                      <input
                        type="file"
                        accept=".json"
                        className="sr-only"
                        onChange={async (e) => {
                          const file = e.target.files?.[0];
                          e.target.value = "";
                          if (file)
                            try {
                              parse(await file.text());
                            } catch (err) {
                              setError(String(err));
                            }
                        }}
                      />
                    </label>
                    {tab === "plan" && !sample && proposal && (
                      <button
                        className={button}
                        onClick={() => {
                          replace({ ...input, plan: { ...fresh(), targets: proposal } });
                          setEdit(true);
                        }}
                      >
                        {t("portfolio.rebalance.title")}
                      </button>
                    )}
                  </div>
                  {edit && (
                    <div className="space-y-3">
                      {tab === "journal" && !obj(input.journal).basket && (
                        <>
                          <button
                            type="button"
                            className={button}
                            onClick={() =>
                              change({ symbol: "", source: "", currency: "USD", journal_version: "" })
                            }
                          >
                            {label("journal_version")}
                          </button>
                          {input.journal != null && (
                            <button
                              type="button"
                              className={button}
                              onClick={() =>
                                change({
                                  ...obj(input.journal),
                                  rule: { defined_at: "", source: "", sessions: 5, fee_bps: 0 },
                                })
                              }
                            >
                              {label("rule")}
                            </button>
                          )}
                          {obj(input.journal).use_import === true && (
                            <button
                              type="button"
                              className={button}
                              onClick={() =>
                                change({
                                  ...obj(input.journal),
                                  bars: [{ day: "", high: null, low: null, close: null }],
                                })
                              }
                            >
                              + {label("bars")}
                            </button>
                          )}
                        </>
                      )}
                      {tab === "execution" && input.imports != null && input.execution != null && (
                        <button
                          className={button}
                          type="button"
                          onClick={() => {
                            const actual = obj(obj(input.execution).actual);
                            change({
                              ...obj(input.execution),
                              use_import: true,
                              actual: {
                                ...actual,
                                events: list(actual.events).filter((e) => e.stage !== "fill"),
                              },
                            });
                          }}
                        >
                          {label("use_import")}
                        </button>
                      )}
                      {tab === "research" && (
                        <SelectIdea
                          change={(v) => {
                            replace({ ...input, research: { idea: v.idea } });
                          }}
                        />
                      )}
                      {tab === "plan" &&
                        raw == null &&
                        ["candidates", "tree", "joint", "flows"]
                          .filter((k) => input[k])
                          .map((k) => (
                            <details open key={k}>
                              <summary>{label(k)}</summary>
                              <Inputs
                                name={k}
                                listings={k === "flows" ? Object.keys(obj(obj(input.plan).targets)) : []}
                                value={input[k]}
                                change={(v) => replace({ ...input, [k]: v })}
                              />
                            </details>
                          ))}
                      {raw == null && input[key] != null && (
                        <div
                          key={key + serial}
                          className="max-h-[28rem] overflow-auto rounded-lg bg-muted/30 p-3"
                        >
                          <Inputs
                            name={key}
                            value={
                              tab === "imports"
                                ? {
                                    cursor: null,
                                    disconnected_at: "",
                                    restored_at: "",
                                    restored_positions: {},
                                    ...obj(input.imports),
                                  }
                                : tab === "simulation" && obj(input.simulation).detail
                                  ? { aggregate_detail: false, ...obj(input.simulation) }
                                : tab === "journal" && !obj(input.journal).basket && !("journal_version" in obj(input.journal))
                                  ? { lots: {}, lot_priority: [], ...obj(input.journal) }
                                  : input[key]
                            }
                            change={change}
                          />
                        </div>
                      )}
                      {raw == null && input[key] == null && tab !== "research" && (
                        <div className="text-sm">
                          {label("hint")}{" "}
                          {!extensions.includes(tab) &&
                            tab !== "plan" &&
                            tab !== "tape" &&
                            tab !== "chain" && (
                              <button className={button} onClick={() => void template()}>
                                + {label(tab)}
                              </button>
                            )}
                        </div>
                      )}
                      {raw != null ? (
                        <>
                          <textarea
                            aria-label="JSON"
                            className={field + " min-h-64 font-mono"}
                            dir="ltr"
                            value={raw}
                            onChange={(e) => setRaw(e.target.value)}
                          />
                          <button className={button} onClick={() => parse(raw)}>
                            {t("casebook.import")}
                          </button>
                          <button className={button} onClick={() => setRaw(null)}>
                            {t("thesisTrade.cancel")}
                          </button>
                        </>
                      ) : (
                        <div className="flex gap-3">
                          <button
                            className={button}
                            onClick={() => {
                              setRaw(JSON.stringify(input, null, 2));
                              setReport({});
                            }}
                          >
                            JSON
                          </button>
                          <button
                            className="rounded-md bg-primary px-4 py-2 text-sm text-primary-foreground"
                            onClick={() => void run(input)}
                          >
                            {label("run")}
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
