import { HistoryAudit, Raw } from "@/components/projects/ResearchResults";
import { deskPage } from "@/components/desk/ui";
import { downloadBlob } from "@/lib/download";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { Download, FlaskConical, Loader2 } from "lucide-react";
import { LinkedProjects } from "@/components/projects/LinkedProjects";
import { api, type FundingBreakdown, type LabCatalog, type LabJob, type LabResult, type LabAction } from "@/lib/api";

const fillPageSize = 25;
const inlineTapeLimit = 100_000;
const downloadStyle = "inline-flex items-center gap-2 rounded-lg border px-3 py-2 text-sm";
const field = "w-full rounded-lg border bg-background px-3 py-2 text-sm";
const percent = (value: unknown) => typeof value === "number" ? `${(value * 100).toFixed(2)}%` : "—";
const number = (value: unknown) => typeof value === "number" ? value.toFixed(3) : "—";

function choices(text: string, emptyMessage: string): Array<string | number | boolean | null> {
  return text.split(",").map((item) => {
    const token = item.trim();
    if (!token) throw new Error(emptyMessage);
    try { return JSON.parse(token) as string | number | boolean | null; }
    catch { return token; }
  });
}

import {EventPanel} from "@/components/projects/Workflow"
function verifiedSource(job: LabJob | null, catalog: LabCatalog) {
  const path = job?.request?.run_dir;
  const pin = job?.input_hashes?.source_card_sha256 ?? job?.request?.source_card_sha256;
  if (typeof path !== "string" || typeof pin !== "string" || !pin || job?.source_check?.status !== "verified")
    return undefined;
  const parts = path.split(/[\\/]/);
  const name = parts[parts.length - 1];
  const child = job.source_check.variant;
  if (child) {
    if (!child.version || child.sha256 !== pin || child.name !== name || child.run !== parts[parts.length - 2]) return undefined;
    return { id: child.run, variant: child.name, version: child.version, source_card_sha256: pin };
  }
  const matched = catalog.runs.find(r => r.id === name && r.source_card_sha256 === pin);
  return matched ? {id: matched.id, source_card_sha256: pin, variant: undefined, version: undefined} : undefined;
}

