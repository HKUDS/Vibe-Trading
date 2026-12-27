import { DeskMarkdown } from "@/components/desk/DeskMarkdown";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { shortTitle,displayDate } from "./researchInputs";
import { NoteResearch } from "./ResearchResults";
import { StageBadge } from "./badges";
import { BasketWarning, PaperResults } from "./ResearchRecords";
import { WeightBreakdown, WeightChange } from "@/components/portfolio/WeightBreakdown";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { AlertTriangle, Download, Loader2, X } from "lucide-react";
import { api, ApiError, type ExportFormat, type NoteComparison, type NoteDetail } from "@/lib/api";
import { downloadExport, errorText, evidenceFromText } from "@/lib/projects";

const field = "mt-1 w-full rounded-md border bg-background px-3 py-2 text-sm text-foreground";
const button = "inline-flex items-center gap-1 rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-50";

function InvestigationEvidence({ record, check }: {
  record: Record<string, unknown>;
  check?: NoteDetail["investigation_check"];
}) {
  const { t, i18n } = useTranslation();
  if (record?.kind !== "investigation" || typeof record.ticket_id !== "string") return null;
  const fieldLabels = new Map([
    ["symbol", t("runDetail.symbol")], ["start", t("reports.startDate")], ["end", t("reports.endDate")],
    ["model", t("agent.model")], ["tools", t("inbox.progress")], ["trigger", t("inbox.topic")],
    ["weight_change", t("portfolio.changes.weight")], ["variants", t("reports.badge")],
    ["parent_ticket_id", t("inbox.source")],
  ]);
  const trigger = record.trigger as Record<string, unknown> | undefined;
  const tools = Array.isArray(record.tools) ? record.tools.filter(tool => typeof tool === "string") : [];
  return <div className="space-y-1 break-words border-s-2 border-primary/40 ps-3 text-xs">
    <div className="flex flex-wrap items-center gap-2">
      <strong>{t("inbox.agent")}</strong>
      {typeof record.model === "string" && <bdi>{record.model}</bdi>}
      {typeof record.start === "string" && typeof record.end === "string" &&
        <bdi className="text-muted-foreground">{record.start} → {record.end}</bdi>}
    </div>
    {check && <>
      <p className={check.receipt === "matches" ? "text-muted-foreground" : "text-warning"}>
        {t("projects.inboxReceipt")} · {t(`projects.recheck.${check.receipt}`)}
      </p>
      {check.note_text && <p className={check.note_text === "matches" ? "text-muted-foreground" : "text-warning"}>
        {t("projects.investigationText")} · {t(`projects.recheck.${check.note_text}`)}
      </p>}
      {check.details && <p className={check.details === "matches" ? "text-muted-foreground" : "text-warning"}>
        {t("projects.investigationDetails")} · {t(`projects.recheck.${check.details}`)}
        {check.details === "changed" && check.changed_fields?.map(key =>
          <span className="ms-2 font-medium" key={key}>{fieldLabels.get(key) ?? t("runDetail.positions.rest")}</span>
        )}
      </p>}
      {check.prior_receipts && <p className={check.prior_receipts === "matches" ? "text-muted-foreground" : "text-warning"}>
        {t("projects.priorReceipts")} · {t(`projects.recheck.${check.prior_receipts}`)}
      </p>}
      {check.market_files && <p className={check.market_files === "matches" ? "text-muted-foreground" : "text-warning"}>
        {t("projects.marketFiles")} · {t(`projects.recheck.${check.market_files}`)}
      </p>}
      {check.snapshots && <p className={check.snapshots === "matches" ? "text-muted-foreground" : "text-warning"}>
        {t("projects.weightSnapshots")} · {t(`projects.recheck.${check.snapshots}`)}
      </p>}
      {check.reports.map(({ status, run_id: run, report_sha256: digest, checked_files: count }, index) => {
        const linked = status === "matches" && run && /^[a-zA-Z0-9_-][a-zA-Z0-9_.-]*$/.test(run)
          && digest && /^[a-f0-9]{64}$/.test(digest);
        return <div key={index} className="flex flex-wrap items-baseline gap-x-2">
          <span>{t("reports.fullReport")}</span>
          {linked
            ? <Link className="break-all text-primary underline" to={`/runs/${run}?report_sha256=${digest}`}>{run}</Link>
            : <bdi className="break-all">{run}</bdi>}
          <span className={status === "matches" ? "text-muted-foreground" : "text-warning"}>
            {t(`projects.recheck.${status}`)}
          </span>
          {status === "matches" && count != null &&
            <span>{count ? t("projects.checkedFiles", { total: count }) : t("projects.reportOnly")}</span>}
        </div>;
      })}
    </>}
    {typeof trigger?.topic === "string" && typeof trigger.value === "number" &&
      <p>{t("inbox.topic")} · {trigger.topic === "portfolio_units" && trigger.source === "local"
        ? t("portfolio.changes.unitsSignal")
        : trigger.topic === "portfolio_opposing" && trigger.source === "local"
        ? t("portfolio.changes.opposing")
        : trigger.topic === "portfolio_weight_pp" && trigger.source === "local"
        ? <>{t("portfolio.changes.weight")} <WeightChange value={trigger.value} /></>
        : <>{trigger.topic} <bdi className="font-medium">
          {trigger.value.toLocaleString(i18n.language, { maximumFractionDigits: 8, signDisplay: "exceptZero" })}
        </bdi></>}</p>}
    {trigger?.topic === "portfolio_weight_pp" && trigger.source === "local" &&
      <WeightBreakdown effects={record.weight_effects} observed={trigger.value} />}
    {tools.length > 0 && <p>{t("inbox.progress")} · <bdi>{tools.join(" · ")}</bdi></p>}
  </div>;
}

