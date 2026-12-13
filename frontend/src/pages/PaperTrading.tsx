import { PersonalStrategy } from "./PersonalStrategy";
import { useEffect, useState, useRef, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Plus, Trash2 } from "lucide-react";
import { MiniEquityChart } from "@/components/charts/MiniEquityChart";
import {
  paperApi,
  combineShadows,
  type CombinedComparison,
  type PaperAccount,
  type PaperSummary,
  type PaperPreview,
} from "@/lib/api";

const field =
  "block w-full min-w-0 rounded-lg border border-border bg-background px-3 py-2 text-sm";
const button =
  "rounded-lg border border-border px-3 py-2 text-sm hover:bg-muted disabled:opacity-50";
const primary =
  "rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50";
const table =
  "w-full whitespace-nowrap text-start text-sm tabular-nums [&_td]:p-2 [&_th]:p-2 [&_th]:text-start [&_th]:font-normal [&_th]:text-muted-foreground [&_tr]:border-b [&_tr]:border-border";
const currencies = { us: "USD", hk: "HKD", cn_a: "CNY" };
const fmt = (n: number | string) =>
  Number(n).toLocaleString(undefined, { maximumFractionDigits: 4 });
const percent = (n: number | null) =>
  n == null
    ? "—"
    : n.toLocaleString(undefined, {
        style: "percent",
        maximumFractionDigits: 2,
      });