export function ResearchLab() {
  const { t } = useTranslation();
  const [catalog, setCatalog] = useState<LabCatalog>({ runs: [], cases: [] });
  const [action, setAction] = useState<LabAction>("cost_sensitivity");
  const [source, setSource] = useState("");
  const [base, setBase] = useState("");
  const [funding, setFunding] = useState("");
  const [tape, setTape] = useState("");
  const [editingTape, setEditingTape] = useState(false);
  const [rates, setRates] = useState("");
  const [accounts, setAccounts] = useState<string[]>([]);
  const [capital, setCapital] = useState("");
  const [fees, setFees] = useState("1, 2, 3");
  const [slippage, setSlippage] = useState("0, 5");
  const [trainBars, setTrainBars] = useState(60);
  const [testBars, setTestBars] = useState(20);
  const [audit, setAudit] = useState(false);
  const [holdoutBars, setHoldoutBars] = useState(20);
  const [folds, setFolds] = useState(3);
  const [objective, setObjective] = useState("sharpe");
  const [training, setTraining] = useState("rolling");
  const [params, setParams] = useState<Record<string, string>>({});
  const [alphaIds, setAlphaIds] = useState("");
  const [caseId, setCaseId] = useState("");
  const [job, setJob] = useState<LabJob | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const generation = useRef(0);
  const parent = verifiedSource(job, catalog);
  const sourceRun = catalog.runs.find((run) => run.id === source);
  const reusable = job?.source_check?.status !== "unavailable" && job?.evidence_check?.status !== "unavailable";
  const busy = submitting || job?.status === "pending" || job?.status === "running";

  useEffect(() => {
    let active = true;
    const initial = generation.current;
    api.getResearchLabCatalog().then((data) => {
      if (!active) return;
      setCatalog(data);
      const query = new URLSearchParams(location.search);
      const allocations=query.get("allocations")?.split(",").map(Number);
      if(allocations && allocations.length>=2 && allocations.length<=11 && allocations.every(v=>v>0)&&Math.abs(allocations.reduce((a,b)=>a+b,0)-1)<1e-9){
        setFunding(JSON.stringify({allocations,fx_spread_bps:0,settlement_sessions:{}},null,2));setBase("USD");
      }
      const requested = query.get("run");
      const expected = query.get("report_sha256");
      const match = data.runs.find(run => run.has_prices && (requested === null ||
        (run.id === requested && (expected === null || expected === run.source_card_sha256))));
      setSource(match?.id ?? "");
      if (requested !== null && !match) setError(t("projects.changedEvidence"));
      setCaseId(data.cases.length === 1 ? data.cases[0].id : "");
      const saved = query.get("job");
      const pin = query.get("report_sha256");
      if (saved && generation.current === initial) api.getResearchLabJob(saved).then((value) => {
        if (!active || generation.current !== initial) return;
        if (pin !== null && (value.status !== "completed" || value.report_sha256 !== pin)) {
          setError(t("projects.changedEvidence"));
          return;
        }
        restoreJob(value);
        const sourcePin = value.input_hashes?.source_card_sha256 ?? value.request?.source_card_sha256;
        const verified = verifiedSource(value, data);
        if (verified) {
          setSource(verified.id);
        } else if (value.source_check?.status === "unavailable") {
          setSource("");
        } else if (sourcePin && !data.runs.some(row =>
          row.id === value.request?.run_dir && row.source_card_sha256 === sourcePin)) {
          setSource("");
          if (!value.source_check) setError(t("projects.changedEvidence"));
        }
      }).catch(() => { if (active && generation.current === initial) setError(t("connection.requestFailed")); });
    }).catch(() => { if (active) setError(t("connection.requestFailed")); });
    return () => { active = false; generation.current += 1; };
  }, []);

  function restoreJob(value: LabJob) {
    setJob(value); setAction(value.action);
    const saved = value.request;
    if (!saved) return;
    if (value.action === "execution") {
      const compact = JSON.stringify(saved);
      setTape(compact.length > inlineTapeLimit ? compact : JSON.stringify(saved, null, 2));
      setEditingTape(false);
    }
    if (typeof saved.run_dir === "string") setSource(saved.run_dir);
    if (Array.isArray(saved.case_ids) && typeof saved.case_ids[0] === "string") setCaseId(saved.case_ids[0]);
    if (Array.isArray(saved.alpha_ids)) setAlphaIds(saved.alpha_ids.join(", "));
    for (const [key, setter] of [["train_bars", setTrainBars], ["test_bars", setTestBars], ["holdout_bars", setHoldoutBars], ["max_folds", setFolds]] as const) {
      if (typeof saved[key] === "number") setter(saved[key]);
    }
    if (saved.objective === "sharpe" || saved.objective === "total_return") setObjective(saved.objective);
    if (saved.training === "rolling" || saved.training === "expanding") setTraining(saved.training);
    if (Array.isArray(saved.scenarios)) {
      const fx = saved.reporting as { base: string; rates: object; shared_cash?: object; accounts: Array<{run_id: string; report_sha256: string}> } | undefined;
      setFunding(fx?.shared_cash ? JSON.stringify(fx.shared_cash) : "");
      setBase(fx?.base ?? "");
      setRates(fx ? JSON.stringify(fx.rates) : "");
      setAccounts(fx?.accounts.map(a => a.run_id + "/" + a.report_sha256) ?? []);
      setFees([...new Set(saved.scenarios.map((row: { fee_multiplier: number }) => row.fee_multiplier))].join(", "));
      // An omitted size means the source capital. Recover its measured value
      // alongside explicit sizes when reopening a completed scenario grid.
      const measured = value.result?.kind === "cost_sensitivity" ? value.result.rows : [];
      const amounts = saved.scenarios.map((row: { initial_cash?: number }, i: number) =>
        row.initial_cash ?? measured[i]?.initial_cash);
      setCapital([...new Set(amounts.filter(Boolean))].join(", "));
      setSlippage([...new Set(saved.scenarios.map((row: { extra_slippage_bps: number }) => row.extra_slippage_bps))].join(", "));
    }
  }

  useEffect(() => {
    const values = Object.fromEntries(Object.entries(sourceRun?.parameters ?? {}).map(([name, value]) => [name, JSON.stringify(value)]));
    const saved = job?.request;
    if (saved?.run_dir === sourceRun?.id && Array.isArray(saved?.candidates)) {
      const candidates = saved.candidates as Array<{ parameters: Record<string, unknown> }>;
      for (const key of new Set(candidates.flatMap((candidate) => Object.keys(candidate.parameters)))) {
        values[key] = [...new Set(candidates.map((candidate) => JSON.stringify(candidate.parameters[key] ?? sourceRun?.parameters[key])))].join(", ");
      }
    }
    setParams(values);
  }, [sourceRun, job?.id]);

  useEffect(() => {
    if (!job || !["pending", "running"].includes(job.status)) return;
    let active = true;
    const id = job.id;
    let timer: number;
    const poll = async () => {
      try {
        const next = await api.getResearchLabJob(id);
        if (!active) return;
        setJob(next);
        setError(null);
        if (next.status !== "running" && next.status !== "pending") return;
      } catch {
        if (!active) return;
        setError(t("connection.requestFailed"));
      }
      timer = window.setTimeout(poll, document.hidden ? 10000 : 1000);
    };
    timer = window.setTimeout(poll, 1000);
    return () => { active = false; clearTimeout(timer); };
  }, [job?.id, job?.status]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const current = ++generation.current;
    setSubmitting(true); setError(null); setJob(null);
    try {
      let request: Record<string, unknown>;
      if (action === "cost_sensitivity") {
        const multipliers = choices(fees, t("researchLab.invalidChoices")), bps = choices(slippage, t("researchLab.invalidChoices"));
        if (![...multipliers, ...bps].every((value) => typeof value === "number" && Number.isFinite(value))) throw new Error(t("researchLab.invalidValues"));
        const sizes = sourceRun?.daily_cash && capital.trim() ? choices(capital, t("researchLab.invalidChoices")) : [undefined];
        if (sizes.some(v => v !== undefined && (typeof v !== "number" || !(v > 0)))) throw new Error(t("researchLab.invalidValues"));
        request = { run_dir: source, scenarios: sizes.flatMap(size => multipliers.flatMap((fee) => bps.map((bp) => ({
          name: `${fee}× / ${bp} bp` + (size ? " / " + size : ""), fee_multiplier: fee, extra_slippage_bps: bp,
          ...(size ? { initial_cash: size } : {}),
        })))) };
        if (base && sourceRun?.daily_cash) {
          request.reporting = {
            base, rates: JSON.parse(rates || "{}"),
            shared_cash: funding.trim() ? JSON.parse(funding) : undefined,
            accounts: accounts.map(ref => {
              const [run_id, report_sha256] = ref.split("/");
              return { run_id, report_sha256 };
            }),
          };
        }
      } else if (action === "walk_forward") {
        let grid: Array<Record<string, unknown>> = [{}];
        for (const [name, text] of Object.entries(params)) {
          grid = grid.flatMap((base) => choices(text, t("researchLab.invalidChoices")).map((value) => ({ ...base, [name]: value })));
          if (grid.length > 12) throw new Error(t("researchLab.tooManyCandidates"));
        }
        request = { run_dir: source, candidates: grid.map((parameters, i) => ({ name: `candidate-${i + 1}`, parameters })),
          ...(audit ? { history_audit: true } : {}), train_bars: trainBars, test_bars: testBars, holdout_bars: holdoutBars, max_folds: folds, objective, training };
      } else if (action === "execution") {
        request = JSON.parse(tape, (key, value) => {
          if (["expiration", "at", "decided_at", "cancel_at", "sent_at", "arrived_at", "cancelled_at"].includes(key) && typeof value === "number") {
            throw new Error(t("alphaRun.tape"));
          }
          return value;
        });
      } else if (action === "factor_audit") {
        request = { alpha_ids: alphaIds.trim() ? alphaIds.split(/[,\s]+/).filter(Boolean) : null };
      } else request = { run_dir: source, case_ids: caseId ? [caseId] : null };
      if (action !== "execution" && request.run_dir && sourceRun?.source_card_sha256) {
        request.source_card_sha256 = sourceRun.source_card_sha256;
      }
      const next = await api.startResearchLabJob(action, request);
      if (generation.current !== current) return;
      setJob(next);
      history.replaceState(null, "", `?job=${encodeURIComponent(next.id)}`);
    } catch (err) { if (generation.current === current) setError(err instanceof Error ? err.message : t("researchLab.failed")); }
    finally { if (generation.current === current) setSubmitting(false); }
  }

  async function download() {
    if (!job?.result) return;
    try {
      const blob = job.report_sha256
        ? await api.downloadResearchLabReport(job.id, job.report_sha256)
        : new Blob([JSON.stringify(job.result, null, 2)], { type: "application/json" });
      downloadBlob(blob, `research-${job.id}.json`, 1000);
      setError(null);
    } catch {
      setError(t("projects.changedEvidence"));
    }
  }

  async function downloadAccounts(scenario: number) {
    if (!job?.report_sha256) return;
    try {
      const blob = await api.downloadResearchLabAccounts(job.id, job.report_sha256, scenario);
      downloadBlob(blob, `research-${job.id}-accounts-${scenario}.csv`, 1000);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("researchLab.failed"));
    }
  }

  async function downloadOosEquity() {
    if (!job || job.action !== "walk_forward") return;
    try {
      const blob = await api.downloadResearchLabOosEquity(job.id, job.report_sha256);
      downloadBlob(blob, `research-${job.id}-oos-equity.csv`, 1000);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("researchLab.failed"));
    }
  }

  async function downloadFoldSummary() {
    if (!job || job.action !== "walk_forward") return;
    const id = job.id;
    try {
      const blob = await api.downloadResearchLabFoldSummary(id, job.report_sha256);
      downloadBlob(blob, `research-${id}-folds.csv`, 1000);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("researchLab.failed"));
    }
  }

  return <div className={deskPage}><EventPanel/>
    <header className="border-b pb-6"><h1 className="flex items-center gap-3 text-2xl font-semibold"><FlaskConical className="h-6 w-6 text-primary" />{t("researchLab.title")}</h1><p className="mt-2 max-w-3xl text-sm text-muted-foreground">{t("researchLab.subtitle")}</p></header>
    <div role="tablist" aria-label={t("researchLab.title")} className="flex flex-wrap gap-2">{(["cost_sensitivity", "walk_forward", "execution", "factor_audit", "replay"] as const).map((name) =>
      <button key={name} role="tab" aria-selected={action === name} disabled={busy} onClick={() => { generation.current += 1; setAction(name); history.replaceState(null, "", location.pathname); if ((name === "replay" && !sourceRun?.has_trace) || (name !== "replay" && !sourceRun?.has_prices)) setSource(catalog.runs.find((run) => name === "replay" ? run.has_trace : run.has_prices)?.id ?? ""); setJob(null); setError(null); }} className={`rounded-full border px-4 py-2 text-sm ${action === name ? "border-primary/40 bg-primary/10 text-primary" : "text-muted-foreground"}`}>{t(`researchLab.${name}`)}</button>)}</div>
    <form onSubmit={(event) => void submit(event)} className="space-y-4 rounded-xl border bg-card p-5">
      <fieldset disabled={busy} className="space-y-4 disabled:opacity-70">
        {action !== "factor_audit" && action !== "execution" && <label className="block text-sm">{t("researchLab.sourceRun")}<select required className={`${field} mt-1`} value={source} onChange={(event) => { setSource(event.target.value); setAccounts([]); if(!new URLSearchParams(location.search).has("allocations")) { setFunding(""); setBase(""); } setCapital(""); }}><option value="">{t("researchLab.chooseRun")}</option>{catalog.runs.filter((run) => action === "replay" ? run.has_trace : run.has_prices).map((run) => <option key={run.id} value={run.id}>{run.codes.length ? `${run.codes.join(", ")} · ${run.start_date} – ${run.end_date} · ` : ""}{run.id}</option>)}</select></label>}
        {action !== "factor_audit" && action !== "execution" && catalog.runs.length === 0 && <p className="text-sm text-muted-foreground">{t("researchLab.noRuns")} <Link className="text-primary underline" to="/">{t("layout.agent")}</Link></p>}
        {action === "cost_sensitivity" && <><div className="grid gap-4 sm:grid-cols-2"><label className="text-sm">{t("researchLab.feeLevels")}<input required className={`${field} mt-1`} value={fees} onChange={(event) => setFees(event.target.value)} /></label><label className="text-sm">{t("researchLab.slippageLevels")}<input required className={`${field} mt-1`} value={slippage} onChange={(event) => setSlippage(event.target.value)} /></label>{sourceRun?.daily_cash && <label className="text-sm sm:col-span-2">{t("alphaRun.sizes")}<input className={`${field} mt-1`} value={capital} placeholder="100000, 1000000" onChange={event => setCapital(event.target.value)} /></label>}</div>
          {sourceRun?.daily_cash && <details className="border-y py-3 text-sm" open={!!base || undefined}>
            <summary className="cursor-pointer text-primary">{t("alphaRun.combine")} / {t("alphaRun.pool")}</summary>
            <label className="mt-3 block">{t("alphaRun.base")}
              <select className={field} value={base} onChange={e => setBase(e.target.value)}>
                <option value="">—</option>{["USD","HKD","CNY"].map(c => <option key={c}>{c}</option>)}
              </select>
            </label>
            {base && <>
              <label className="mt-3 block">{t("alphaRun.accounts")}
                <select multiple value={accounts} className={field} onChange={e => setAccounts(Array.from(e.target.selectedOptions, opt => opt.value))}>
                  {catalog.runs.filter(r => r.daily_cash && r.id !== source && r.source_card_sha256).map(r =>
                    <option key={r.id} value={r.id + "/" + r.source_card_sha256}>{r.codes.join(", ")} · {r.id}</option>)}
                </select>
              </label>
              <label className="mt-3 block">{t("alphaRun.rates")}
                <textarea className={field + " font-mono"} rows={3} value={rates} onChange={e => setRates(e.target.value)}
                  placeholder={'{"2026-01-02":{"HKD":7.8,"CNY":7.0}}'} />
              </label>
              <label className="mt-3 block">{t("alphaRun.shared")}
                <textarea className={field + " font-mono"} rows={3} value={funding} onChange={e => setFunding(e.target.value)}
                  placeholder={'{"allocations":[0.5,0.5],"fx_spread_bps":5,"settlement_sessions":{"us":{"2024-04-01":2,"2024-05-28":1},"hk":{"2024-04-01":2}}}'} />
              </label>
              {accounts.length > 0 && funding.trim() && sourceRun.source_card_sha256 && <button
                type="button" className={downloadStyle + " mt-3"} onClick={() => {
                  try {
                    const reporting = { base, rates: JSON.parse(rates || "{}"), shared_cash: JSON.parse(funding),
                      accounts: accounts.map(value => {
                        const [run_id, report_sha256] = value.split("/");
                        return { run_id, report_sha256 };
                      }) };
                    setTape(JSON.stringify({ paper_id: "paper-" + crypto.randomUUID(), through: sourceRun.end_date,
                      run_dir: source, source_card_sha256: sourceRun.source_card_sha256, reporting, fetch_fx: !rates.trim() }, null, 2));
                    generation.current += 1;
                    history.replaceState(null, "", location.pathname);
                    setAction("execution"); setJob(null); setError(null);
                  } catch { setError(t("researchLab.invalidValues")); }
                }}>{t("alphaRun.preparePaper")}</button>}
            </>}
          </details>}<p className="text-xs leading-relaxed text-muted-foreground">{t(sourceRun?.daily_cash ? "alphaRun.hint" : "researchLab.costHint")}</p></>}
        {action === "walk_forward" && <><label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={audit} onChange={e=>setAudit(e.target.checked)}/>{t("casebook.audit")}</label><div className="grid gap-4 sm:grid-cols-4">{([["trainBars", trainBars, setTrainBars, 5], ["testBars", testBars, setTestBars, 2], ["holdoutBars", holdoutBars, setHoldoutBars, 0], ["folds", folds, setFolds, 1]] as const).map(([label, value, setter, min]) => <label key={label} className="text-sm">{t(`researchLab.${label}`)}<input type="number" required min={min} className={`${field} mt-1`} value={value} onChange={(event) => setter(Number(event.target.value))} /></label>)}</div><div className="grid gap-4 sm:grid-cols-2"><label className="text-sm">{t("researchLab.objective")}<select className={`${field} mt-1`} value={objective} onChange={(event) => setObjective(event.target.value)}><option value="sharpe">{t("researchLab.sharpeObjective")}</option><option value="total_return">{t("researchLab.returnObjective")}</option></select></label><label className="text-sm">{t("researchLab.training")}<select className={`${field} mt-1`} value={training} onChange={(event) => setTraining(event.target.value)}><option value="rolling">{t("researchLab.rolling")}</option><option value="expanding">{t("researchLab.expanding")}</option></select></label></div><div className="grid gap-4 sm:grid-cols-2">{Object.entries(params).map(([name, text]) => <label key={name} className="text-sm">{name} · {t("researchLab.parameterChoices")}<input className={`${field} mt-1`} required value={text} onChange={(event) => setParams((current) => ({ ...current, [name]: event.target.value }))} /></label>)}</div><p className="text-xs leading-relaxed text-muted-foreground">{t(sourceRun?.daily_cash ? "alphaRun.cashOos" : "researchLab.oosHint")} {Object.keys(params).length === 0 && t("researchLab.noParameters")}</p></>}
        {action === "execution" && <div className="block text-sm"><label htmlFor="execution-tape">{t("alphaRun.tape")}</label>
          <span className="mt-1 block text-xs text-muted-foreground">{t("alphaRun.advance")}</span>
          <input type="file" accept=".json,application/json" className="my-3 block max-w-full text-xs"
            onChange={async e => { const file = e.target.files?.[0]; if (file) { setTape(await file.text()); setEditingTape(false); } }} />
          {tape.length > inlineTapeLimit && <button type="button" className={downloadStyle}
            aria-expanded={editingTape} onClick={() => setEditingTape(!editingTape)}>
            {t(editingTape ? "layout.collapse" : "layout.expand")} · JSON
          </button>}
          {(editingTape || tape.length <= inlineTapeLimit) && <textarea id="execution-tape" required rows={9} className={field + " font-mono text-xs"} value={tape} onChange={e => { setEditingTape(true); setTape(e.target.value); }}
            placeholder={'{"symbol":"XYZ","kind":"equity","tick":0.01,"initial_cash":10000,"fee_per_unit":0.01,"observations":[{"at":"1733153400000000000","decided_at":"1733153340000000000","target":20,"open":95,"prior_volume":3500}]}'} />}
        </div>}
        {action === "factor_audit" && <><label className="block text-sm">{t("researchLab.alphaIds")}<input className={`${field} mt-1`} value={alphaIds} onChange={(event) => setAlphaIds(event.target.value)} placeholder="gtja191_149, alpha101_001" /></label><p className="text-xs text-muted-foreground">{t("researchLab.auditHint")}</p></>}
        {action === "replay" && <>
          <label className="block text-sm">{t("researchLab.task")}
            <select className={`${field} mt-1`} required={catalog.cases.length > 0} value={caseId} onChange={(event) => setCaseId(event.target.value)}>
              <option value="">{t("compare.select")}</option>
              {catalog.cases.map(entry => <option key={entry.id} value={entry.id}>{entry.id}</option>)}
            </select>
          </label>
          {caseId && <p className="rounded-lg bg-muted/40 p-3 text-sm leading-relaxed">{catalog.cases.find(entry => entry.id === caseId)?.prompt}</p>}
          <p className="text-xs text-muted-foreground">{t("researchLab.replayHint")}</p>
        </>}
        <button type="submit" className="inline-flex items-center gap-2 rounded-lg bg-primary px-5 py-2.5 text-sm font-medium text-primary-foreground" disabled={busy || (action !== "factor_audit" && action !== "execution" && !source)}>{busy && <Loader2 className="h-4 w-4 animate-spin" />}{t(busy ? "researchLab.running" : "researchLab.start")}</button>
      </fieldset>
    </form>
    {(error || job?.error) && <p role="alert" className="rounded-lg border border-destructive/40 p-4 text-sm text-destructive">{error || job?.error}</p>}
    {busy && <p role="status" className="text-sm text-muted-foreground">{t("researchLab.running")} {job?.progress && `${job.progress.completed} / ${job.progress.total}`}</p>}
    {job?.result && <section className="space-y-4 rounded-xl border bg-card p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <h2 className="font-semibold">{t("researchLab.report")}</h2>
          {job.source_check && <p className="text-xs text-muted-foreground">
            {job.action === "factor_audit" ? t("researchLab.auditInputs") : job.action === "replay" && job.input_hashes?.replay_sha256
              ? t("researchLab.replayInputs") : t("researchLab.sourceRun")} · {job.source_check.status === "verified"
              ? t("projects.checkedFiles", { total: job.source_check.checked_files })
              : <span role="alert" className="text-warning">{t("projects.changedEvidence")}</span>}
          </p>}
          {job.action === "factor_audit" && !job.source_check && !job.input_hashes?.audit_sha256 &&
            <p className="text-xs text-muted-foreground">{t("researchLab.auditInputs")} · {t("projects.recheck.no_baseline")}</p>}
          {job.action === "replay" && !job.input_hashes?.replay_sha256 &&
            <p className="text-xs text-muted-foreground">{t("researchLab.replayInputs")} · {t("projects.recheck.no_baseline")}</p>}
          {job.evidence_check?.status === "unavailable"
            ? <p role="alert" className="text-sm text-warning">{t("projects.changedEvidence")}</p>
            : job.evidence_check && !((job.input_hashes?.replay_sha256 || job.action === "factor_audit") && job.source_check) && <p className="text-xs text-muted-foreground">
              {job.source_check && <>{t("researchLab.report")} · </>}
              {job.evidence_check.checked_files
                ? t("projects.checkedFiles", { total: job.evidence_check.checked_files })
                : t("projects.reportOnly")}
            </p>}
        </div>
        <div className="flex flex-wrap justify-end gap-2">
          {job.action === "walk_forward" && reusable && <>
            <button type="button" onClick={() => void downloadOosEquity()} className={downloadStyle}>
              <Download className="h-4 w-4" /> {t("researchLab.downloadOosCsv")}
            </button>
            <button type="button" onClick={() => void downloadFoldSummary()} className={downloadStyle}>
              <Download className="h-4 w-4" /> {t("researchLab.downloadFoldsCsv")}
            </button>
          </>}
          <button type="button" onClick={download} className={downloadStyle}>
            <Download className="h-4 w-4" /> {t("researchLab.download")}
          </button>
        </div>
      </div>
      {job.report_sha256 && <p dir="ltr" className="break-all font-mono text-xs text-muted-foreground">
        SHA-256 · {job.report_sha256}
      </p>}
      {parent && reusable ? (
        <Link className="block break-all text-sm underline"
          to={"/runs/" + encodeURIComponent(parent.id) + "?report_sha256=" + parent.source_card_sha256 +
            (parent.variant ? "&variant=" + encodeURIComponent(parent.variant) + "&version=" + encodeURIComponent(parent.version) : "")}>
          {t("layout.reports")} · {parent.id}{parent.variant ? " / " + parent.variant : ""} ↗
        </Link>
      ) : typeof job.request?.run_dir === "string" && (
        <p className="break-all text-xs text-muted-foreground">{t("researchLab.sourceRun")}: {job.request.run_dir}</p>
      )}
      <LinkedProjects studyId={job.id} allowLink={reusable} reportPin={job.report_sha256} />
      <LabReport key={job.id} result={job.result} historyObservations={job.history_observations} onAccounts={job.report_sha256 && job.source_check?.status === "verified"
        && job.evidence_check?.status === "verified" ? downloadAccounts : undefined} />
    </section>}
  </div>;
}