function ChangedSections({ names }: { names?: string[] }) {
  const { t } = useTranslation();
  const sections = ["sessions", "targets", "nav", "holdings", "orders", "fills", "corporate", "transfers", "baskets"] as const;
  const changed = sections.filter(name => names?.includes(name));
  if (!changed.length) return null;
  return <p className="break-normal text-warning">
    {changed.map(name => t(`projects.paperChanges.${name}`)).join(" · ")}
  </p>;
}

function FiledPaperComparison({ comparison }: { comparison: NoteComparison }) {
  const { t } = useTranslation();
  if (!comparison.paper_comparison?.length) return null;
  return <section className="space-y-3 text-xs">
    <h4 className="font-medium">{t("projects.paperComparison.title")}</h4>
    {comparison.paper_comparison.map(row => (
      <div key={row.edge_id} className="space-y-2 border-s-2 border-primary/40 ps-3">
        <div className="grid gap-3 sm:grid-cols-2">
          {(["from", "to"] as const).map(key => {
            const side = row[key];
            return <div key={key} className="min-w-0 space-y-1">
              <div className="break-all font-medium"><bdi>{`r${comparison[key].revision_number}`}</bdi>
                {side?.run_id && <> · <bdi>{side.run_id}</bdi></>}</div>
              {side ? <>
                <p className="text-muted-foreground">{t("projects.paperVersion")} · <code dir="ltr" title={side.version}>{side.version.slice(0, 12)}</code></p>
                {!side.available_at_filing ? <p className="text-warning">{t("projects.changedAtFiling")}</p>
                  : side.confirmed_sessions != null && <p>{t("projects.paperCloses", { total: side.confirmed_sessions })}
                    {side.confirmed_through && <> · {t("paper.through")} <bdi>{side.confirmed_through}</bdi></>}</p>}
                <BasketWarning day={side.basket_version_gap} />
                <PaperResults record={side} />
              </> : "—"}
            </div>;
          })}
        </div>
        <p className={["changed", "rebound", "unavailable"].includes(row.status) ? "text-warning" : "text-muted-foreground"}>
          {row.status === "extended" ? t("projects.paperAdded", { revision: comparison.from.revision_number, total: row.new_confirmed_sessions })
            : row.status === "changed" ? t("projects.paperHistoryChanged", { revision: comparison.from.revision_number })
            : row.status === "unavailable" ? t("projects.changedAtFiling")
            : t(`projects.paperComparison.${row.status}`)}
        </p>
        <ChangedSections names={row.changed_sections} />
      </div>
    ))}
  </section>;
}

