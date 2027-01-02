import { ReturnPeriods } from "@/components/portfolio/ReturnPeriods";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import type { PaperPerformance, ProjectDetail } from "@/lib/api";

export function BasketWarning({ day }: { day?: string }) {
  const { t } = useTranslation();
  return day ? <p className="break-normal text-warning">{t("projects.paperBasketGap")} · <time dateTime={day}>{day}</time></p> : null;
}

export function PaperResults({ record }: { record: PaperPerformance }) {
  const { t, i18n } = useTranslation();
  const issue = record.performance_gap;
  if (issue) {
    const reason = issue === "invalid" ? t("portfolio.comparison.invalidClose")
      : issue === "pending" ? t("portfolio.comparison.pending")
      : issue === "excluded" ? t("paper.excluded")
      : issue === "nonpositive_base" ? t("paper.nonpositiveBase")
      : t("projects.missingSession");
    return <p className="break-normal text-xs text-warning">
      {t("projects.performanceGap")} · <bdi>{record.performance_gap_date}</bdi> · {reason}
    </p>;
  }
  if (record.basket_version_gap || !record.performance_start) return null;
  if (record.paper_periods?.length) return <div className="mt-1 min-w-0 text-xs">
    {t("projects.fromClose")} <bdi>{record.performance_start}</bdi>
    <ReturnPeriods periods={record.paper_periods} />
  </div>;
  if (!record.paper_return?.trim() || !record.paper_drawdown?.trim()) return null;
  const result = Number(record.paper_return);
  const drawdown = Number(record.paper_drawdown);
  if (!Number.isFinite(result) || !Number.isFinite(drawdown)) return null;
  const percent = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 2 });
  return <p className="mt-1 break-normal text-xs tabular-nums">
    {t("projects.fromClose")} <bdi>{record.performance_start}</bdi>
    {" · "}{t("runDashboard.kpiTotalReturn")} <bdi>{percent.format(result)}</bdi>
    {" · "}{t("runDashboard.kpiMaxDrawdown")} <bdi>{percent.format(drawdown)}</bdi>
  </p>;
}

export function ResearchRecords({ detail }: { detail: ProjectDetail }) {
  const { t } = useTranslation();
  if (!detail.research?.length) return null;
  return (
    <section className="rounded-xl border bg-card p-4">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-medium">{t("projects.evidenceTrail")}</h2>
        {detail.project.status === "active" && (
          <Link
            className="text-sm text-primary"
            to={`/scheduled?project=${encodeURIComponent(detail.project.project_id)}`}
          >
            {t("projects.review")}
          </Link>
        )}
      </div>
      <ul className="divide-y">
        {detail.research.map((r, index) => {
          const id = r.kind === "study" ? r.study_id : r.kind === "paper" ? r.account_id : r.run_id;
          const digest = r.version || r.report_sha256;
          const run = encodeURIComponent(r.run_id ?? "");
          const pin = r.report_sha256 ? "report_sha256=" + encodeURIComponent(r.report_sha256) : "";
          const idea = detail.ideas.find((i) => i.idea_id === r.entry_id);
          const origin =
            r.kind === "run" && pin && detail.project.status === "active"
              ? "&project=" +
                encodeURIComponent(detail.project.project_id) +
                (idea ? "&idea=" + encodeURIComponent(idea.idea_id) : "")
              : "";
          const attachment =
            r.binding_id && r.version
              ? "&binding=" + encodeURIComponent(r.binding_id) + "&version=" + encodeURIComponent(r.version)
              : "";
          const note = detail.notes?.find((n) => n.note_id === r.entry_id);
          const label = t(
            r.kind === "study"
              ? "researchLab.title"
              : r.kind === "paper"
                ? "paper.title"
                : "reports.fullReport",
          );
          return (
            <li key={index} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
              <div className="min-w-0">
                <span className="font-medium">{label}</span>
                {idea && <span> · {idea.title}</span>}
                {note && <span> · {note.subject}</span>}
                <div className="break-all text-xs text-muted-foreground">
                  {r.linked_at.slice(0, 10)}
                  <details className="mt-1">
                    <summary className="cursor-pointer">{t("projects.col_detail")}</summary>
                    <code>{id || r.run_id}</code>
                    {r.available && r.replay_files != null && (
                      <span>
                        {" "}
                        · {t("researchLab.replayInputs")} ·{" "}
                        {t("projects.checkedFiles", { total: r.replay_files })}
                      </span>
                    )}
                    {r.available && r.factor_audit && (
                      <span>
                        {" "}
                        · {t("researchLab.auditInputs")} ·{" "}
                        {r.audit_files != null
                          ? t("projects.checkedFiles", { total: r.audit_files })
                          : t("projects.recheck.no_baseline")}
                      </span>
                    )}
                    {r.available && !r.factor_audit && r.replay_files == null && r.checked_files != null && (
                      <span>
                        {" "}
                        ·{" "}
                        {r.checked_files > 0
                          ? t("projects.checkedFiles", { total: r.checked_files })
                          : t("projects.reportOnly")}
                      </span>
                    )}
                    {digest && <code className="block">{digest}</code>}
                  </details>
                </div>
                {r.launch_matches === false && (
                  <p className="mt-1 text-xs text-warning">{t("projects.launchChanged")}</p>
                )}
                {r.available && r.kind === "paper" && r.confirmed_sessions != null && (
                  <p className="mt-1 text-xs text-muted-foreground">
                    {t("projects.paperCloses", { total: r.confirmed_sessions })}
                    {r.confirmed_through && (
                      <>
                        {" "}
                        · {t("paper.through")}{" "}
                        <time dateTime={r.confirmed_through}>{r.confirmed_through}</time>
                      </>
                    )}
                  </p>
                )}
                {r.available && r.kind === "paper" && <BasketWarning day={r.basket_version_gap} />}
                {r.available && r.kind === "paper" && <PaperResults record={r} />}
              </div>
              {r.available && id ? (
                <div className="flex flex-wrap gap-4 text-xs text-primary">
                  {(r.kind === "run" || (r.kind === "paper" && run && r.report_sha256)) && (
                    <Link to={`/runs/${run}${pin ? "?" + pin : ""}`} title={r.report_sha256}>
                      {t("reports.fullReport")}
                    </Link>
                  )}
                  {r.kind !== "paper" && r.has_lab_prices !== false && (
                    <Link
                      to={
                        r.kind === "study"
                          ? `/research-lab?job=${encodeURIComponent(id)}${pin ? "&" + pin : ""}`
                          : `/research-lab?run=${run}${pin ? "&" + pin : ""}`
                      }
                    >
                      {t("researchLab.title")}
                    </Link>
                  )}
                  {r.kind !== "study" && (
                    <Link
                      to={
                        r.kind === "paper"
                          ? `/paper-trading?account=${encodeURIComponent(id)}${attachment}`
                          : `/paper-trading?run=${run}${pin ? "&" + pin : ""}${origin}`
                      }
                    >
                      {t("paper.title")}
                    </Link>
                  )}
                </div>
              ) : (
                <span className="text-xs text-warning">{t("projects.changedEvidence")}</span>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
