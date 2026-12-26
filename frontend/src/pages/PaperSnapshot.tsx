import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { paperApi } from "@/lib/api";

const currency = { cn_a: "CNY", us: "USD", hk: "HKD" };
const input = "mt-1 block w-full rounded-lg border border-border bg-background px-3 py-2";
const submit = "rounded-lg bg-primary px-4 py-2 font-medium text-primary-foreground disabled:opacity-50";
const empty = '{"cash": 100000, "positions": []}';

type Holding = { symbol: string; shares: string; cost: string };
const blank = (): Holding => ({ symbol: "", shares: "", cost: "" });

function ticker(raw: string, market: keyof typeof currency) {
  const value = raw.trim().toUpperCase();
  if (market === "us" && /^[A-Z]{1,6}(?:[.-][A-Z])?(?:\.US)?$/.test(value))
    return value.replace(/\.US$/, "").replace(".", "-") + ".US";
  if (market === "hk" && /^\d{1,5}(?:\.HK)?$/.test(value))
    return value.replace(/\.HK$/, "").padStart(5, "0") + ".HK";
  if (market === "cn_a") {
    if (/^[56]\d{5}$/.test(value)) return value + ".SH";
    if (/^[013]\d{5}$/.test(value)) return value + ".SZ";
    if (/^\d{6}\.(SH|SZ|SS)$/.test(value)) return value.replace(/\.SS$/, ".SH");
  }
  return "";
}

