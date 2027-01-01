import { displayDate } from "./researchInputs";
import { ResearchBook } from "./ResearchBook";
import { useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { AlertTriangle, Loader2, X } from "lucide-react";
import { api, type IdeaDetail } from "@/lib/api";
import { errorText, numericMetrics, runReference } from "@/lib/projects";
import { MetricsCard } from "@/components/chat/MetricsCard";
import { LifecycleBadge, StageBadge } from "./badges";

const percent = (value: unknown) => typeof value === "number" && Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : "—";
const decimal = (value: unknown) => typeof value === "number" && Number.isFinite(value) ? value.toFixed(3) : "—";
const text = (value: unknown) => value === null || value === undefined || value === "" ? "—" : String(value);

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2 border-t pt-4">
      <h3 className="text-sm font-medium">{title}</h3>
      {children}
    </section>
  );
}

function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead><tr>{head.map((label) => <th key={label} className="border-b p-2 text-start font-medium">{label}</th>)}</tr></thead>
        <tbody>{rows.map((cells, index) => <tr key={index} className="border-b last:border-0">{cells.map((cell, column) => <td key={column} className="p-2 align-top">{cell}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}

export function IdeaPanel({ ideaId, onClose, onChanged }: { ideaId: string; onClose: () => void; onChanged: () => void }) {
  const { t } = useTranslation();
  const [detail, setDetail] = useState<IdeaDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [changing, setChanging] = useState(false);

  useEffect(() => {
    let active = true;
    api.getProjectIdea(ideaId)
      .then((result) => { if (active) setDetail(result); })
      .catch((err) => { if (active) setError(errorText(err, t("projects.loadError"))); });
    return () => { active = false; };
  }, [ideaId, t]);

  async function setLifecycle(action: "enable" | "disable") {
    setChanging(true);
    setError(null);
    setNotice(null);
    try {
      await api.setIdeaLifecycle(ideaId, action, reason.trim() || undefined);
      const next = await api.getProjectIdea(ideaId);
      setDetail(next);
      setReason("");
      setNotice(t("projects.lifecycleChanged", { lifecycle: t(`projects.lifecycle_${action === "enable" ? "active" : "disabled"}`) }));
      onChanged();
    } catch (err) {
      setError(errorText(err, t("projects.saveError")));
    } finally {
      setChanging(false);
    }
  }

  const idea = detail?.idea;
  const evidenceRows = detail?.evidence?.rows ?? [];
  return (
    <section
      aria-label={idea?.title ?? t("projects.ideas")}
      className="min-w-0 space-y-4 rounded-lg border bg-card p-4"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs text-muted-foreground">{idea ? t(`projects.kind_${idea.kind}`) : null}</p>
          <h2 className="font-medium">{idea?.title ?? t("projects.ideas")}</h2>

        </div>
        <button type="button" onClick={onClose} aria-label={t("projects.close")} className="rounded p-1 text-muted-foreground hover:bg-muted"><X className="h-4 w-4" aria-hidden /></button>
      </div>
      {error && <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-2 text-sm text-destructive">{error}</p>}
      {notice && <p role="status" className="rounded-md border border-success/40 bg-success/10 p-2 text-sm">{notice}</p>}
      {!detail && !error && <div className="flex justify-center p-6"><Loader2 className="h-5 w-5 animate-spin" aria-hidden /></div>}
      {idea && detail && (
        <>
          <div className="flex flex-wrap items-center gap-1.5">
            <StageBadge stage={idea.stage} />
            {idea.lifecycle && <LifecycleBadge lifecycle={idea.lifecycle} />}
            {idea.universe && <span className="text-xs text-muted-foreground">{idea.universe}</span>}
          </div>
          {idea.thesis && <p className="whitespace-pre-wrap text-sm">{idea.thesis}</p>}
          {(idea.kind === "hypothesis" || idea.kind === "strategy") && <Link className="text-sm text-primary underline" to={"/portfolio?idea=" + encodeURIComponent(idea.idea_id) + "#review"}>{t("portfolioReview.title")}</Link>}
          <ResearchBook key={idea.idea_id} idea={idea} changed={onChanged} />
          {idea.signal_definition && (
            <div className="text-sm"><p className="text-xs text-muted-foreground">{t("projects.signalDefinition")}</p><p className="whitespace-pre-wrap">{idea.signal_definition}</p></div>
          )}
          {idea.lifecycle === "disabled" && idea.disabled_reason && (
            <p className="text-xs text-muted-foreground">{t("projects.disabledReason", { reason: idea.disabled_reason })}</p>
          )}

          {idea.kind !== "hypothesis" && (
            <Section title={t("projects.lifecycle")}>
              <p className="text-xs text-muted-foreground">{t("projects.lifecycleHint")}</p>
              <div className="flex flex-wrap items-end gap-2">
                <label className="min-w-[12rem] flex-1 text-xs text-muted-foreground">{t("projects.reason")}
                  <input className="mt-1 w-full rounded-md border bg-background px-3 py-1.5 text-sm text-foreground" value={reason} maxLength={2000}
                    placeholder={t("projects.reasonPlaceholder")} onChange={(event) => setReason(event.target.value)} />
                </label>
                <button type="button" disabled={changing || idea.lifecycle === "active"} onClick={() => void setLifecycle("enable")}
                  className="rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-50">{t("projects.enable")}</button>
                <button type="button" disabled={changing || idea.lifecycle === "disabled"} onClick={() => void setLifecycle("disable")}
                  className="rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-50">{t("projects.disable")}</button>
              </div>
            </Section>
          )}

          {!!detail.runs.length && (
            <details className="border-t pt-3">
              <summary className="cursor-pointer text-sm font-medium">
                {t("projects.linkedRuns")} · {detail.runs.length}
              </summary>
              {detail.runs.length === 0 ? (
                <p className="text-sm text-muted-foreground">{t("projects.noRuns")}</p>
              ) : (
                <ul className="space-y-3">
                  {detail.runs.map((link, index) => {
                    const ref = runReference(link.run);
                    const metrics = numericMetrics(link.metrics);
                    const base = link.study_id
                      ? `/research-lab?job=${encodeURIComponent(link.study_id)}`
                      : ref.runId
                        ? `/runs/${encodeURIComponent(ref.runId)}`
                        : null;
                    const target =
                      base && link.report_sha256
                        ? base +
                          (link.study_id ? "&" : "?") +
                          "report_sha256=" +
                          encodeURIComponent(link.report_sha256)
                        : base;
                    return (
                      <li key={`${ref.label}-${index}`} className="space-y-2 rounded-md border p-3">
                        {target && link.available !== false ? (
                          <Link className="font-mono text-xs text-primary underline" to={target}>
                            {ref.label}
                          </Link>
                        ) : (
                          <span className="font-mono text-xs">{ref.label}</span>
                        )}
                        {link.launch_matches === false && (
                          <p className="text-xs text-warning">{t("projects.launchChanged")}</p>
                        )}
                        {link.available === false && (
                          <p className="text-xs text-warning">{t("projects.changedEvidence")}</p>
                        )}
                        {link.available !== false && Object.keys(metrics).length > 0 && (
                          <MetricsCard metrics={metrics} compact />
                        )}
                        {link.notes && <p className="text-xs text-muted-foreground">{link.notes}</p>}
                        {link.available !== false && link.validation && (
                          <details className="text-xs">
                            <summary className="cursor-pointer text-muted-foreground">
                              {t("projects.validation")}
                            </summary>
                            <pre className="mt-1 overflow-auto whitespace-pre-wrap rounded bg-muted/40 p-2">
                              {JSON.stringify(link.validation, null, 2)}
                            </pre>
                          </details>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </details>
          )}

          {detail.governance && (
            <Section title={t("projects.governance")}>
              <p className="text-sm">{t(detail.governance.registered ? "projects.governanceRegistered" : "projects.governanceUnregistered")}</p>
              {detail.governance.four_eyes_violation && (
                <p className="flex items-center gap-1 text-sm text-warning"><AlertTriangle className="h-4 w-4" aria-hidden />{t("projects.fourEyesViolation")}</p>
              )}
              {detail.governance.note && detail.governance.registered && (
                <p className="text-xs text-muted-foreground">{detail.governance.note}</p>
              )}
              {(detail.governance.registered || idea.validation_status !== "unvalidated") && (
                <p className="text-xs text-muted-foreground">
                  {t("projects.validationStatus")} · {idea.validation_status}
                </p>
              )}
            </Section>
          )}

          {detail.bench_history && detail.bench_history.length > 0 && (
            <Section title={t("projects.benchHistory")}>
              <Table
                head={[t("projects.col_date"), t("projects.col_type"), t("projects.col_category"), t("projects.col_sharpe"), t("compare.annualizedReturn"), t("projects.col_drawdown"), t("projects.col_ic"), t("projects.col_ir")]}
                rows={detail.bench_history.map((bench) => [
                  <>{displayDate(bench.created_at)}{bench.launch_matches === false &&
                    <span className="block text-warning">{t("projects.launchChanged")}</span>}</>,
                  bench.bench_type === "manual" ? t("alphaRun.manual") : text(bench.bench_type), text(bench.category), decimal(bench.sharpe),
                  percent(bench.annual_return), percent(bench.max_drawdown), decimal(bench.ic_mean), decimal(bench.ir),
                ])}
              />
            </Section>
          )}

          {detail.decay_history && detail.decay_history.length > 0 && (
            <Section title={t("projects.decayHistory")}>
              <Table
                head={[t("projects.col_date"), t("projects.col_signal"), t("projects.col_icRatio"), t("projects.col_ir"), t("projects.col_warnings"), t("projects.col_detail")]}
                rows={detail.decay_history.map((snapshot) => [
                  <>{text(snapshot.created_at)}{snapshot.definition_matches !== true &&
                    <p className="text-xs text-warning">{t(snapshot.definition_matches === false
                      ? "projects.scanChanged" : "projects.scanUnknown")}</p>}</>, text(snapshot.decay_signal), decimal(snapshot.ic_ratio), decimal(snapshot.rolling_ir),
                  String(snapshot.consecutive_warnings ?? 0), text(snapshot.detail),
                ])}
              />
            </Section>
          )}

          {detail.evidence && (
            <Section title={t("projects.regimeEvidence")}>
              {detail.evidence.lifecycle_note && <p className="text-xs text-warning">{detail.evidence.lifecycle_note}</p>}
              {evidenceRows.length === 0 ? <p className="text-sm text-muted-foreground">{t("projects.noEvidence")}</p> : (
                <Table
                  head={[t("projects.col_regime"), t("projects.col_trades"), t("projects.col_return"), t("projects.col_excess"), t("projects.col_sharpe"), t("projects.col_drawdown"), t("projects.col_quality"), t("projects.col_decay"), t("projects.col_warnings")]}
                  rows={evidenceRows.map((row) => [
                    <>{text(row.regime)}{row.definition_matches === false &&
                      <p className="text-xs text-warning">{t("projects.scanChanged")}</p>}</>, String(row.trades_in_regime ?? "—"), percent(row.return_in_regime), percent(row.excess_in_regime),
                    decimal(row.sharpe_in_regime), percent(row.max_drawdown_in_regime), text(row.evidence_quality), text(row.decay_status),
                    (row.warnings ?? []).length ? <ul className="space-y-1">{row.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul> : "—",
                  ])}
                />
              )}
            </Section>
          )}
        </>
      )}
    </section>
  );
}
