import { useState, useEffect } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import {
  personalApi,
  type PersonalVersion,
  type PersonalResult,
  type Comparison,
} from "@/lib/api";

const field =
  "block w-full rounded-lg border border-border bg-background px-3 py-2 mt-1";

const pct = (v: number) =>
  v.toLocaleString(undefined, { style: "percent", maximumFractionDigits: 2 });
export function PersonalStrategy() {
  const { t } = useTranslation();
  const [rows, setRows] = useState<PersonalVersion[]>([]);
  const [version, select] = useState("");
  const [result, show] = useState<PersonalResult>();
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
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
          select(items[0]?.version ?? "");
        }
      })
      .catch((e) => {
        if (valid) fail(e.message);
      });
    return () => {
      valid = false;
    };
  }, []);
  async function review() {
    if (!current) return;
    wait(true);
    fail("");
    try {
      show(
        await personalApi.execute({
          action: "review",
          source_id: current.source_id,
          version,
        }),
      );
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <fieldset
      disabled={busy}
      className="space-y-4 rounded-xl border border-border bg-card p-5"
    >
      {!rows.length ? (
        <Link
          className="text-primary"
          to="/"
          state={{ paperDraft: t("paper.learn") }}
        >
          {t("paper.learn")} · {t("paper.askAgent")} →
        </Link>
      ) : (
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
              {rows.map((r) => (
                <option key={r.version} value={r.version}>
                  {r.market.toUpperCase()} · {r.through} ·{" "}
                  {r.source_id.slice(0, 6)} / {r.version.slice(0, 10)}{" "}
                  {!r.model && t("paper.insufficient")}
                </option>
              ))}
            </select>
          </label>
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
          {model && current?.run_id && (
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
                    {pct(model.stop)} · {t("paper.weight")} {pct(model.weight)}
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap gap-4 text-primary">
                <button onClick={review}>{t("paper.review")}</button>
                {[
                  t("paper.validate"),
                  t("paper.fromRun"),
                  t("paper.track"),
                ].map((text) => (
                  <Link
                    key={text}
                    to="/"
                    state={{
                      paperDraft:
                        text +
                        " · " +
                        JSON.stringify({
                          source_id: current.source_id,
                          version,
                          run_id: current.run_id,
                        }),
                    }}
                  >
                    {text} →
                  </Link>
                ))}
              </div>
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
              <p className="text-muted-foreground">{t("paper.independent")}</p>
            </>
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

export function Curve({ data: c }: { data: Comparison }) {
  const { t } = useTranslation();
  const points = [{ real: 0, paper: 0 }, ...c.curve];
  const values = points.flatMap((p) => [p.real, p.paper]);
  const min = Math.min(...values),
    max = Math.max(...values);
  const last = points[points.length - 1];
  return (
    <section className="space-y-2 tabular-nums">
      <h2 className="text-lg font-semibold">
        {t("paper.shadow")} · {c.anchor} →{" "}
        {c.through ?? (c.stopped ? "—" : t("paper.waiting"))}{" "}
        {c.stopped && t("settings.channels.stopped")}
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
