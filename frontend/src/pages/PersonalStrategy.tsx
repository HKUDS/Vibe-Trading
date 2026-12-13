import { useState, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import {
  api,
  personalApi,
  type PersonalVersion,
  type PersonalResult,
  type Comparison,
} from "@/lib/api";

const field =
  "block w-full rounded-lg border border-border bg-background px-3 py-2 mt-1";
const button =
  "rounded-lg border border-border px-3 py-2 hover:bg-muted disabled:opacity-50";
const primary =
  "rounded-lg bg-primary text-primary-foreground px-4 py-2 disabled:opacity-50";
const pct = (v: number) =>
  v.toLocaleString(undefined, { style: "percent", maximumFractionDigits: 2 });
type Props = {
  openAccount: (id: string) => void;
  simulate: (run: string) => void;
  comparison?: Comparison;
  accountId?: string;
};

export function PersonalStrategy({
  openAccount,
  simulate,
  comparison,
  accountId,
}: Props) {
  const { t } = useTranslation();
  const [rows, setRows] = useState<PersonalVersion[]>([]);
  const [version, select] = useState("");
  const [result, show] = useState<PersonalResult>();
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const [lots, setLots] = useState("");
  const [pool, setPool] = useState("");
  const [amount, setAmount] = useState("");
  const [label, setLabel] = useState("");
  const [robustness, toggle] = useState(false);
  const retry = useRef({ id: "", key: "" });
  const current = rows.find((r) => r.version === version);
  const model = current?.model;
  const latest = rows.find((r) => r.source_id === current?.source_id);
  const opening = latest?.opening;
  useEffect(() => {
    let valid = true;
    personalApi
      .list()
      .then((items) => {
        if (valid) {
          setRows(items);
          select(comparison?.version ?? items[0]?.version ?? "");
        }
      })
      .catch((e) => {
        if (valid) fail(e.message);
      });
    return () => {
      valid = false;
    };
  }, [comparison?.version]);
  async function act(action: string, form?: FormData) {
    wait(true);
    fail("");
    show(undefined);
    try {
      let body: Record<string, unknown> = {
        action,
        version,
        source_id: current?.source_id,
      };
      if (form) {
        const flows = JSON.parse(String(form.get("flows") || "{}"));
        const upload = await api.uploadFile(form.get("file") as File);
        body = {
          action,
          journal_path: upload.file_path,
          through: form.get("through"),
          cash: form.get("cash"),
          flows,
          transfers: JSON.parse(String(form.get("transfers") || "{}")),
          reconcile_from: form.has("fork") ? latest?.version : undefined,
          initial: JSON.parse(String(form.get("initial") || "[]")),
          hk_lot_sizes: JSON.parse(String(form.get("lots") || "{}")),
          source_id: current?.source_id,
        };
      } else if (action === "track") {
        const key = JSON.stringify([version, latest?.version, label]);
        if (retry.current.key !== key)
          retry.current = { key, id: crypto.randomUUID() };
        const query = new URLSearchParams(location.search);
        Object.assign(body, {
          anchor_version: latest?.version,
          request_id: retry.current.id,
          label,
          snapshot_id: query.get("snapshot"),
          portfolio_source: query.get("source"),
        });
      } else if (action === "backtest") {
        body.robustness = robustness;
        if (pool.trim())
          Object.assign(body, {
            target: pool.trim().split(/[\s,，]+/),
            cash: amount,
            hk_lot_sizes: JSON.parse(lots || "{}"),
          });
      } else if (action === "switch" || action === "stop") {
        body = {
          action,
          account_id: accountId,
          version: action === "switch" ? version : undefined,
        };
      }
      const response = await personalApi.execute(body);
      if (response.account_id) {
        retry.current.key = "";
        openAccount(response.account_id);
        return;
      }
      if (response.version) {
        setRows(await personalApi.list());
        select(response.version);
      } else show(response);
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <fieldset
      disabled={busy}
      className="min-w-0 space-y-4 rounded-xl border border-border bg-card p-4 sm:p-5"
    >
      {comparison && <Curve data={comparison} />}
      {(!comparison || !comparison.stopped) && (
        <>
          <label className="block">
            {t("paper.personal")}
            <select
              className={field}
              value={version}
              onChange={(e) => {
                select(e.target.value);
                show(undefined);
                fail("");
              }}
            >
              {!comparison && <option value="">{t("paper.newSource")}</option>}
              {rows
                .filter(
                  (r) => !comparison || r.source_id === comparison.source_id,
                )
                .map((r) => (
                  <option key={r.version} value={r.version}>
                    {r.market.toUpperCase()} · {r.through} ·{" "}
                    {r.source_id.slice(0, 6)} / {r.version.slice(0, 10)}{" "}
                    {!r.model && t("paper.insufficient")}
                  </option>
                ))}
            </select>
          </label>
          <details open={!current}>
            <summary className="cursor-pointer text-primary">
              {t("paper.file")} · {t("paper.learn")}
            </summary>
            <form
              className="mt-3 grid gap-3 sm:grid-cols-2"
              onSubmit={(e) => {
                e.preventDefault();
                void act("import", new FormData(e.currentTarget));
              }}
            >
              <label>
                {t("paper.file")}
                <input
                  className={field}
                  required
                  type="file"
                  name="file"
                  accept=".csv,.xls,.xlsx"
                />
              </label>
              <label>
                {t("paper.through")}
                <input className={field} type="date" name="through" required />
              </label>
              <label>
                {t("paper.opening")}
                <input
                  className={field}
                  type="number"
                  name="cash"
                  min="0"
                  step=".01"
                  required
                />
              </label>
              <label>
                {t("paper.flows")}
                <input
                  dir="ltr"
                  className={field}
                  name="flows"
                  placeholder='{"2026-01-02":100}'
                />
              </label>
              <label>
                {t("paper.lots")}
                <input
                  className={field}
                  name="lots"
                  placeholder='{"00700.HK":100}'
                />
              </label>
              <label>
                {t("paper.initialPositions")}
                <input
                  className={field}
                  name="initial"
                  placeholder='[{"symbol":"AAPL.US","qty":10,"avg_cost":100}]'
                />
              </label>
              <label>
                {t("paper.transfers")}
                <input
                  className={field}
                  dir="ltr"
                  name="transfers"
                  placeholder='{"2026-01-02":{"MSFT.US":5}}'
                />
              </label>
              {!!latest && !comparison && (
                <label key={latest.version}>
                  <input type="checkbox" name="fork" /> {t("paper.fork")}
                </label>
              )}
              <button className={primary}>{t("paper.personal")}</button>
            </form>
          </details>
          {current && (
            <div className="flex flex-wrap gap-4 text-muted-foreground">
              {current.quarters.map((q) => (
                <span key={q.quarter}>
                  {q.quarter} ·{" "}
                  {q.reason ??
                    (q.matched ?? 0) +
                      " / " +
                      (q.actual ?? 0) +
                      " · p = " +
                      q.p?.toPrecision(3)}{" "}
                  {q.f1 != null && " · F1 " + pct(q.f1)}
                  {!q.passed && t("paper.insufficient")}
                </span>
              ))}
            </div>
          )}
          {comparison ? (
            <div className="flex flex-wrap gap-3">
              <button
                className={button}
                disabled={!model || version === comparison.version}
                onClick={() => act("switch")}
              >
                {t("paper.switchVersion")}
              </button>
              <button className={button} onClick={() => act("stop")}>
                {t("paper.stopTracking")}
              </button>
            </div>
          ) : (
            model &&
            current?.run_id && (
              <>
                <div className="grid gap-3 border-y border-border py-4 sm:grid-cols-2">
                  <div>
                    <h3 className="font-medium">
                      {t("paper.entry")} · {model.train_end}
                    </h3>
                    {model.leaves.map((leaf) => (
                      <p
                        key={leaf.id}
                        dir="ltr"
                        className="mt-1 font-mono text-xs"
                      >
                        {leaf.conditions
                          .map(
                            ([k, l, v]) =>
                              (k === "r1" ? t("paper.dayReturn") : k) +
                              (l ? " ≤ " : " > ") +
                              (k === "r1" ? pct(v) : v.toPrecision(4)),
                          )
                          .join(" ∧ ")}{" "}
                        · {leaf.positives}/{leaf.total}
                      </p>
                    ))}
                  </div>
                  <div>
                    <h3 className="font-medium">{t("paper.assumptions")}</h3>
                    <p className="mt-1 text-muted-foreground">
                      {t("paper.hold")} {model.hold} · {t("paper.stopLoss")}{" "}
                      {pct(model.stop)} · {t("paper.weight")}{" "}
                      {pct(model.weight)}
                    </p>
                  </div>
                </div>
                <div className="flex flex-wrap items-end gap-3">
                  <label className="grow">
                    {t("paper.target")}
                    <input
                      className={field}
                      value={pool}
                      onChange={(e) => setPool(e.target.value)}
                      placeholder="00700.HK, 00005.HK"
                    />
                  </label>
                  {/\.hk/i.test(pool) && (
                    <label>
                      {t("paper.lots")}
                      <input
                        className={field}
                        value={lots}
                        onChange={(e) => setLots(e.target.value)}
                        placeholder='{"00700.HK":100}'
                      />
                    </label>
                  )}
                  {pool.trim() && (
                    <label>
                      {t("paper.opening")}
                      <input
                        className={field}
                        type="number"
                        value={amount}
                        onChange={(e) => setAmount(e.target.value)}
                      />
                    </label>
                  )}
                  <label className="py-2">
                    <input
                      type="checkbox"
                      checked={robustness}
                      onChange={(e) => toggle(e.target.checked)}
                    />{" "}
                    {t("paper.sensitivity")}
                  </label>
                  <button
                    className={primary}
                    disabled={!!pool.trim() && !(Number(amount) > 0)}
                    onClick={() => act("backtest")}
                  >
                    {t("paper.validate")}
                  </button>
                  <button className={button} onClick={() => act("review")}>
                    {t("paper.review")}
                  </button>
                </div>
                {result?.metrics && result.run_id && (
                  <div className="space-y-2 bg-muted/40 p-3 tabular-nums">
                    <p>
                      {result.execution === "native_ledger" && (
                        <span className="block">{t("paper.nativeLedger")}</span>
                      )}
                      {result.start} – {result.end} ·{" "}
                      {t("runDashboard.kpiTotalReturn")}{" "}
                      {pct(result.metrics.total_return)} ·{" "}
                      {t("runDashboard.kpiMaxDrawdown")}{" "}
                      {pct(result.metrics.max_drawdown)}
                    </p>
                    <p>
                      {t("paper.fills")} {result.metrics.total_trades} ·{" "}
                      {t("paper.turnover")} {pct(result.metrics.gross_turnover)}{" "}
                      · {t("paper.fee")} {result.metrics.fees.toFixed(2)}
                    </p>
                    {!!result.metrics.below_minimum && (
                      <p>
                        {t("paper.belowMinimum")} ·{" "}
                        {result.metrics.below_minimum} ·{" "}
                        {Object.entries(result.metrics.minimum_by_symbol ?? {})
                          .map(([s, n]) => s + " " + n.toFixed(2))
                          .join(", ")}
                      </p>
                    )}
                    {result.variants?.map((v) => (
                      <p key={v.hold}>
                        {t("paper.hold")} {v.hold} ·{" "}
                        {pct(v.metrics.total_return)}
                      </p>
                    ))}
                    {result.periods && (
                      <p>
                        {t("runDashboard.kpiTotalReturn")} /{" "}
                        {t("paper.benchmark")} · {result.benchmark}
                      </p>
                    )}
                    {result.periods?.map((v) => (
                      <p key={v.quarter}>
                        {v.quarter} · {pct(v.return)} / {pct(v.market_return)}
                      </p>
                    ))}
                    <button
                      className={button}
                      onClick={() => simulate(result.run_id!)}
                    >
                      {t("paper.fromRun")} · {result.run_id.slice(-8)}
                    </button>
                  </div>
                )}
                {result?.windows && (
                  <div>
                    <p>{t("paper.overlap")}</p>
                    {result.windows.map((w) => (
                      <p key={w.test_end}>
                        {w.test_start} – {w.test_end} · {t("paper.real")}{" "}
                        {pct(w.real_return)} · {t("paper.title")}{" "}
                        {pct(w.paper_return)}
                      </p>
                    ))}
                  </div>
                )}
                {opening && (
                  <section className="border-t border-border pt-4">
                    <h3 className="font-semibold">
                      {t("paper.track")} · {latest?.through}
                    </h3>
                    <p>
                      {t(
                        latest?.market === "us"
                          ? "paper.us"
                          : latest?.market === "hk"
                            ? "paper.hk"
                            : "paper.cn_a",
                      )}{" "}
                      · {t("paper.cash")} {Number(opening.cash).toFixed(2)} ·{" "}
                      {t("paper.nav")} {opening.nav.toFixed(2)} ·{" "}
                      {t("paper.positions")}{" "}
                      {Object.entries(opening.holdings)
                        .map(
                          ([c, n]) =>
                            c +
                            " × " +
                            n +
                            (opening.costs?.[c]
                              ? " (" +
                                t("paper.cost") +
                                " " +
                                Number(opening.costs[c]).toFixed(2) +
                                ")"
                              : ""),
                        )
                        .join(", ") || "—"}
                    </p>
                  </section>
                )}
                <div className="flex flex-wrap items-end gap-3">
                  <button
                    className={button}
                    onClick={() => simulate(current.run_id!)}
                  >
                    {t("paper.fromRun")}
                  </button>
                  <label className="grow">
                    {t("paper.label")}
                    <input
                      className={field}
                      value={label}
                      onChange={(e) => setLabel(e.target.value)}
                    />
                  </label>
                  <button
                    className={primary}
                    disabled={!label.trim() || !opening}
                    onClick={() => act("track")}
                  >
                    {t("paper.track")}
                  </button>
                </div>
                <p className="text-muted-foreground">
                  {t("paper.independent")}
                </p>
              </>
            )
          )}
        </>
      )}
      {busy && <p role="status">{t("paper.working")}</p>}
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
    </fieldset>
  );
}

function Curve({ data: c }: { data: Comparison }) {
  const { t } = useTranslation();
  const points = [{ real: 0, paper: 0 }, ...c.curve];
  const values = points.flatMap((p) => [p.real, p.paper]);
  const min = Math.min(...values),
    max = Math.max(...values);
  const last = points[points.length - 1];
  return (
    <section className="space-y-2 tabular-nums">
      <h2 className="text-lg font-semibold">
        {t("paper.shadow")} · {c.anchor} → {c.through ?? t("paper.waiting")}{" "}
        {c.stopped && "■"}
      </h2>
      <p>
        {t("paper.real")} · {c.real_through} / {t("paper.shadow")} ·{" "}
        {c.paper_through ?? "—"} · {c.version.slice(0, 10)}
      </p>
      {c.difference_pp !== null && (
        <>
          <svg
            viewBox="0 0 650 134"
            className="w-full"
            role="img"
            aria-label={t("paper.gap")}
          >
            {(["real", "paper"] as const).map((k) => (
              <polyline
                key={k}
                fill="none"
                strokeWidth="2"
                className={
                  k === "real" ? "stroke-muted-foreground" : "stroke-primary"
                }
                points={points
                  .map((p, i) =>
                    [
                      5 + (640 * i) / (points.length - 1),
                      126 - (118 * (p[k] - min)) / (max - min || 1),
                    ].join(","),
                  )
                  .join(" ")}
              />
            ))}
          </svg>
          <p>
            <span className="text-muted-foreground">
              {t("paper.real")} {pct(last.real)}
            </span>{" "}
            ·{" "}
            <span className="text-primary">
              {t("paper.shadow")} {pct(last.paper)}
            </span>{" "}
            · {t("paper.gap")} {c.difference_pp.toFixed(2)}
          </p>
          {c.attribution && (
            <p>
              {t("paper.feesSaved")} {c.attribution.fees_saved.toFixed(2)} ·{" "}
              {t("paper.residual")} {c.attribution.unexplained.toFixed(2)}{" "}
              {c.attribution.currency}
            </p>
          )}
          {c.activity && (
            <p>
              {t("paper.fills")} · {c.activity.real} / {c.activity.paper}
            </p>
          )}
          {c.exposure?.real != null && c.exposure?.paper != null && (
            <p>
              {t("paper.positions")} · {pct(c.exposure.real)} /{" "}
              {pct(c.exposure.paper)}
            </p>
          )}
          {c.segments?.map(
            (s) =>
              s.effective && (
                <p key={s.effective}>
                  {s.effective} · {s.version?.slice(0, 10)}
                </p>
              ),
          )}
          {c.risk && (
            <p>
              {t("runDashboard.kpiMaxDrawdown")} ·{" "}
              {pct(c.risk.real.max_drawdown)} / {pct(c.risk.paper.max_drawdown)}
            </p>
          )}
          {c.deviations && (
            <p>
              {t("paper.entry")} · {t("paper.real")} +{c.deviations.real_only} /{" "}
              {t("paper.shadow")} +{c.deviations.paper_only} · ∩{" "}
              {c.deviations.same_day}
            </p>
          )}
        </>
      )}
      {c.reason && <p>{c.reason}</p>}
      <p className="text-muted-foreground">{t("paper.independent")}</p>
    </section>
  );
}