function SettlementDetails({ data }: { data: FundingBreakdown }) {
  const { t, i18n } = useTranslation();
  if (data.pending_sales_base == null && data.dividend_receivable_base == null) return null;
  const money = new Intl.NumberFormat(i18n.language, { style: "currency", currency: data.base, currencyDisplay: "code" });
  const rates = Object.entries(data.units_per_usd ?? {}).filter(([unit]) => unit !== "USD");
  return <div className="space-y-2 border-s-2 border-border ps-3 text-xs tabular-nums">
    <dl className="flex flex-wrap gap-x-6 gap-y-2">
      {data.pending_sales_base != null && <div>
        <dt className="text-muted-foreground">{t("alphaRun.pendingSales")}</dt>
        <dd><bdi>{money.format(data.pending_sales_base)}</bdi></dd>
      </div>}
      {data.dividend_receivable_base != null && <div>
        <dt className="text-muted-foreground">{t("paper.dividendOutstanding")}</dt>
        <dd><bdi>{money.format(data.dividend_receivable_base)}</bdi></dd>
      </div>}
    </dl>
    {!!data.undated_dividend_count && data.undated_dividend_base != null && <p className="text-warning">
      {t("alphaRun.undatedDividends")} ({data.undated_dividend_count}) · <bdi>{money.format(data.undated_dividend_base)}</bdi>
    </p>}
    {rates.length > 0 && data.quote_date && <p className="text-muted-foreground">
      {t("paper.fxDates")} <bdi>{data.quote_date}</bdi> · {t("alphaRun.unitsPerUsd")} ·{" "}
      <bdi dir="ltr">{rates.map(([unit, rate]) => unit + " " + rate).join(" · ")}</bdi>
    </p>}
  </div>;
}