export function NotePanel({ noteId, projectId, onClose, onChanged }: { noteId: string; projectId: string; onClose: () => void; onChanged: () => void }) {
  const { t, i18n } = useTranslation();
  const [detail, setDetail] = useState<NoteDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [exporting, setExporting] = useState<ExportFormat | null>(null);
  const [compareFrom, setCompareFrom] = useState(0);
  const [compareTo, setCompareTo] = useState(0);
  const [comparison, setComparison] = useState<NoteComparison | null>(null);
  const [comparing, setComparing] = useState(false);
  const [comparisonExporting, setComparisonExporting] = useState<ExportFormat | null>(null);
  const [revising, setRevising] = useState(false);
  const comparisonRequest = useRef(0);

  const pinned = noteId.includes("@");
  const series = detail?.note.note_id ?? noteId;
  function show(result: NoteDetail) {
    resetComparison();
    setDetail(result);
    const numbers = result.revisions.map((revision) => revision.revision_number);
    const selected = numbers.indexOf(result.note.revision_number);
    setCompareTo(numbers[selected === 0 ? numbers.length - 1 : selected] ?? 0);
    // Filing retries can append after a newer review or an intervening draft.
    // Prefer a verified common baseline over the adjacent revision.
    const baselines = new Set(result.note.review_links?.flatMap(link => {
      const number = link.compared_revision;
      return link.kind === "paper" && number && number < result.note.revision_number && link.compared_identity
        && result.revisions.some(r => r.revision_number === number && r.identity_hash === link.compared_identity)
        ? [number] : [];
    }));
    setCompareFrom(baselines.size === 1 ? [...baselines][0] : numbers[selected - 1] ?? numbers[0] ?? 0);
  }

  useEffect(() => {
    let active = true;
    api.getProjectNote(noteId)
      .then((result) => {
        if (!active) return;
        if (result.note.project_id !== projectId ||
            (pinned && `${result.note.revision_id}@${result.note.identity_hash}` !== noteId)) {
          throw new Error(t("projects.reviewUnavailable"));
        }
        show(result);
      })
      .catch((err) => { if (active) setError(pinned ? t("projects.reviewUnavailable") : errorText(err, t("projects.loadError"))); });
    return () => { active = false; comparisonRequest.current += 1; };
  }, [noteId, projectId, pinned, t]);

  function resetComparison() {
    comparisonRequest.current += 1;
    setComparing(false);
    setComparisonExporting(null);
    setComparison(null);
  }

  async function compare() {
    const id = ++comparisonRequest.current;
    setComparisonExporting(null);
    setComparing(true);
    setComparison(null);
    setError(null);
    try {
      const from = revisions.find(r => r.revision_number === compareFrom)?.identity_hash;
      const to = revisions.find(r => r.revision_number === compareTo)?.identity_hash;
      if (!from || !to) throw new Error(t("projects.reviewUnavailable"));
      const result = await api.compareProjectNote(series, compareFrom, compareTo, { from_identity: from, to_identity: to });
      const pair = result.comparison;
      if (pair.note_id !== series || pair.from.revision_number !== compareFrom || pair.to.revision_number !== compareTo
          || pair.from.identity_hash !== from || pair.to.identity_hash !== to) {
        throw new Error(t("projects.reviewUnavailable"));
      }
      if (comparisonRequest.current === id) setComparison(result.comparison);
    } catch (err) {
      if (comparisonRequest.current === id) setError(err instanceof ApiError && [404, 422].includes(err.status)
        ? t("projects.reviewUnavailable") : errorText(err, t("projects.compareError")));
    } finally {
      if (comparisonRequest.current === id) setComparing(false);
    }
  }

  async function exportNote(format: ExportFormat) {
    setExporting(format);
    setError(null);
    try {
      downloadExport((await api.exportProjectNote(noteId, format)).export);
    } catch (err) {
      setError(pinned && err instanceof ApiError && [404, 422].includes(err.status)
        ? t("projects.reviewUnavailable") : errorText(err, t("projects.exportError")));
    } finally {
      setExporting(null);
    }
  }

  async function exportComparison(format: ExportFormat) {
    if (!comparison) return;
    const id = comparisonRequest.current;
    setComparisonExporting(format);
    setError(null);
    try {
      const result = await api.exportProjectNoteComparison(series, compareFrom, compareTo, format, {
        from_identity: comparison.from.identity_hash, to_identity: comparison.to.identity_hash,
      });
      if (id === comparisonRequest.current) downloadExport(result.export);
    } catch (err) {
      if (id === comparisonRequest.current) setError(err instanceof ApiError && [404, 422].includes(err.status)
        ? t("projects.reviewUnavailable") : errorText(err, t("projects.exportError")));
    } finally {
      if (id === comparisonRequest.current) setComparisonExporting(null);
    }
  }

  const note = detail?.note;
  const checks = detail?.review_checks;
  const revisions = detail?.revisions ?? [];
  function verifiedBaseline(number?: number, identity?: string) {
    if (!number || !identity || !note || number >= note.revision_number) return undefined;
    return revisions.find(r => r.revision_number === number && r.identity_hash === identity);
  }
  const hasWarning = Object.values(checks ?? {}).some(check =>
    check.revision_history_incomplete || check.newer_revision || check.launch_matches === false || check.current_stage || (check.idea_status && check.idea_status !== "matches") ||
    check.basket_version_gap || check.performance_gap || (check.status !== "matches" && check.status !== "extended"))
    || note?.review_links?.some(link => link.basket_version_gap || link.performance_gap ||
      (link.compared_revision != null && !verifiedBaseline(link.compared_revision, link.compared_identity)) ||
      (link.launch_sha256 && link.idea_definition_sha256 && link.launch_sha256 !== link.idea_definition_sha256));
  const revisionOption = (number: number) => {
    const revision = revisions.find((entry) => entry.revision_number === number);
    return revision ? `r${revision.revision_number} · ${revision.data_as_of}` : `r${number}`;
  };

  return (
    <section aria-label={note?.subject ?? series.split("@")[0]} className="space-y-4 rounded-lg border bg-card p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="font-medium">{note && shortTitle(note.subject) ? t("casebook."+shortTitle(note.subject),{defaultValue:note.subject}) : note?.subject ?? series.split("@")[0]}</h2>

        </div>
        <button type="button" onClick={onClose} aria-label={t("projects.close")} className="rounded p-1 text-muted-foreground hover:bg-muted"><X className="h-4 w-4" aria-hidden /></button>
      </div>
      {error && <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-2 text-sm text-destructive">{error}</p>}
      {notice && <p role="status" className="rounded-md border border-success/40 bg-success/10 p-2 text-sm">{notice}</p>}
      {!detail && !error && <div className="flex justify-center p-6"><Loader2 className="h-5 w-5 animate-spin" aria-hidden /></div>}
      {note && (
        <>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
            {pinned && <strong className="text-foreground">{t(detail?.investigation_check ? "projects.investigationNote" : "projects.filedReview")}</strong>}
            <span>{t("casebook.revision")} · {note.revision_number}</span>
            {note.universe && <span>{note.universe}</span>}
            <span>{t("projects.dataAsOf")}: {displayDate(note.data_as_of)}</span>
            <span>{t("projects.verification")}: {note.verification_status === "unverified" ? t("projects.unverified") : note.verification_status}</span>
          </div>
          {!!note.review_links?.length && (
            <details open={hasWarning || undefined} className="min-w-0 rounded-md border p-3 text-xs">
              <summary className="cursor-pointer font-medium">{t("projects.reviewLinks")} · {note.review_links.length}</summary>
              <ul className="mt-2 divide-y">
                {note.review_links.map(link => {
                  const check = checks?.[link.edge_id];
                  const filedIdea = link.idea_id && check?.status !== "invalid_revision" && <div className="mb-2 space-y-1 break-words">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-muted-foreground">{t("projects.filedIdea")}</span>
                        <bdi className="font-semibold">{link.idea_title || link.idea_id}</bdi>
                        {link.idea_stage && <StageBadge stage={link.idea_stage} />}
                        {check?.current_stage && <>
                          <span>{t("projects.currentStage")}</span>
                          <StageBadge stage={check.current_stage} />
                        </>}
                        {(check?.idea_status === "matches" || check?.idea_status === "changed") &&
                          <Link className="text-primary underline" to={`/projects/${encodeURIComponent(projectId)}?idea=${encodeURIComponent(link.idea_id)}`}>
                            {t("projects.openCurrentIdea")}
                          </Link>}
                      </div>
                      {check?.launch_matches === false && <p className="text-warning">{t("projects.launchChanged")}</p>}
                      {check?.idea_status && <p className={check.idea_status === "matches" ? "text-muted-foreground" : "text-warning"}>
                        {t(`projects.ideaCheck.${check.idea_status}`)}
                      </p>}
                    </div>;
                  if (link.kind === "investigation") {
                    const ref = link.project_revision;
                    const status = check?.status;
                    const canOpen = ref && /^note_[0-9a-f]{12}_r[1-9][0-9]*@[a-f0-9]{64}$/.test(ref)
                      && ref.startsWith(link.edge_id + "_r") && status !== "invalid_revision"
                      && check?.current_status !== "invalid_revision";
                    return <li key={link.edge_id} className="space-y-1 break-words py-2">
                      {filedIdea}
                      <p>{t("projects.investigationNote")} · {canOpen
                        ? <Link className="text-primary underline" to={`?note=${encodeURIComponent(ref)}`}>
                            <bdi>{ref.split("@")[0]}</bdi>
                          </Link> : <bdi>{link.edge_id}</bdi>}</p>
                      {link.available_at_filing === false && <p className="text-warning">{t("projects.changedAtFiling")}</p>}
                      {status && <p className={status === "matches" ? "text-muted-foreground" : "text-warning"}>
                        {t(`projects.recheck.${status}`)}
                      </p>}
                      {check?.revision_history_incomplete && canOpen &&
                        <p className="text-warning">{t("projects.incompleteHistory")}</p>}
                      {check?.newer_revision && canOpen &&
                        <Link className="text-primary underline" to={`?note=${encodeURIComponent(link.edge_id)}`}>
                          {t("projects.openLatest")}
                        </Link>}
                    </li>;
                  }
                  const baseline = verifiedBaseline(link.compared_revision, link.compared_identity);
                  const study = link.kind === "study";
                  const label = t(study ? "researchLab.title" : link.kind === "paper" ? "paper.title" : "reports.fullReport");
                  const id = link.run_id;
                  const digest = link.report_sha256 ?? "";
                  const target = check?.status !== "invalid_revision" && id && /^[a-zA-Z0-9_-][a-zA-Z0-9_.-]*$/.test(id) && /^[a-f0-9]{64}$/.test(digest)
                    ? study ? (id.startsWith("study-") ? `/research-lab?job=${id.slice(6)}&report_sha256=${digest}` : null)
                      : `/runs/${id}?report_sha256=${digest}`
                    : null;
                  return <li key={link.edge_id} className="space-y-1 break-all py-2">
                    {filedIdea}
                    <span>{label} · </span>
                    {target ? <Link className="text-primary underline" to={target}>{id}</Link> : <bdi>{id || link.edge_id}</bdi>}
                    {check && <p className={"break-normal " + (
                      check.status === "matches" || check.status === "extended" ? "text-muted-foreground" : "text-warning"
                    )}>{t(`projects.recheck.${check.status}`, { total: check.new_confirmed_sessions })}</p>}
                    <BasketWarning day={check?.basket_version_gap} />
                    {check?.performance_gap && <PaperResults record={check} />}
                    {check?.status === "changed" && <ChangedSections names={check.changed_sections} />}
                    <p className="pt-1 font-medium">{t("projects.filedEvidence")}</p>
                    {link.launch_sha256 && link.idea_definition_sha256 && link.launch_sha256 !== link.idea_definition_sha256 &&
                      <p className="break-normal text-warning">{t("projects.launchAtFiling")}</p>}
                    {link.available_at_filing === false && <p className="text-warning">{t("projects.changedAtFiling")}</p>}
                    {link.available_at_filing && link.replay_files != null &&
                      <p>{t("researchLab.replayInputs")} · {t("projects.checkedFiles", { total: link.replay_files })}</p>}
                    {link.available_at_filing && link.factor_audit &&
                      <p>{t("researchLab.auditInputs")} · {link.audit_files != null
                        ? t("projects.checkedFiles", { total: link.audit_files }) : t("projects.recheck.no_baseline")}</p>}
                    {link.available_at_filing && !link.factor_audit && link.replay_files == null && link.checked_files != null &&
                      <p>{link.checked_files ? t("projects.checkedFiles", { total: link.checked_files }) : t("projects.reportOnly")}</p>}
                    {link.available_at_filing && link.kind === "paper" && link.confirmed_sessions != null &&
                      <p>{t("projects.paperCloses", { total: link.confirmed_sessions })}
                        {link.confirmed_through && <> · {t("paper.through")} <time dateTime={link.confirmed_through}>{link.confirmed_through}</time></>}
                      </p>}
                    {link.available_at_filing && link.kind === "paper" && <PaperResults record={link} />}
                    {link.available_at_filing && link.kind === "paper" && link.confirmed_sha256 && <>
                      {["paper-closes-v2", "paper-closes-v3", "paper-closes-v4"].includes(link.history_schema ?? "") && link.holding_sessions != null &&
                        link.confirmed_sessions != null && link.recorded_fills != null &&
                        <p className={link.holding_sessions < link.confirmed_sessions ? "text-warning" : undefined}>
                          {t("projects.paperCoverage", {
                            held: link.holding_sessions, total: link.confirmed_sessions, fills: link.recorded_fills,
                          })}
                        </p>}
                      {link.recorded_baskets != null && <p>{t("projects.paperChanges.baskets")} · {link.recorded_baskets}</p>}
                      <BasketWarning day={link.basket_version_gap} />
                      {link.history_schema === "paper-closes-v2" &&
                        <p className="text-muted-foreground">{t("projects.paperLegacyOrders")}</p>}
                      {(link.history_schema === "paper-closes-v3" || link.history_schema === "paper-closes-v4") && link.recorded_orders != null &&
                        <p>{t("projects.paperOrderCoverage", { total: link.recorded_orders })}</p>}
                      {link.history_schema === "paper-closes-v4" && link.recorded_corporate_events != null
                        ? <p>{t("projects.paperCorporateCoverage", { total: link.recorded_corporate_events })}</p>
                        : <p className="text-muted-foreground">{t("projects.paperLegacyCorporate")}</p>}
                      {!link.history_schema && <p className="text-muted-foreground">{t("projects.paperLegacyCoverage")}</p>}
                      {link.compared_revision != null && !baseline &&
                        <p className="break-normal text-warning">{t("projects.paperComparison.no_baseline")}</p>}
                      {baseline?.project_revision &&
                        <Link className="block text-primary underline" to={`?note=${encodeURIComponent(baseline.project_revision)}`}>
                          {t("projects.fromRevision")} · {revisionOption(baseline.revision_number)}
                        </Link>}
                      {baseline && (link.confirmed_history_changed
                        ? <p className="break-normal text-warning">{t("projects.paperHistoryChanged", { revision: link.compared_revision })}</p>
                        : link.new_confirmed_sessions != null && <p className="break-normal">{t("projects.paperAdded", {
                          revision: link.compared_revision, total: link.new_confirmed_sessions,
                        })}</p>)}
                      {baseline && link.confirmed_history_changed && <ChangedSections names={link.changed_sections?.split(",")} />}
                      <p className="text-muted-foreground">{t("projects.paperDigest")} · <code>{link.confirmed_sha256}</code></p>
                    </>}
                    <p className="text-muted-foreground">{t("reports.fullReport")} · <code>{digest}</code></p>
                    {link.version && <p>{t("projects.kind_strategy")} · <code>{link.version}</code></p>}
                    {link.attachment_sha256 && <p>{t("projects.paperAttachment")} · <code dir="ltr">{link.attachment_sha256}</code></p>}
                    {link.request_sha256 && <p>{t("projects.studyRequest")} · <code>{link.request_sha256}</code></p>}
                    {link.source_card_sha256 && <p>{t("projects.linkedRuns")} · <code>{link.source_card_sha256}</code></p>}
                  </li>;
                })}
              </ul>
            </details>
          )}
          {note.evidence.map((record, index) => <InvestigationEvidence key={index} record={record} check={detail.investigation_check} />)}
          {note.evidence_missing && <p className="flex items-center gap-1 text-xs text-warning"><AlertTriangle className="h-3.5 w-3.5" aria-hidden />{t("projects.evidenceMissing")}</p>}
          {note.schema ? <NoteResearch idea={note.idea_id} schema={note.schema} text={note.content} /> :
            <div dir="auto" className="prose prose-sm max-w-none overflow-x-auto break-words rounded-md bg-muted/40 p-4 dark:prose-invert">
              <DeskMarkdown link={({href, children}) =>
                href && /^note_[a-f0-9]{12}_r[1-9][0-9]*$/.test(href)
                  ? <Link to={"?note=" + encodeURIComponent(href)}>{children}</Link>
                  : <a href={href} rel="noreferrer">{children}</a>
              }>{note.content}</DeskMarkdown>
            </div>}
          {note.evidence.length > 0 && (
            <details className="text-sm">
              <summary className="cursor-pointer">{t("projects.evidence")}</summary>
              <p className="mt-2 font-mono text-xs">{series.split("@")[0]}</p>
              <pre className="mt-2 overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify(note.evidence, null, 2)}</pre>
            </details>
          )}
          <div className="flex flex-wrap items-center gap-2">
            {pinned && detail?.revision_history_incomplete ? (
              <p role="status" className="w-full text-xs text-warning">{t("projects.incompleteHistory")}</p>
            ) : pinned ? (
              <Link to={`?note=${encodeURIComponent(series)}`} className="me-auto text-sm text-primary underline">
                {t("projects.openLatest")}
              </Link>
            ) : note.schema && note.idea_id ? (
              <Link className={button} to={`?idea=${encodeURIComponent(note.idea_id)}&revision=${encodeURIComponent(note.revision_id)}`}>{t("casebook.viewDetails")}</Link>
            ) : (
              <button type="button" className={button} aria-expanded={revising} onClick={() => setRevising((open) => !open)}>{t("projects.addRevision")}</button>
            )}
            {pinned && <span className="text-xs text-muted-foreground">{t("projects.exportFiledOnly", { number: note.revision_number })}</span>}
            <button type="button" className={button} disabled={exporting !== null} onClick={() => void exportNote("json")}>
              <Download className="h-4 w-4" aria-hidden />{exporting === "json" ? t("projects.exporting") : t("projects.exportJson")}
            </button>
            <button type="button" className={button} disabled={exporting !== null} onClick={() => void exportNote("markdown")}>
              <Download className="h-4 w-4" aria-hidden />{exporting === "markdown" ? t("projects.exporting") : t("projects.exportMarkdown")}
            </button>
          </div>

          {revising && (
            <RevisionForm
              detail={detail!}
              onSaved={async (number, created) => {
                setRevising(false);
                resetComparison();
                setNotice(t(created ? "projects.noteCreated" : "projects.noteUnchanged", { number }));
                show(await api.getProjectNote(noteId));
                onChanged();
              }}
            />
          )}

          {revisions.length > 1 && (
            <div className="rounded-md border p-3 text-sm">
              <h3 className="font-medium">{t("projects.compareTitle")}</h3>
              <div className="mt-2 grid gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]">
                <label className="text-xs text-muted-foreground">{t("projects.fromRevision")}
                  <select className={field} value={compareFrom} onChange={(event) => { setCompareFrom(Number(event.target.value)); resetComparison(); }}>
                    {revisions.map((revision) => <option key={revision.revision_id} value={revision.revision_number}>{revisionOption(revision.revision_number)}</option>)}
                  </select>
                </label>
                <label className="text-xs text-muted-foreground">{t("projects.toRevision")}
                  <select className={field} value={compareTo} onChange={(event) => { setCompareTo(Number(event.target.value)); resetComparison(); }}>
                    {revisions.map((revision) => <option key={revision.revision_id} value={revision.revision_number}>{revisionOption(revision.revision_number)}</option>)}
                  </select>
                </label>
                <button type="button" className="self-end rounded-md border px-3 py-2 disabled:opacity-50" disabled={comparing} onClick={() => void compare()}>
                  {comparing ? t("projects.comparing") : t("projects.compareAction")}
                </button>
              </div>
              <p className="mt-2 text-xs text-muted-foreground">{t("projects.comparisonOnly")}</p>
              {comparison && (
                <div className="mt-3 space-y-3 border-t pt-3">
                  <FiledPaperComparison comparison={comparison} />
                  {!comparison.content.changed && !comparison.evidence.changed && Object.keys(comparison.metadata).length === 0 && (
                    <p className="text-muted-foreground">{t("projects.noChanges")}</p>
                  )}
                  {comparison.content.changed && (
                    <section>
                      <h4 className="text-xs font-medium">{t("projects.content")}</h4>
                      <pre dir="ltr" className="mt-1 max-h-96 overflow-auto whitespace-pre-wrap rounded-md bg-muted/40 p-2 font-mono text-xs">{comparison.content.diff.join("\n")}</pre>
                      {comparison.content.truncated && <p className="mt-1 text-xs text-warning">{t("projects.compareTruncated")}</p>}
                    </section>
                  )}
                  {comparison.evidence.changed && (
                    <section>
                      <h4 className="text-xs font-medium">{t("projects.evidence")}</h4>
                      <pre className="mt-1 max-h-64 overflow-auto whitespace-pre-wrap rounded-md bg-muted/40 p-2 text-xs">{JSON.stringify(comparison.evidence, null, 2)}</pre>
                    </section>
                  )}
                  {Object.keys(comparison.metadata).length > 0 && (
                    <section>
                      <h4 className="text-xs font-medium">{t("projects.metadataChanges")}</h4>
                      <pre className="mt-1 max-h-64 overflow-auto whitespace-pre-wrap rounded-md bg-muted/40 p-2 text-xs">{JSON.stringify(comparison.metadata, null, 2)}</pre>
                    </section>
                  )}
                  <div className="flex flex-wrap gap-2 border-t pt-3">
                    <button type="button" className={button} disabled={comparisonExporting !== null} onClick={() => void exportComparison("json")}>
                      <Download className="h-4 w-4" aria-hidden />{comparisonExporting === "json" ? t("projects.exporting") : t("projects.exportComparisonJson")}
                    </button>
                    <button type="button" className={button} disabled={comparisonExporting !== null} onClick={() => void exportComparison("markdown")}>
                      <Download className="h-4 w-4" aria-hidden />{comparisonExporting === "markdown" ? t("projects.exporting") : t("projects.exportComparisonMarkdown")}
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          <section className="space-y-2">
            <h3 className="text-sm font-medium">{t("projects.revisions")}</h3>
            <ol className="space-y-1 text-xs">
              {[...revisions].reverse().map((revision) => (
                <li key={revision.revision_id} className="flex flex-wrap gap-x-3 rounded-md border px-3 py-2">
                  {revision.project_revision && revision.project_revision !== noteId ? (
                    <Link className="font-medium text-primary underline" to={`?note=${encodeURIComponent(revision.project_revision)}`}>
                      {t(revision.filing_kind === "investigation" ? "projects.investigationNote" : "projects.filedReview")} · r{revision.revision_number}
                    </Link>
                  ) : <span className="font-medium">r{revision.revision_number}</span>}
                  <span>{t("projects.dataAsOf")}: {revision.data_as_of}</span>
                  <span>{t("projects.verification")}: {revision.verification_status === "unverified" ? t("projects.unverified") : revision.verification_status}</span>
                  <time dateTime={revision.created_at} className="text-muted-foreground">
                    {new Date(revision.created_at).toLocaleString(i18n.language)}
                  </time>
                </li>
              ))}
            </ol>
          </section>
        </>
      )}
    </section>
  );
}

function RevisionForm({ detail, onSaved }: { detail: NoteDetail; onSaved: (number: number, created: boolean) => Promise<void> }) {
  const { t } = useTranslation();
  const [body, setBody] = useState(detail.note.content);
  const [dataAsOf, setDataAsOf] = useState(detail.note.data_as_of);
  const [verification, setVerification] = useState("");
  const [evidence, setEvidence] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const added = evidenceFromText(evidence);
      const result = await api.reviseProjectNote(detail.note.note_id, {
        body, data_as_of: dataAsOf.trim(),
        // Omitted evidence keeps the latest revision's; new URIs are appended to it.
        ...(added.length ? { evidence: [...detail.note.evidence, ...added] } : {}),
        ...(verification.trim() ? { verification_status: verification.trim() } : {}),
      });
      await onSaved(result.revision.revision_number, result.created);
    } catch (err) {
      setError(errorText(err, t("projects.saveError")));
      setSaving(false);
    }
  }

  return (
    <form className="space-y-3 rounded-md border bg-muted/20 p-3" onSubmit={(event) => void submit(event)}>
      <p className="text-xs text-muted-foreground">{t("projects.revisionHint")}</p>
      <div className="grid grid-cols-2 gap-2">
        <label className="block text-sm">{t("projects.dataAsOf")}
          <input required className={field} value={dataAsOf} onChange={(event) => setDataAsOf(event.target.value)} placeholder="YYYY-MM-DD" />
        </label>
        <label className="block text-sm">{t("projects.verification")}
          <input className={field} value={verification} placeholder={t("projects.verificationPlaceholder")} onChange={(event) => setVerification(event.target.value)} />
        </label>
      </div>
      <label className="block text-sm">{t("projects.body")}
        <textarea required rows={8} className={field} value={body} onChange={(event) => setBody(event.target.value)} />
      </label>
      <label className="block text-sm">{t("projects.additionalEvidence")}
        <textarea rows={2} className={field} value={evidence} onChange={(event) => setEvidence(event.target.value)} />
      </label>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <button type="submit" disabled={saving || !body.trim()} className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">
        {saving ? t("projects.saving") : t("projects.saveRevision")}
      </button>
    </form>
  );
}
