import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { MAX_ISO_DATE } from "@/lib/dateInput";
import { paperApi } from "@/lib/api";

const currency = { cn_a: "CNY", us: "USD", hk: "HKD" };
const input = "mt-1 block w-full rounded-lg border border-border bg-background px-3 py-2";
const submit = "rounded-lg bg-primary px-4 py-2 font-medium text-primary-foreground disabled:opacity-50";
const empty = '{"cash": 100000, "positions": []}';

export function PaperSnapshot({ onCreated }: { onCreated: (id: string) => void }) {
  const { t } = useTranslation();
  const [market, setMarket] = useState<keyof typeof currency>("cn_a");
  const [interval, setInterval] = useState("1D");
  const [mode, setMode] = useState("simulate");
  const [snapshot, setSnapshot] = useState(empty);
  const [label, setLabel] = useState("");
  const [automatic, setAutomatic] = useState(false);
  const [day, setDay] = useState("");
  const [orders, setOrders] = useState("[]");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<Awaited<ReturnType<typeof paperApi.write>>>();
  const [audit, setAudit] = useState<unknown>();
  const creation = useRef({ key: "", id: "" });
  const create = mode === "create";
  const clear = (keepResult = false) => {
    setError("");
    setAudit(undefined);
    if (!keepResult) setResult(undefined);
  };

  async function run(check = false) {
    if (busy) return;
    setBusy(true);
    clear(check);
    try {
      const state = JSON.parse(snapshot);
      if (check) {
        setAudit(await paperApi.write({ action: "reconcile", account_state: state, result }));
      } else if (create) {
        const body = { action: "create", label, base_currency: currency[market], interval, snapshot: state, automatic };
        const key = JSON.stringify(body);
        if (key !== creation.current.key) creation.current = { key, id: crypto.randomUUID() };
        const account = await paperApi.write({ ...body, request_id: creation.current.id });
        if (account.id) {
          onCreated(account.id);
          setLabel("");
          setSnapshot(empty);
          setResult({ id: account.id });
        }
      } else {
        const simulation = {
          market, interval: interval.toLowerCase(), account_state: state,
          from_date: day, to_date: day, orders: JSON.parse(orders),
          ...(interval === "5m" ? { fill_model: "volume_share" } : {}),
        };
        setResult(await paperApi.write({ action: "simulate", simulation }));
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="rounded-xl border border-border bg-muted/20 px-4 py-3">
      <summary className="cursor-pointer font-medium">{t("paper.snapshot")}</summary>
      <form onSubmit={e => { e.preventDefault(); void run(); }} onChange={() => clear()}>
        <fieldset disabled={busy} className="mt-4 grid min-w-0 gap-4 sm:grid-cols-2">
          <div className="flex flex-wrap gap-2 sm:col-span-2">
            {["simulate","create"].map(value => (
              <button key={value} type="button" aria-pressed={value === mode}
                className="rounded-full border border-border px-3 py-1.5 aria-pressed:border-primary aria-pressed:text-primary"
                onClick={() => { clear(); setMode(value); }}>
                {value === "simulate" ? t("paper.previewOnly") : t("paper.newAccount")}
              </button>
            ))}
          </div>
          <label>{t("paper.market")}
            <select className={input} value={market} onChange={e => {
              setMarket(e.target.value as keyof typeof currency);
              setInterval("1D");
            }}>
              {(["cn_a","hk","us"] as const).map(m => <option key={m} value={m}>{t(`paper.${m}`)}</option>)}
            </select>
          </label>
          <label>{t("paper.matchInterval")}
            <select className={input} value={interval} onChange={e => setInterval(e.target.value)}>
              <option>1D</option>
              {market === "cn_a" && <option>5m</option>}
            </select>
          </label>
          {interval === "5m" && <p className="text-xs text-muted-foreground sm:col-span-2">{t("paper.minuteNote")}</p>}
          <label className="min-w-0 sm:col-span-2">{t("paper.cash")} · {t("paper.initialPositions")} (JSON)
            <textarea className={input+" font-mono text-xs"} dir="ltr" rows={3} required value={snapshot}
              onChange={e => setSnapshot(e.target.value)} spellCheck={false}/>
            <code dir="ltr" className="break-all text-xs text-muted-foreground">{JSON.stringify({symbol: market === "cn_a" ? "600000.SH" : market === "hk" ? "00700.HK" : "AAPL.US", qty:100, avg_cost:10})}</code>
          </label>
          {create ? <>
            <label>{t("paper.label")}<input required className={input} value={label} onChange={e => setLabel(e.target.value)}/></label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={automatic} onChange={e => setAutomatic(e.target.checked)}/>{t("paper.daily")}</label>
          </> : <>
            <label>{t("paper.date")}<input className={input} required type="date" max={MAX_ISO_DATE} value={day} onChange={e => setDay(e.target.value)}/></label>
            <label>{t("paper.orders")} (JSON)
              <textarea className={input+" font-mono text-xs"} dir="ltr" required value={orders} onChange={e => setOrders(e.target.value)} />
              <code dir="ltr" className="break-all text-xs text-muted-foreground">{JSON.stringify([{symbol:market==="cn_a"?"600000.SH":market==="hk"?"00700.HK":"AAPL.US", side:"buy", qty:100}])}</code>
            </label>
          </>}
          <div className="flex flex-wrap gap-2 sm:col-span-2">
            <button type="submit" className={submit}>{busy ? t("paper.working") : create ? t("paper.create") : t("paper.previewOnly")}</button>
            {!create && result && result.status !== "error" && <button type="button" className="rounded-lg border border-border px-4" onClick={() => void run(true)}>{t("paper.audit")}</button>}
          </div>
        </fieldset>
      </form>
      {error && <p role="alert" className="mt-3 text-destructive">{error}</p>}
      {result && <div aria-live="polite" className="mt-3">
        {create ? <p>{t("paper.saved")} {result.id}</p> : <pre dir="ltr" className="max-h-80 overflow-auto rounded-lg bg-background p-3 text-xs">{JSON.stringify(audit ? {audit, result} : result, null, 2)}</pre>}
      </div>}
    </details>
  );
}