export function PaperSnapshot({
  onCreated,
  tracking = false,
}: {
  onCreated: (id: string) => void;
  tracking?: boolean;
}) {
  const { t } = useTranslation();
  const [market, setMarket] = useState<keyof typeof currency>("cn_a");
  const [interval, setInterval] = useState("1D");
  const [mode, setMode] = useState(tracking ? "create" : "simulate");
  const [raw, setRaw] = useState(false);
  const [cash, setCash] = useState(tracking ? "" : "100000");
  const [holdings, setHoldings] = useState<Holding[]>(tracking ? [blank()] : []);
  const [open, setOpen] = useState(tracking);
  function edit(i: number, field: keyof Holding, value: string) {
    setHoldings((rows) => rows.map((row, index) => (index === i ? { ...row, [field]: value } : row)));
  }
  const [snapshot, setSnapshot] = useState(empty);
  const [label, setLabel] = useState("");
  const [automatic, setAutomatic] = useState(tracking);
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
      const state =
        create && !raw
          ? {
              cash,
              positions: holdings.map((row) => ({
                symbol: ticker(row.symbol, market),
                qty: Number(row.shares),
                avg_cost: row.cost,
              })),
            }
          : JSON.parse(snapshot);
      if (check) {
        setAudit(await paperApi.write({ action: "reconcile", account_state: state, result }));
      } else if (create) {
        if (!label.trim()) {
          setError(t("paper.label"));
          return;
        }
        if (
          !raw &&
          (state.positions.some((pos: { symbol: string; qty: number }) =>
            !pos.symbol || !Number.isSafeInteger(pos.qty)) ||
            new Set(state.positions.map((pos: { symbol: string }) => pos.symbol)).size !==
              state.positions.length)
        ) {
          setError(t("paper.checkHoldings"));
          return;
        }
        const body = {
          action: "create",
          label: label.trim(),
          base_currency: currency[market],
          interval,
          snapshot: state,
          automatic,
        };
        const key = JSON.stringify(body);
        if (key !== creation.current.key) creation.current = { key, id: crypto.randomUUID() };
        const account = await paperApi.write({ ...body, request_id: creation.current.id });
        if (account.id) {
          onCreated(account.id);
          setLabel("");
          setHoldings([]);
          setCash("");
          setSnapshot(empty);
          setResult({ id: account.id });
        } else setError(t("projects.saveError"));
      } else {
        const simulation = {
          market,
          interval: interval.toLowerCase(),
          account_state: state,
          from_date: day,
          to_date: day,
          orders: JSON.parse(orders),
          ...(interval === "5m" ? { fill_model: "volume_share" } : {}),
        };
        setResult(await paperApi.write({ action: "simulate", simulation }));
      }
    } catch (e) {
      setError(create ? t("paper.checkHoldings") : e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
      className="rounded-xl border border-border bg-muted/20 px-4 py-3"
    >
      <summary className="cursor-pointer font-medium">
        {t(tracking ? "paper.newAccount" : "paper.snapshot")}
      </summary>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void run();
        }}
        onChange={() => clear()}
      >
        <fieldset disabled={busy} className="mt-4 grid min-w-0 gap-4 sm:grid-cols-2">
          {!tracking && (
            <div className="flex flex-wrap gap-2 sm:col-span-2">
              {["simulate", "create"].map((value) => (
                <button
                  key={value}
                  type="button"
                  aria-pressed={value === mode}
                  className="rounded-full border border-border px-3 py-1.5 aria-pressed:border-primary aria-pressed:text-primary"
                  onClick={() => {
                    clear();
                    setMode(value);
                  }}
                >
                  {value === "simulate" ? t("paper.previewOnly") : t("paper.newAccount")}
                </button>
              ))}
            </div>
          )}
          {create && (
            <label>
              {t("paper.label")}
              <input
                required
                maxLength={80}
                className={input}
                value={label}
                onChange={(e) => setLabel(e.target.value)}
              />
            </label>
          )}
          <label>
            {t("paper.market")}
            <select
              className={input}
              value={market}
              onChange={(e) => {
                setMarket(e.target.value as keyof typeof currency);
                setInterval("1D");
              }}
            >
              {(["cn_a", "hk", "us"] as const).map((m) => (
                <option key={m} value={m}>
                  {t(`paper.${m}`)}
                </option>
              ))}
            </select>
          </label>
          {(!create || market === "cn_a") && (
            <label>
              {t("paper.matchInterval")}
              <select className={input} value={interval} onChange={(e) => setInterval(e.target.value)}>
                <option value="1D">{create ? t("inbox.dailyData") : "1D"}</option>
                {market === "cn_a" && <option disabled={create && !raw && holdings.length > 1}>5m</option>}
              </select>
            </label>
          )}
          {interval === "5m" && (
            <p className="text-xs text-muted-foreground sm:col-span-2">{t("paper.minuteNote")}</p>
          )}
          {create && !raw ? (
            <>
              <label>
                {t("paper.remainingCash")} · {currency[market]}
                <input
                  type="number"
                  className={input}
                  min="0"
                  step="0.01"
                  required
                  value={cash}
                  onChange={(e) => setCash(e.target.value)}
                />
              </label>
              <div className="grid gap-3 sm:col-span-2">
                {holdings.map((row, i) => (
                  <div
                    key={i}
                    className="grid gap-2 sm:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-end"
                  >
                    <label>
                      {t("paper.symbol")}
                      <input
                        className={input}
                        required
                        dir="ltr"
                        autoCapitalize="characters"
                        placeholder={market === "us" ? "MSFT" : market === "hk" ? "00700" : "600000.SH"}
                        value={row.symbol}
                        onChange={(e) => edit(i, "symbol", e.target.value)}
                      />
                    </label>
                    <label>
                      {t("paper.quantity")}
                      <input
                        className={input}
                        type="number"
                        required
                        min="1"
                        step="1"
                        value={row.shares}
                        onChange={(e) => edit(i, "shares", e.target.value)}
                      />
                    </label>
                    <label>
                      {t("paper.cost")} · {currency[market]}
                      <input
                        className={input}
                        required
                        type="number"
                        min="0.0001"
                        step="0.0001"
                        value={row.cost}
                        onChange={(e) => edit(i, "cost", e.target.value)}
                      />
                    </label>
                    <button
                      type="button"
                      className="p-2 text-xs underline"
                      onClick={() => {
                        clear();
                        setHoldings((rows) => rows.filter((_, j) => i !== j));
                      }}
                    >
                      {t("paper.remove")}
                    </button>
                  </div>
                ))}
                <button
                  type="button"
                  disabled={holdings.length >= (interval === "5m" ? 1 : 200)}
                  className="justify-self-start text-primary underline"
                  onClick={() => {
                    clear();
                    setHoldings((rows) => [...rows, blank()]);
                  }}
                >
                  + {t("paper.addPosition")}
                </button>
              </div>
            </>
          ) : (
            <label className="min-w-0 sm:col-span-2">
              {t("paper.cash")} · {t("paper.initialPositions")} (JSON)
              <textarea
                className={input + " font-mono text-xs"}
                dir="ltr"
                rows={3}
                required
                value={snapshot}
                onChange={(e) => setSnapshot(e.target.value)}
                spellCheck={false}
              />
              <code dir="ltr" className="break-all text-xs text-muted-foreground">
                {JSON.stringify({
                  symbol: market === "cn_a" ? "600000.SH" : market === "hk" ? "00700.HK" : "AAPL.US",
                  qty: 100,
                  avg_cost: 10,
                })}
              </code>
            </label>
          )}
          {create ? (
            <>
              {!tracking && (
                <button
                  className="justify-self-start text-xs text-muted-foreground underline"
                  type="button"
                  onClick={() => {
                    clear();
                    setRaw(!raw);
                  }}
                >
                  {raw ? t("paper.initialPositions") : t("casebook.advanced") + " · JSON"}
                </button>
              )}
              <p className="text-sm text-muted-foreground sm:col-span-2">{t("automation.firstClose")}</p>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={automatic} onChange={(e) => setAutomatic(e.target.checked)} />
                {t("paper.daily")}
              </label>
            </>
          ) : (
            <>
              <label>
                {t("paper.date")}
                <input
                  className={input}
                  required
                  type="date"
                  value={day}
                  onChange={(e) => setDay(e.target.value)}
                />
              </label>
              <label>
                {t("paper.orders")} (JSON)
                <textarea
                  className={input + " font-mono text-xs"}
                  dir="ltr"
                  required
                  value={orders}
                  onChange={(e) => setOrders(e.target.value)}
                />
                <code dir="ltr" className="break-all text-xs text-muted-foreground">
                  {JSON.stringify([
                    {
                      symbol: market === "cn_a" ? "600000.SH" : market === "hk" ? "00700.HK" : "AAPL.US",
                      side: "buy",
                      qty: 100,
                    },
                  ])}
                </code>
              </label>
            </>
          )}
          <div className="flex flex-wrap gap-2 sm:col-span-2">
            <button type="submit" className={submit}>
              {busy ? t("paper.working") : create ? t("paper.create") : t("paper.previewOnly")}
            </button>
            {!create && result && result.status !== "error" && (
              <button
                type="button"
                className="rounded-lg border border-border px-4"
                onClick={() => void run(true)}
              >
                {t("paper.audit")}
              </button>
            )}
          </div>
        </fieldset>
      </form>
      {error && (
        <p role="alert" className="mt-3 text-destructive">
          {error}
        </p>
      )}
      {result && (
        <div aria-live="polite" className="mt-3">
          {create ? (
            <p>{t("paper.saved")}</p>
          ) : (
            <pre dir="ltr" className="max-h-80 overflow-auto rounded-lg bg-background p-3 text-xs">
              {JSON.stringify(audit ? { audit, result } : result, null, 2)}
            </pre>
          )}
        </div>
      )}
    </details>
  );
}