function Capacity({ data }: { data: { status: string; first?: unknown } }) {
  const { t, i18n } = useTranslation();
  const first = data.first as Record<string, unknown> | undefined;
  const fmt = new Intl.NumberFormat(i18n.language);
  const title = data.status === "limited" && first?.reason === "volume_limit"
    ? t("casebook.volume_limit") : data.status === "clear" ? t("casebook.clear") : data.status;
  return <div className="max-w-80 whitespace-normal text-xs">
    {first && typeof first.requested === "number" && typeof first.filled === "number" && <>
      <p>{String(first.day)} · {String(first.symbol)}</p>
      <p>{t("casebook.capacityFills", { requested: fmt.format(first.requested), filled: fmt.format(first.filled),
        gap: fmt.format(first.requested - first.filled) })}</p>
    </>}
    <p className="text-muted-foreground">{t("casebook.capacityUnits")}</p>
    <Raw title={t("casebook.capacity") + " · " + title} value={data} />
  </div>;
}

function LabReport({ result, onAccounts, historyObservations }: {
  result: LabResult;
  onAccounts?: (scenario: number) => void;
  historyObservations?: Record<string, unknown>;
}) {
  const [fillPage, setFillPage] = useState(0);
  const { t } = useTranslation();
  const accountsButton = (scenario: number, name: string) => onAccounts && (
    <button type="button" className={downloadStyle} onClick={() => onAccounts(scenario)}
      aria-label={t("researchLab.downloadAccounts") + " · " + name}>
      <Download className="h-4 w-4" /> {t("researchLab.downloadAccounts")}
    </button>
  );
  if (result.kind === "shared_paper") return <div className="space-y-4 text-sm tabular-nums">
    <header className="flex flex-wrap items-baseline justify-between gap-2 border-b pb-3">
      <h3 className="break-all font-medium">{t("alphaRun.pool")} · {result.paper_id}</h3>
      <time className="text-xs text-muted-foreground">{result.cursor}</time>
      {accountsButton(1, result.paper_id)}
    </header>
    <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
      {([["equity",result.closing], ["settled",result.settled_cash], ["pending",result.unsettled], ["fxCost",result.fx_cost]] as const)
        .map(([name,val]) => <div key={name}><dt className="text-xs text-muted-foreground">{t(`alphaRun.${name}`)}</dt>
        <dd className="mt-1 font-medium">{val.toLocaleString(undefined,{style:"currency",currency:result.base,currencyDisplay:"code"})}</dd></div>)}
    </dl>
    <SettlementDetails data={result} />
    {result.pending.map(([due,unit,value],i) => <p key={i}>{t("alphaRun.pendingSales")} · {unit} {value} → {due}</p>)}
    <p>{t("alphaRun.position")} · {Object.entries(result.positions).map(([code,qty]) => code + " × " + qty).join(" · ") || "—"}</p>
  </div>;
  if (result.kind === "execution") return <div className="space-y-3 text-sm tabular-nums">
    <p>{result.engine} {result.version} · {t(result.feed === "depth" ? "alphaRun.depth" : "alphaRun.bar_open")} · <strong>{t((result.simulation_identical ?? result.identical) ? "alphaRun.verified" : "alphaRun.mismatch")}</strong> {result.differences.filter(k => !k.startsWith("broker.")).join(", ")}</p>
    {result.broker_check && <section className="space-y-1 border-t pt-3">
      <strong>{t("researchLab.brokerCheck")} · {t(result.broker_check.status === "partial" ? "researchLab.partialMatch" : result.broker_check.status === "matched" ? "researchLab.brokerMatch" : "researchLab.brokerDiff")}</strong>
      <p>{result.broker_check.checked.join(", ")}</p>
      {result.broker_check.unchecked.length > 0 && <p>{t("researchLab.unchecked")} · {result.broker_check.unchecked.join(", ")}</p>}
      {result.broker_check.status === "mismatch" && <pre className="overflow-auto text-xs">{JSON.stringify(result.broker_check.differences, null, 2)}</pre>}
    </section>}
    {Math.max(result.batch.fills.length, result.incremental.fills.length) > fillPageSize &&
      <div className="flex items-center gap-3">
        <button type="button" className={downloadStyle} disabled={!fillPage}
          onClick={() => setFillPage(fillPage - 1)}>{t("reports.previous")}</button>
        <span>{fillPage + 1} / {Math.ceil(Math.max(result.batch.fills.length, result.incremental.fills.length) / fillPageSize)}</span>
        <button type="button" className={downloadStyle}
          disabled={(fillPage + 1) * fillPageSize >= Math.max(result.batch.fills.length, result.incremental.fills.length)}
          onClick={() => setFillPage(fillPage + 1)}>{t("reports.next")}</button>
      </div>}
    <div className="grid gap-4 md:grid-cols-2">{(["batch","incremental"] as const).map(mode => {
      const journal = result[mode];
      return <section key={mode} className="min-w-0 border-t pt-3">
        <h3 className="font-medium">{t(`alphaRun.${mode}`)} · {journal.net_cash_flow !== undefined && t("alphaRun.flow") + " "}{Number(journal.net_cash_flow ?? journal.balance).toLocaleString(undefined, { minimumFractionDigits: 2 })} USD</h3>
        <p className="my-2 text-xs">{t("alphaRun.position")} {journal.positions
          ? Object.entries(journal.positions).map(([code, qty]) => code + " × " + qty).join(" · ")
          : journal.position} · {t("alphaRun.quantities")} {journal.fills.reduce((sum, f) => sum + Math.abs(f.quantity), 0)} / {journal.orders.reduce((sum, o) => sum + Math.abs(o.requested), 0)}</p>
        {journal.equity != null && <p>{t("alphaRun.equity")} {journal.equity} USD</p>}
        {journal.pending_sales?.map(r => <p key={r.currency + r.at}>
          {t("alphaRun.pendingSales")} · {r.amount} {r.currency} → {new Date(Number(BigInt(r.at) / 1000000n)).toISOString()}
        </p>)}
        {journal.receivables?.map(r => <p key={r.symbol + r.ex_date}>
          {t("paper.dividendOutstanding")} · {r.symbol} · {r.amount} {r.currency} · {r.ex_date} → {r.pay_date ?? "—"}
        </p>)}
        {journal.rolls?.map(leg => <p key={leg.outgoing}>{leg.outgoing} → {leg.incoming} × {leg.contracts}</p>)}
        {journal.settlement && <div className="my-3 border-s-2 border-primary/40 ps-3">
          <p>{t(`alphaRun.${journal.settlement.status}`)} · {t("alphaRun.equity")} {journal.settlement.equity} USD</p>
          {journal.settlement.legs.map(leg => <p key={leg.symbol}>{leg.symbol} · {leg.quantity} × {leg.price}</p>)}
        </div>}
        {journal.orders[0]?.ahead != null && <p>{t("alphaRun.ahead")} {journal.orders[0].ahead} · {t("alphaRun.cancelled")} {journal.orders[0].cancelled ?? 0}</p>}
        {journal.comparison && <div className="my-3 max-h-44 overflow-auto">
          <table className="w-full text-center text-xs"><thead><tr><th>{t("alphaRun.daily")}</th><th>{t("alphaRun.orders")}</th><th>{t("alphaRun.filled")}</th><th>{t("researchLab.pairedPrices")}</th><th>{t("alphaRun.fees")}</th></tr></thead>
          <tbody>{journal.comparison.map(r => <tr key={r.day} className={r.submitted === r.minute_requested && r.daily_fill === r.minute_fill
            && Number(r.daily_price) === Number(r.minute_price) && Number(r.daily_fee ?? 0) === Number(r.minute_fee ?? 0) ? "" : "text-destructive"}>
            <td>{r.day}</td><td>{r.submitted} / {r.minute_requested}</td><td>{r.daily_fill} / {r.minute_fill}</td>
            <td className="whitespace-nowrap px-2">
              {r.daily_price ?? "—"} / {r.minute_price ?? "—"}
              {r.price_difference && <div>Δ {r.price_difference.fill_change} USD</div>}
            </td>
            <td>{r.daily_fee ?? "—"} / {r.minute_fee ?? "—"}</td>
          </tr>)}</tbody></table></div>}
        <div className="max-h-60 overflow-auto"><table className="w-full text-xs"><thead><tr><th>UTC</th><th>Δ</th><th>{Array.from(new Set(journal.fills.map(f => f.currency ?? "USD"))).join(" / ") || "USD"}</th><th>{t("alphaRun.fees")}</th></tr></thead>
        <tbody>{journal.fills.slice(fillPage * fillPageSize, (fillPage + 1) * fillPageSize).map((f, i) => <tr key={i} className="border-t text-center"><td className="whitespace-nowrap py-2 font-mono text-[11px]" title={f.at}>{f.venue && f.venue + " · "}{f.symbol && f.symbol + " · "}{new Date(Number(BigInt(f.at) / 1000000n)).toISOString().slice(0, -1) + f.at.slice(-6) + "Z"}</td><td>{f.quantity}</td><td>{f.price} {f.currency}</td><td>{f.fee} {f.currency}</td></tr>)}</tbody></table></div>
      </section>;
    })}</div>
  </div>;
  if (result.kind === "cost_sensitivity") return <><div className="overflow-x-auto"><table className="w-full text-start text-sm [&_th]:whitespace-nowrap [&_th]:px-2"><thead><tr>{(["scenario", "feeLevels", "slippageLevels", "return", "drawdown", "sharpe"] as const).map((key) => <th key={key} className="border-b p-2 text-start font-medium">{t(`researchLab.${key}`)}</th>)}{result.rows.some(row => row.execution) && <><th>{t("alphaRun.filled")}</th><th>{t("alphaRun.fees")}</th><th>{t("alphaRun.slip")}</th></>}</tr></thead><tbody>{result.rows.map((row) => <tr key={row.name}><td className="p-2">{row.name}
      {row.initial_cash != null && <p className="whitespace-nowrap text-xs tabular-nums">
        {t("alphaRun.cash")} {row.initial_cash.toLocaleString()} {row.execution?.currency}
      </p>}
      {row.final_value != null && <p className="whitespace-nowrap text-xs tabular-nums">
        {t("portfolio.attribution.closing")} {row.final_value.toLocaleString(undefined,{maximumFractionDigits:2})} {row.execution?.currency}
      </p>}
      {row.capacity && <Capacity data={row.capacity}/>} {row.replay && <p className={row.replay.identical ? "text-xs text-muted-foreground" : "text-xs text-destructive"}>
        {t(row.replay.identical ? "alphaRun.verified" : "alphaRun.mismatch")} {row.replay.changed.join(", ")}
      </p>}</td><td className="p-2">{row.fee_multiplier}×</td><td className="p-2">{row.extra_slippage_bps}</td><td className="p-2">{percent(row.total_return)}</td><td className="p-2">{percent(row.max_drawdown)}</td><td className="p-2">{number(row.sharpe)}</td>{row.execution && <><td>{percent(row.execution.fill_ratio)}</td><td>{number(row.execution.fees)}</td><td>{number(row.execution.slippage)}</td></>}</tr>)}</tbody></table></div>{result.rows.map(({ name, consolidated: c }, index) => c && <div key={name} className="mt-3 border-t pt-2 text-sm tabular-nums">
    <div className="flex flex-wrap items-center justify-between gap-2"><strong>{t(c.mode === "shared_cash" ? "alphaRun.pool" : "alphaRun.combine")} · {name}</strong>
      {accountsButton(index + 1, name)}</div>
    <p>{c.start} – {c.end} · {percent(c.total_return)}</p>
    {c.mode === "shared_cash" ? <p>{t("alphaRun.settled")} {number(c.settled_cash!)} {c.base} · {t("alphaRun.pending")} {number(c.unsettled!)} {c.base} · {t("alphaRun.fxCost")} {number(c.fx_cost!)} {c.base}</p>
      : <p>{t("alphaRun.localPnl")} {number(c.local_pnl!)} {c.base} · {t("alphaRun.fxPnl")} {number(c.fx_pnl!)} {c.base}</p>}
    {c.mode === "shared_cash" && <SettlementDetails data={c} />}
  </div>)}<p className="text-xs text-muted-foreground">{t("researchLab.breakEvenHint")} {result.break_even_brackets.length ? result.break_even_brackets.map((row) => `${row.fee_multiplier_interval.join("–")}× / ${row.extra_slippage_bps} bp${row.initial_cash ? " / " + row.initial_cash : ""}`).join("; ") : t("researchLab.notBracketed")}</p></>;
  if (result.kind === "walk_forward") return <>{(historyObservations ?? result.history_audit) && <HistoryAudit value={historyObservations ?? result.history_audit}/>}<p className="text-lg font-semibold">{t("researchLab.oosReturn")}: {percent(result.oos_total_return)}</p>{result.holdout && <p>{t("researchLab.holdoutReturn")}: {percent(result.holdout.total_return)}</p>}<div className="overflow-x-auto"><table className="w-full text-sm"><thead><tr>{(["folds", "selected", "testPeriod", "return", "drawdown"] as const).map((key) => <th key={key} className="border-b p-2 text-start">{t(`researchLab.${key}`)}</th>)}</tr></thead><tbody>{result.folds.map((fold) => <tr key={fold.fold}><td className="p-2">{fold.fold}</td><td className="p-2">{JSON.stringify(fold.parameters)}</td><td className="p-2">{fold.test_start.slice(0, 10)} – {fold.test_end.slice(0, 10)}</td><td className="p-2">{percent(fold.test.metrics.total_return)}</td><td className="p-2">{percent(fold.test.metrics.max_drawdown)}</td></tr>)}</tbody></table></div><p className="text-xs text-muted-foreground">{t(result.position_policy === "flat_at_each_fold_marked_at_close_without_liquidation" ? "alphaRun.cashOos" : "researchLab.oosHint")}</p></>;
  if (result.kind === "factor_audit") return <><p>{t("researchLab.checked")}: {result.count} · {t("researchLab.findings")}: {result.finding_count}</p><div className="max-h-[36rem] overflow-auto"><table className="w-full text-sm"><thead><tr>{(["factor", "minimumBars", "policy", "status"] as const).map((key) => <th key={key} className="border-b p-2 text-start">{t(`researchLab.${key}`)}</th>)}</tr></thead><tbody>{result.rows.map((row) => <tr key={row.id}><td className="p-2"><Link className="text-primary underline" to={`/alpha-zoo/${row.id}`}>{row.id}</Link></td><td className="p-2">{row.minimum_bars}</td><td className="p-2">{t(`researchLab.policy_${row.policy}`)}</td><td className="p-2">{t(row.valid ? "researchLab.passed" : "researchLab.failed")}{row.findings?.length ? <p className="mt-1 max-w-md text-xs text-muted-foreground">{row.findings.join("; ")}</p> : null}</td></tr>)}</tbody></table></div><p className="text-xs text-muted-foreground">{t("researchLab.auditHint")}</p></>;
  return <><p className="font-semibold">{t(`researchLab.${result.evaluation_status}`)}</p><p>{t("researchLab.coverage")}: {percent(result.summary.evaluation_coverage)}</p>{result.reports.map((report) => <details key={report.case_id} className="rounded-lg border p-3"><summary className="cursor-pointer text-sm">{report.case_id}</summary><ul className="mt-3 space-y-2 text-xs">{report.verdicts.map((verdict, index) => <li key={index} className="border-t pt-2"><span className="font-medium">{verdict.status}</span> · {verdict.code}{verdict.detail && <p className="mt-1 text-muted-foreground">{verdict.detail}</p>}</li>)}</ul></details>)}</>;
}
