import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { MAX_ISO_DATE } from "@/lib/dateInput";
import { useNavigate } from "react-router";
import { ArrowRight, Loader2 } from "lucide-react";
import { api, type AlphaPortfolio } from "@/lib/api";

const input = "block mt-1 w-full min-w-0 rounded-md border bg-background px-2.5 py-2 text-sm text-foreground tabular-nums";
const split = (raw: string) => raw.trim().split(/[\s,，]+/).filter(Boolean);

export function AlphaStrategyBuilder({ ids }: { ids: string[] }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [method, setMethod] = useState("equal");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [hk, setHk] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = new FormData(event.currentTarget);
    const value = (key: string) => String(form.get(key) ?? "").trim();
    const codes = split(value("codes"));
    setBusy(true);
    setError("");
    try {
      const result = await api.createAlphaStrategy({
        alpha_ids: ids, codes, method,
        fees: JSON.parse(value("fees") || "{}"),
        membership: JSON.parse(value("membership") || "[]"),
        actions: JSON.parse(value("actions") || "[]"),
        weights: method === "explicit" ? Object.fromEntries(ids.map(id => [id, Number(value(id))])) : undefined,
        window: Number(value("window") || 20), top_n: Number(value("top_n")),
        start_date: value("start"), end_date: value("end"), initial_cash: Number(value("cash")),
        rebalance: value("cadence"), slippage_bps: Number(value("slip")),
        adv_window: Number(value("adv")), max_participation: Number(value("cap")) / 100,
        impact_coefficient: Number(value("impact")), source: value("source"),
        etfs: split(value("etfs").toUpperCase()),
        hk_lot_sizes: hk ? Object.fromEntries(split(value("lots")).map(pair => {
          const [code, size] = pair.toUpperCase().split("=");
          return [code, Number(size)];
        })) : undefined,
      });
      navigate(`/runs/${encodeURIComponent(result.run_id)}?report_sha256=${result.report_sha256}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return <details className="border-y border-primary/30 py-3">
    <summary className="cursor-pointer text-sm font-semibold text-primary">
      {t("alphaRun.build")} <span className="ms-2 font-mono text-xs font-normal text-muted-foreground break-words">{ids.join(" · ")}</span>
    </summary>
    <form onSubmit={submit} className="pt-4">
      <fieldset disabled={busy} className="grid grid-cols-2 gap-3 text-xs text-muted-foreground sm:grid-cols-4 lg:grid-cols-6">
        <label className="col-span-2">{t("alphaRun.symbols")}<input className={input} name="codes" required placeholder="AAPL.US, MSFT.US, NVDA.US" onChange={e => setHk(/\.HK\b/i.test(e.target.value))} /></label>
        <label>{t("alphaRun.start")}<input className={input} name="start" type="date" max={MAX_ISO_DATE} required /></label>
        <label>{t("alphaRun.end")}<input className={input} name="end" type="date" max={MAX_ISO_DATE} required /></label>
        <label>{t("alphaRun.cash")}<input className={input} name="cash" type="number" min="1" required defaultValue="100000" /></label>
        <label>{t("alphaRun.source")}<select name="source" className={input}><option value="auto">{t("alphaRun.auto")}</option><option value="paper_raw">{t("alphaRun.native")} · US / HK</option><option value="local">{t("alphaRun.local")}</option></select></label>
        <label>{t("alphaRun.method")}<select className={input} value={method} onChange={e => setMethod(e.target.value)}>
          <option value="equal">{t("alphaRun.equal")}</option><option value="explicit">{t("alphaRun.manual")}</option><option value="ic">IC</option><option value="icir">ICIR</option>
        </select></label>
        <label>{t("alphaRun.count")}<input className={input} name="top_n" type="number" min="1" required defaultValue="1" /></label>
        <label>{t("alphaRun.rebalance")}<select className={input} name="cadence" defaultValue="monthly">{(["daily","weekly","monthly"] as const).map(key => <option key={key} value={key}>{t(`alphaRun.${key}`)}</option>)}</select></label>
        <label>{t("alphaRun.slip")} (bp)<input className={input} name="slip" type="number" min="0" max="9999" step="any" required defaultValue="5" /></label>
        <label>{t("alphaRun.cap")} (%)<input className={input} name="cap" type="number" min="0.001" max="100" step="any" required defaultValue="5" /></label>
        <label>{t("alphaRun.adv")}<input className={input} name="adv" type="number" min="1" max="252" required defaultValue="20" /></label>
        <label>{t("alphaRun.impact")}<input className={input} name="impact" type="number" min="0" max="1" step="any" required defaultValue="0" /></label>
        <label className="col-span-2">{t("alphaRun.fees")} (JSON)
          <input className={input} name="fees" placeholder={'{"commission_per_share":0.005,"commission_min":1}'} />
        </label>
        <label>ETF<input className={input} name="etfs" placeholder="SPY.US" /></label>
        {hk && <label className="col-span-2">{t("alphaRun.lots")}<input className={input} name="lots" placeholder="00700.HK=100" required /></label>}
        {method === "explicit" && ids.map(id => <label className="col-span-2" key={id}>{id}<input className={input} name={id} type="number" step="any" required defaultValue="1" /></label>)}
        {(method === "ic" || method === "icir") && <label>{t("alphaRun.window")}<input className={input} name="window" type="number" min="2" required defaultValue="20" /></label>}
        <details className="col-span-full">
          <summary className="cursor-pointer text-foreground">{t("alphaRun.history")}</summary>
          <div className="mt-2 grid gap-3 md:grid-cols-2">
            <label>{t("alphaRun.membership")}
              <textarea name="membership" className={input + " font-mono text-xs"} rows={3}
                placeholder={'[{"known_on":"2024-03-28","day":"2024-04-01","members":["AAPL.US","MSFT.US"]}]'} />
            </label>
            <label>{t("alphaRun.events")}
              <textarea name="actions" className={input + " font-mono text-xs"} rows={3}
                placeholder={'[{"symbol":"NVDA.US","day":"2024-06-10","ratio":10,"cash":0}]'} />
            </label>
          </div>
        </details>
      </fieldset>
      <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-xl text-xs leading-relaxed text-muted-foreground">{t("alphaRun.hint")}</p>
        <button type="submit" disabled={busy} className="inline-flex items-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-60">
          {busy ? <Loader2 className="size-4 animate-spin" /> : <ArrowRight className="size-4" />}{t(busy ? "researchLab.running" : "alphaRun.submit")}
        </button>
      </div>
      {error && <p role="alert" className="mt-2 text-sm text-destructive">{error}</p>}
    </form>
  </details>;
}

export function AlphaExecution({ portfolio, onStudy }: { portfolio: AlphaPortfolio; onStudy: () => void }) {
  const { t } = useTranslation();
  const e = portfolio.execution;
  if (!Array.isArray(portfolio.ids) || !e?.policy) return null;
  const amount = (n: number) => Number(n).toLocaleString(undefined, { maximumFractionDigits: 2 }) + " " + e.currency;
  return <section className="border-y py-3 text-sm">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <span className="font-mono text-xs break-all">{portfolio.ids.join(" · ")}</span>
      <button className="font-medium text-primary hover:underline" onClick={onStudy}>{t("researchLab.title")} →</button>
    </div>
    <dl className="mt-3 flex flex-wrap gap-x-8 gap-y-2 tabular-nums">
      {[[t("alphaRun.filled"), e.fill_ratio == null ? "—" : (100 * e.fill_ratio).toFixed(1) + "%"],
        [t("alphaRun.fees"), amount(e.fees)], [t("alphaRun.slip"), amount(e.slippage)],
        [t("alphaRun.cap"), Number((100 * e.policy.max_participation).toFixed(4)) + "%"]].map(([title, value]) =>
        <div key={title}><dt className="text-xs text-muted-foreground">{title}</dt><dd>{value}</dd></div>)}
    </dl>
    <p className="mt-2 text-xs text-muted-foreground">{t("alphaRun.mark")}</p>
  </section>;
}
