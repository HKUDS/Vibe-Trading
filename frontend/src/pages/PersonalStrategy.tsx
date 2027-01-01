import { JournalEvidence, journalLabel } from "@/components/portfolio/JournalEvidence";
import { AttributionError } from "@/components/portfolio/SessionAttribution";
import { ShadowEvidence } from "@/components/portfolio/ShadowEvidence";
import { shadowFigure, shadowWarning } from "@/lib/shadowComparison";
import { ExecutionComparison } from "@/components/portfolio/ExecutionComparison";
import { LinkResearch } from "@/components/projects/LinkResearch";
import { ReturnPeriods, ShadowPeriods } from "@/components/portfolio/ReturnPeriods";
import { JournalImport } from "@/components/portfolio/JournalImport";
import { JournalAttribution, JournalWarning } from "@/components/portfolio/JournalAttribution";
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
  const [loaded, setLoaded] = useState(false);
  const [rows, setRows] = useState<PersonalVersion[]>([]);
  const [version, select] = useState("");
  const [result, show] = useState<PersonalResult>();
  const [test, setTest] = useState<PersonalResult>();
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const usable = rows.filter(r => !r.error);
  const current = usable.find((r) => r.version === version);
  const model = current?.model;
  const firstReason = current?.quarters[0]?.reason;
  const fundingError = firstReason?.startsWith("journal_nonpositive_capital:") &&
    current?.quarters.every(q => q.reason === firstReason) ? firstReason : null;
  const latest = rows.find((r) => r.source_id === current?.source_id);
  const opening = latest?.opening;
  useEffect(() => {
    let valid = true;
    personalApi
      .list()
      .then((items) => {
        if (valid) {
          setRows(items);
          setLoaded(true);
          select(items.find(r => !r.error)?.version ?? "");
        }
      })
      .catch((e) => {
        if (valid) fail(e.message);
      });
    return () => {
      valid = false;
    };
  }, []);
  async function evaluate(action: "review" | "backtest") {
    if (!current) return;
    wait(true);
    fail("");
    try {
      const response = await personalApi.execute({
        action,
        source_id: current.source_id,
        version,
        ...(action === "backtest" ? { robustness: true } : {}),
      });
      if (action === "review") show(response);
      else setTest(response);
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
      <JournalWarning rows={rows} />
      {loaded && <JournalImport key={version} latest={latest?.error ? undefined : latest} busy={busy} onBusy={wait}
        onSaved={(items, saved) => {
          setRows(items);
          select(saved);
          setTest(undefined);
          show(undefined);
          fail("");
        }} />}
      {!usable.length ? (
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
                setTest(undefined);
                show(undefined);
                fail("");
              }}
            >
              {usable.map((r, index) => (
                <option key={r.version} value={r.version}>
                  {journalLabel(r, index, t)}{" "}
                  {!r.model && t("paper.insufficient")}
                </option>
              ))}
            </select>
          </label>
          {current && <JournalEvidence row={current} />}
          {current && <JournalAttribution version={current.version} />}
          {fundingError ? (
            <p role="alert" className="text-warning">
              <AttributionError message={fundingError} />
            </p>
          ) : current && (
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
                <button onClick={() => evaluate("review")}>{t("paper.review")}</button>
                <button onClick={() => evaluate("backtest")}>{t("paper.journalBacktest")}</button>
                {[
                  t("paper.validate"),
                  t("paper.fromRun"),
                  ...(latest?.error ? [] : [t("paper.track")]),
                ].map((text) => (
                  <Link
                    key={text}
                    to="/"
                    state={{
                      paperDraft:
                        text +
                        " · " +
                        JSON.stringify({
                          ...(text === t("paper.track") ? {automatic:false} : {}),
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
              {test?.version === version && test.metrics && test.run_id && test.report_sha256 && (
                <section className="space-y-3 rounded-lg border border-border p-4" aria-live="polite">
                  <h3 className="font-medium">
                    {t("paper.journalBacktest")} · <bdi>{test.start} – {test.end}</bdi>
                  </h3>
                  <dl className="grid grid-cols-3 gap-2 tabular-nums">
                    <div><dt>{t("compare.totalReturn")}</dt><dd>{pct(test.metrics.total_return)}</dd></div>
                    <div><dt>{t("compare.maxDrawdown")}</dt><dd>{pct(test.metrics.max_drawdown)}</dd></div>
                    <div><dt>{t("compare.trades")}</dt><dd>{test.metrics.total_trades}</dd></div>
                  </dl>
                  {test.variants?.map((v) => (
                    <p key={v.hold} className="text-sm text-muted-foreground">
                      {t("paper.hold")} {v.hold} · {t("compare.totalReturn")} {pct(v.metrics.total_return)}
                    </p>
                  ))}
                  <div className="flex flex-wrap items-center gap-4">
                    <Link className="text-primary" to={`/runs/${test.run_id}?report_sha256=${test.report_sha256}`}>
                      {t("reports.fullReport")} →
                    </Link>
                    <LinkResearch key={test.run_id} evidence={{ run_id: test.run_id, report_sha256: test.report_sha256 }} />
                  </div>
                </section>
              )}
              {result?.version === version && result.windows && (
                <section className="space-y-3" aria-live="polite">
                  <p className="text-sm text-muted-foreground">{t("paper.overlap")}</p>
                  {result.windows.map((w) => (
                    <div key={w.test_end} className="space-y-2 border-t border-border pt-3">
                      <h3 className="font-medium"><bdi>{w.test_start} – {w.test_end}</bdi></h3>
                      <div className="grid gap-4 md:grid-cols-2">
                        {(["real", "paper"] as const).map((side) => {
                          const value = w[`${side}_return`];
                          return <div className="min-w-0" key={side}>
                            <h4 className="text-sm font-medium">
                              {t(side === "real" ? "paper.real" : "paper.title")}
                              {value != null && <bdi className="ms-2 tabular-nums">{pct(value)}</bdi>}
                            </h4>
                            <ReturnPeriods periods={w[`${side}_periods`]} />
                          </div>;
                        })}
                      </div>
                    </div>
                  ))}
                </section>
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
  const { t, i18n } = useTranslation();
  const points = [{ real: 0, paper: 0 }, ...c.curve.flatMap(({ real, paper }) =>
    real == null || paper == null ? [] : [{ real, paper }],
  )];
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
        {t(c.activity_source === "journal" ? "casebook.asRecorded" : "paper.real")} · {c.real_through}
        {c.journal_version && <> · <bdi>{c.journal_version.slice(0, 10)}</bdi></>}
        {" / "}{t("paper.shadow")} ·{" "}
        {c.paper_through ?? "—"} · {c.version.slice(0, 10)}
      </p>
      <ShadowEvidence data={c} />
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
              {t("paper.real")} {shadowFigure(last.real, "return", i18n.language)}
            </span>{" "}
            ·{" "}
            <span className="text-primary">
              {t("paper.shadow")} {shadowFigure(last.paper, "return", i18n.language)}
            </span>{" "}
            · {t("paper.gap")} {shadowFigure(c.difference_pp, "pp", i18n.language)}
          </p>
        </>
      )}
      <ShadowPeriods data={c} />
      {(c.difference_pp !== null || c.real_periods) && (
        <>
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
              {shadowFigure(c.risk.real.max_drawdown, "return", i18n.language)} / {shadowFigure(c.risk.paper.max_drawdown, "return", i18n.language)}
            </p>
          )}
          <ExecutionComparison comparison={c} />
        </>
      )}
      {c.reason && <p>{t(shadowWarning(c.reason, c.evidence_break), { date: c.evidence_break?.date ?? "" })}</p>}
      <p className="text-muted-foreground">{t("paper.independent")}</p>
    </section>
  );
}