export function PaperTrading() {
  const { t } = useTranslation();
  const [accounts, setAccounts] = useState<PaperSummary[]>([]);
  const [personal, setPersonal] = useState(() =>
    new URLSearchParams(location.search).has("personal"),
  );
  const [selected, select] = useState("");
  const [hidden, showHidden] = useState(false);
  const [account, setAccount] = useState<PaperAccount>();
  const [revision, refresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [run, setRun] = useState(
    () => new URLSearchParams(window.location.search).get("run") || "",
  );
  const [preview, setPreview] = useState<PaperPreview>();
  const [previewError, setPreviewError] = useState("");
  const [market, setMarket] = useState<keyof typeof currencies>("us");
  const [positions, setPositions] = useState<
    { symbol: string; qty: string; avg_cost: string }[]
  >([]);
  const request = useRef({ payload: "", id: "" });
  useEffect(() => {
    let current = true;
    paperApi
      .list(hidden)
      .then((rows) => {
        if (current) setAccounts(rows);
      })
      .catch((e) => {
        if (current) setError(e.message);
      });
    return () => {
      current = false;
    };
  }, [hidden, revision]);
  useEffect(() => {
    let current = true;
    if (selected)
      paperApi
        .get(selected)
        .then((row) => {
          if (current) setAccount(row);
        })
        .catch((e) => {
          if (current) setError(e.message);
        });
    return () => {
      current = false;
    };
  }, [selected, revision]);
  useEffect(() => {
    let current = true;
    setPreview(undefined);
    setPreviewError("");
    if (!run.trim()) return;
    const timer = window.setTimeout(() => {
      paperApi
        .preview(run.trim())
        .then((row) => {
          if (current) {
            setPreview(row);
            setMarket(row.differences.market);
          }
        })
        .catch((e) => {
          if (current) setPreviewError(e.message);
        });
    }, 300);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [run]);

  function choose(id: string) {
    select(id);
    setAccount(undefined);
    setNotice("");
    setError("");
    setRun("");
    setPositions([]);
  }
  async function perform(action: string, args: Record<string, unknown> = {}) {
    const payload = {
      action,
      ...(selected ? { account_id: selected } : {}),
      ...args,
    };
    const key = JSON.stringify(payload);
    if (request.current.payload !== key)
      request.current = { payload: key, id: crypto.randomUUID() };
    const identified = ["order", "attach", "create", "detach", "fx"].includes(
      action,
    );
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await paperApi.write({
        ...payload,
        ...(identified ? { request_id: request.current.id } : {}),
      });
      request.current.payload = "";
      if (action === "create" && result.id) choose(result.id);
      if (action === "hide" && !hidden) choose("");
      if (
        result.status === "rejected" ||
        result.status === "pending_settlement" ||
        result.status === "retry_later"
      ) {
        setError(
          [result.market, result.reason || result.status]
            .filter(Boolean)
            .join(" · "),
        );
        setNotice(t("paper.notSaved"));
      } else setNotice(t("paper.saved"));
      refresh((v) => v + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    void perform("create", {
      label: values.get("label"),
      base_currency: currencies[market],
      cash: values.get("cash"),
      start: values.get("start"),
      positions: positions.map((p) => ({
        ...p,
        qty: Number(p.qty),
        avg_cost: Number(p.avg_cost),
      })),
      ...(run.trim() ? { strategy_ref: run.trim() } : {}),
    });
  }
  const strategyInput = (
    <div className="space-y-2">
      <label className="block">
        {t("paper.run")}
        <input
          className={field}
          value={run}
          onChange={(e) => setRun(e.target.value)}
        />
      </label>
      {previewError && (
        <p className="text-destructive" role="alert">
          {previewError}
        </p>
      )}
      {preview && (
        <div className="space-y-1 border-s-2 border-primary ps-3 text-sm">
          <p className="break-words font-medium">
            {preview.symbols.join(", ")}
          </p>
          <p>
            {t("paper.execution", {
              rate: percent(preview.differences.backtest_slippage),
            })}
          </p>
          <p className="font-mono text-xs text-muted-foreground">
            {preview.version.slice(0, 12)}
          </p>
        </div>
      )}
    </div>
  );
  const nav = account?.nav ?? [];
  const last = nav[nav.length - 1];
  return (
    <main className="mx-auto max-w-5xl space-y-6 p-4 pb-16 text-sm sm:p-8">
      <header className="space-y-2">
        <h1 className="text-2xl font-semibold">{t("paper.title")}</h1>
        <p className="max-w-3xl text-muted-foreground">
          {t("paper.description")}
        </p>
      </header>
      <div className="flex gap-2">
        <button
          className={!personal ? primary : button}
          onClick={() => setPersonal(false)}
        >
          {t("paper.accounts")}
        </button>
        <button
          className={personal ? primary : button}
          onClick={() => setPersonal(true)}
        >
          {t("paper.personal")}
        </button>
      </div>
      {personal ? (
        <PersonalStrategy
          openAccount={(id) => {
            choose(id);
            refresh((v) => v + 1);
            setPersonal(false);
          }}
          simulate={(id) => {
            choose("");
            setRun(id);
            setPersonal(false);
          }}
        />
      ) : (
        <>
          {accounts.filter((a) => a.shadow).length >= 2 && (
            <CombinedShadows
              key={revision}
              accounts={accounts.filter((a) => a.shadow)}
            />
          )}
          <fieldset
            disabled={busy}
            className="flex flex-wrap items-end gap-3 border-b border-border pb-4"
          >
            <label className="min-w-48 flex-1">
              {t("paper.accounts")}
              <select
                className={field}
                value={selected}
                onChange={(e) => choose(e.target.value)}
              >
                <option value="">{t("paper.newAccount")}</option>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.shadow ? t("paper.shadow") + " · " : ""}
                    {a.label} · {a.base_currency}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex items-center gap-2 py-2">
              <input
                type="checkbox"
                checked={hidden}
                onChange={(e) => {
                  showHidden(e.target.checked);
                  if (account?.hidden) choose("");
                }}
              />
              {t("paper.showHidden")}
            </label>
            {account && (
              <>
                <button
                  className={button}
                  onClick={() => perform("hide", { hidden: !account.hidden })}
                >
                  {t(account.hidden ? "paper.unhide" : "paper.hide")}
                </button>
                <button
                  className={primary}
                  disabled={account.comparison?.stopped}
                  onClick={() => perform("settle")}
                >
                  {t("paper.advance")}
                </button>
              </>
            )}
          </fieldset>
          {error && (
            <p className="break-words text-destructive" role="alert">
              {error}
            </p>
          )}
          {(busy || notice) && (
            <p role="status">{busy ? t("paper.working") : notice}</p>
          )}
          {!selected && (
            <form onSubmit={create}>
              <fieldset disabled={busy} className="max-w-3xl space-y-5">
                <div className="grid gap-4 sm:grid-cols-2">
                  <label>
                    {t("paper.label")}
                    <input
                      name="label"
                      className={field}
                      required
                      maxLength={80}
                      defaultValue={run}
                    />
                  </label>
                  <label>
                    {t("paper.start")}
                    <select name="start" className={field}>
                      <option value="today">{t("paper.today")}</option>
                      <option value="next_session">
                        {t("paper.nextSession")}
                      </option>
                    </select>
                  </label>
                  <label>
                    {t("paper.market")}
                    <select
                      className={field}
                      disabled={!!preview}
                      value={market}
                      onChange={(e) =>
                        setMarket(e.target.value as keyof typeof currencies)
                      }
                    >
                      {(
                        Object.keys(currencies) as (keyof typeof currencies)[]
                      ).map((m) => (
                        <option key={m} value={m}>
                          {t(`paper.${m}`)}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    {t("paper.cash")} · {currencies[market]}
                    <input
                      name="cash"
                      className={field}
                      type="number"
                      step=".01"
                      min="0"
                      defaultValue="100000"
                      required
                    />
                  </label>
                </div>
                {strategyInput}
                <div className="space-y-3">
                  <p>{t("paper.initialPositions")}</p>
                  {positions.map((pos, i) => (
                    <div key={i} className="flex items-end gap-2">
                      {(["symbol", "qty", "avg_cost"] as const).map(
                        (key, j) => (
                          <label key={key} className="min-w-0 flex-1">
                            {t(
                              (
                                [
                                  "paper.symbol",
                                  "paper.quantity",
                                  "paper.cost",
                                ] as const
                              )[j],
                            )}
                            <input
                              required
                              className={field}
                              type={j ? "number" : "text"}
                              min={j === 1 ? 1 : 0.0001}
                              step={j === 1 ? 1 : 0.0001}
                              value={pos[key]}
                              onChange={(e) =>
                                setPositions(
                                  positions.map((row, index) =>
                                    index === i
                                      ? { ...row, [key]: e.target.value }
                                      : row,
                                  ),
                                )
                              }
                            />
                          </label>
                        ),
                      )}
                      <button
                        type="button"
                        aria-label={t("paper.remove")}
                        className={button}
                        onClick={() =>
                          setPositions(positions.filter((_, k) => i !== k))
                        }
                      >
                        <Trash2 size={16} />
                      </button>
                    </div>
                  ))}
                  <button
                    type="button"
                    className="flex items-center gap-1 text-primary"
                    onClick={() =>
                      setPositions([
                        ...positions,
                        { symbol: "", qty: "", avg_cost: "" },
                      ])
                    }
                  >
                    <Plus size={15} />
                    {t("paper.addPosition")}
                  </button>
                </div>
                <button
                  type="submit"
                  className={primary}
                  disabled={!!run.trim() && !preview}
                >
                  {t("paper.create")}
                </button>
              </fieldset>
            </form>
          )}
          {account && (
            <fieldset
              key={account.id}
              disabled={busy}
              className="min-w-0 space-y-6"
            >
              <section className="space-y-4">
                <div className="grid grid-cols-2 gap-4 tabular-nums sm:grid-cols-4">
                  {[
                    [t("paper.nav"), last ? fmt(last.nav_base) : "—"],
                    [t("paper.cash"), fmt(account.cash[account.base_currency])],
                    [
                      t("runDashboard.kpiTotalReturn"),
                      percent(account.report.total_return),
                    ],
                    [
                      t("runDashboard.kpiMaxDrawdown"),
                      percent(account.report.max_drawdown),
                    ],
                  ].map(([label, value]) => (
                    <div key={label}>
                      <p className="text-muted-foreground">{label}</p>
                      <p className="mt-1 text-xl font-medium">{value}</p>
                    </div>
                  ))}
                </div>
                {nav.length > 1 && (
                  <MiniEquityChart
                    data={nav.map((r) => ({
                      time: r.date,
                      equity: r.nav_base,
                    }))}
                    height={124}
                  />
                )}
                <p className="text-muted-foreground">
                  {last?.date ?? t("paper.pending")} · {account.base_currency}
                </p>
              </section>
              {account.comparison ? (
                <PersonalStrategy
                  comparison={account.comparison}
                  accountId={account.id}
                  openAccount={() => refresh((v) => v + 1)}
                  simulate={() => {}}
                />
              ) : (
                <div className="space-y-3 border-y border-border py-4">
                  {account.mode === "manual" && (
                    <details>
                      <summary className="cursor-pointer text-primary">
                        {t("paper.fx")} ·{" "}
                        {Object.entries(account.cash)
                          .map(([c, v]) => c + " " + fmt(v))
                          .join(" / ")}
                      </summary>
                      <form
                        className="mt-3 flex flex-wrap items-end gap-2"
                        onSubmit={(e) => {
                          e.preventDefault();
                          const fields = new FormData(e.currentTarget);
                          void perform("fx", Object.fromEntries(fields));
                        }}
                      >
                        <label>
                          {t("paper.cash")}
                          <input
                            className={field}
                            type="number"
                            name="cash"
                            min=".01"
                            step=".01"
                            required
                          />
                        </label>
                        <select
                          className={button}
                          name="from_ccy"
                          defaultValue={account.base_currency}
                          aria-label={t("paper.cash")}
                        >
                          {Object.keys(account.cash).map((c) => (
                            <option key={c}>{c}</option>
                          ))}
                        </select>
                        <span className="py-2">→</span>
                        <select
                          className={button}
                          name="to_ccy"
                          aria-label={t("paper.fx")}
                          defaultValue={
                            account.base_currency === "USD" ? "HKD" : "USD"
                          }
                        >
                          {Object.values(currencies).map((c) => (
                            <option key={c}>{c}</option>
                          ))}
                        </select>
                        <button className={primary}>
                          {t("paper.convert")}
                        </button>
                      </form>
                      {account.fx_orders?.map((o) => (
                        <p key={o.id}>
                          {o.from_amount} {o.from_ccy} →{" "}
                          {o.to_amount ?? t("paper.pending")} {o.to_ccy}
                        </p>
                      ))}
                    </details>
                  )}
                  {account.mode === "manual" ? (
                    <form
                      className="flex flex-wrap items-end gap-2"
                      onSubmit={(e) => {
                        e.preventDefault();
                        const f = new FormData(e.currentTarget);
                        void perform("order", {
                          symbol: f.get("symbol"),
                          side: f.get("side"),
                          qty: Number(f.get("qty")),
                          ...(f.get("limit")
                            ? { limit_price: f.get("limit") }
                            : {}),
                        });
                      }}
                    >
                      <label className="min-w-32 flex-1">
                        {t("paper.symbol")}
                        <input name="symbol" className={field} required />
                      </label>
                      <label>
                        {t("paper.side")}
                        <select name="side" className={field}>
                          <option value="buy">{t("paper.buy")}</option>
                          <option value="sell">{t("paper.sell")}</option>
                        </select>
                      </label>
                      <label className="w-24">
                        {t("paper.quantity")}
                        <input
                          className={field}
                          name="qty"
                          type="number"
                          min="1"
                          required
                        />
                      </label>
                      <label className="w-32">
                        {t("paper.limit")}
                        <input
                          className={field}
                          name="limit"
                          type="number"
                          step="any"
                          min="0"
                        />
                      </label>
                      <button className={primary}>{t("paper.addOrder")}</button>
                    </form>
                  ) : (
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span>
                        {t("projects.kind_strategy")} ·{" "}
                        <code>
                          {account.versions[
                            account.versions.length - 1
                          ]?.sha256.slice(0, 12)}
                        </code>
                      </span>
                      <button
                        className={button}
                        onClick={() => perform("detach")}
                      >
                        {t("paper.detach")}
                      </button>
                    </div>
                  )}
                  <details>
                    <summary className="cursor-pointer text-primary">
                      {t("paper.attach")}
                    </summary>
                    <div className="mt-3 space-y-3">
                      {strategyInput}
                      <button
                        className={button}
                        disabled={!preview}
                        onClick={() =>
                          perform("attach", { strategy_ref: run.trim() })
                        }
                      >
                        {t("paper.attach")}
                      </button>
                    </div>
                  </details>
                </div>
              )}
              <section className="overflow-auto">
                <h2 className="font-semibold">{t("paper.positions")}</h2>
                <table className={table}>
                  <thead>
                    <tr>
                      <th>{t("paper.symbol")}</th>
                      <th>{t("paper.quantity")}</th>
                      <th>{t("paper.cost")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {account.positions.map((p, i) => (
                      <tr key={i}>
                        <td>{p.symbol}</td>
                        <td>{fmt(p.qty)}</td>
                        <td>{fmt(p.avg_cost)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
              <section className="overflow-auto">
                <h2 className="font-semibold">{t("paper.orders")}</h2>
                <table className={table}>
                  <tbody>
                    {account.orders.map((o) => (
                      <tr key={o.id}>
                        <td>{o.symbol}</td>
                        <td>
                          {t(o.side === "buy" ? "paper.buy" : "paper.sell")}
                        </td>
                        <td>{fmt(o.qty)}</td>
                        <td>{o.reason_code || o.status}</td>
                        <td>
                          {o.status === "open" && (
                            <button
                              className="text-primary"
                              onClick={() =>
                                perform("cancel", { order_id: o.id })
                              }
                            >
                              {t("layout.cancel")}
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
              <section className="overflow-auto">
                <h2 className="font-semibold">{t("paper.fills")}</h2>
                <table className={table}>
                  <thead>
                    <tr>
                      {(
                        [
                          "date",
                          "symbol",
                          "side",
                          "quantity",
                          "price",
                          "fee",
                        ] as const
                      ).map((k) => (
                        <th key={k}>{t(`paper.${k}`)}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {account.fills.map((f) => (
                      <tr key={f.id}>
                        <td>{f.session_date}</td>
                        <td>{f.symbol}</td>
                        <td>
                          {t(f.side === "buy" ? "paper.buy" : "paper.sell")}
                        </td>
                        <td>{fmt(f.qty)}</td>
                        <td>{fmt(f.price)}</td>
                        <td>{fmt(f.fee)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
              <details>
                <summary className="cursor-pointer font-semibold">
                  {t("paper.history")}
                </summary>
                {nav
                  .slice()
                  .reverse()
                  .map((r) => (
                    <p
                      className="flex justify-between border-b border-border py-2 tabular-nums"
                      key={r.date}
                    >
                      <span>{r.date}</span>
                      <span>
                        {r.isolation_level === "legacy"
                          ? t("paper.legacy")
                          : r.hindsight || r.provisional
                            ? t("paper.excluded")
                            : ""}
                      </span>
                      {fmt(r.nav_base)}
                    </p>
                  ))}
              </details>
              <details>
                <summary className="cursor-pointer font-semibold">
                  {t("paper.events")}
                </summary>
                {account.events.map((e) => (
                  <p className="border-b border-border py-2" key={e.id}>
                    {e.instant.slice(0, 10)} · {e.code}
                  </p>
                ))}
              </details>
            </fieldset>
          )}
        </>
      )}
    </main>
  );
}

function CombinedShadows({ accounts }: { accounts: PaperSummary[] }) {
  const { t } = useTranslation();
  const [ids, pick] = useState<string[]>([]);
  const [ccy, base] = useState("USD");
  const [pending, wait] = useState(false);
  const [result, show] = useState<CombinedComparison>();
  const [error, fail] = useState("");
  const last = result?.curve[result.curve.length - 1];
  return (
    <details className="rounded-xl border border-border bg-card p-4">
      <summary className="cursor-pointer font-medium">
        {t("paper.combine")}
      </summary>
      <fieldset
        disabled={pending}
        className="mt-3 flex flex-wrap items-center gap-4"
        onChange={() => {
          show(undefined);
          fail("");
        }}
      >
        {accounts.map((a) => (
          <label key={a.id}>
            <input
              type="checkbox"
              checked={ids.includes(a.id)}
              onChange={(e) =>
                pick(
                  e.target.checked
                    ? [...ids, a.id]
                    : ids.filter((i) => i !== a.id),
                )
              }
            />{" "}
            {a.label} · {a.base_currency}
          </label>
        ))}
        <select
          aria-label={t("paper.fx")}
          className={field + " w-auto"}
          value={ccy}
          onChange={(e) => base(e.target.value)}
        >
          {Object.values(currencies).map((c) => (
            <option key={c}>{c}</option>
          ))}
        </select>
        <button
          className={primary}
          disabled={ids.length < 2}
          onClick={async () => {
            wait(true);
            fail("");
            show(undefined);
            try {
              show(await combineShadows(ids, ccy));
            } catch (e) {
              fail((e as Error).message);
            } finally {
              wait(false);
            }
          }}
        >
          {t(pending ? "paper.working" : "paper.combine")}
        </button>
      </fieldset>
      {error && <p role="alert">{error}</p>}
      {result && last && (
        <div className="mt-4 space-y-1 tabular-nums">
          <p>
            {result.anchor} → {last.date} · {result.currency}{" "}
            {last.fx_date && t("paper.fx") + " " + last.fx_date}
          </p>
          <p>
            {t("paper.real")} {fmt(result.real_nav!)} ({percent(last.real)}) ·{" "}
            {t("paper.shadow")} {fmt(result.paper_nav!)} ({percent(last.paper)})
            · {t("paper.gap")} {result.difference_pp?.toFixed(2)}
          </p>
        </div>
      )}
      {result?.reason && (
        <p>
          {result.reason === "missing_fx"
            ? t("paper.missingFx")
            : result.reason === "unmatched_flow"
              ? t("paper.unmatchedFlow")
              : result.reason === "waiting_for_common_marks"
                ? t("paper.waiting")
                : result.reason}
        </p>
      )}
    </details>
  );
}
