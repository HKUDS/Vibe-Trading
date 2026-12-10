import { useEffect, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { AlertTriangle, Download, Loader2, X } from "lucide-react";
import { api, type ExportFormat, type NoteComparison, type NoteDetail } from "@/lib/api";
import { downloadExport, errorText, evidenceFromText } from "@/lib/projects";

const field = "mt-1 w-full rounded-md border bg-background px-3 py-2 text-sm text-foreground";
const button = "inline-flex items-center gap-1 rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-50";

export function NotePanel({ noteId, onClose, onChanged }: { noteId: string; onClose: () => void; onChanged: () => void }) {
  const { t } = useTranslation();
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

  /** Show a note, comparing its previous revision with its latest by default. */
  function show(result: NoteDetail) {
    setDetail(result);
    const numbers = result.revisions.map((revision) => revision.revision_number);
    setCompareTo(numbers[numbers.length - 1] ?? 0);
    setCompareFrom(numbers[numbers.length - 2] ?? numbers[0] ?? 0);
  }

  useEffect(() => {
    let active = true;
    api.getProjectNote(noteId)
      .then((result) => { if (active) show(result); })
      .catch((err) => { if (active) setError(errorText(err, t("projects.loadError"))); });
    return () => { active = false; comparisonRequest.current += 1; };
  }, [noteId, t]);

  function resetComparison() {
    comparisonRequest.current += 1;
    setComparing(false);
    setComparison(null);
  }

  async function compare() {
    const id = ++comparisonRequest.current;
    setComparing(true);
    setComparison(null);
    setError(null);
    try {
      const result = await api.compareProjectNote(noteId, compareFrom, compareTo);
      if (comparisonRequest.current === id) setComparison(result.comparison);
    } catch (err) {
      if (comparisonRequest.current === id) setError(errorText(err, t("projects.compareError")));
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
      setError(errorText(err, t("projects.exportError")));
    } finally {
      setExporting(null);
    }
  }

  async function exportComparison(format: ExportFormat) {
    setComparisonExporting(format);
    setError(null);
    try {
      downloadExport((await api.exportProjectNoteComparison(noteId, compareFrom, compareTo, format)).export);
    } catch (err) {
      setError(errorText(err, t("projects.exportError")));
    } finally {
      setComparisonExporting(null);
    }
  }

  const note = detail?.note;
  const revisions = detail?.revisions ?? [];
  const revisionOption = (number: number) => {
    const revision = revisions.find((entry) => entry.revision_number === number);
    return revision ? `r${revision.revision_number} · ${revision.data_as_of}` : `r${number}`;
  };

  return (
    <section aria-label={note?.subject ?? noteId} className="space-y-4 rounded-lg border bg-card p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="font-medium">{note?.subject ?? noteId}</h2>
          <p className="mt-1 font-mono text-[10px] text-muted-foreground">{noteId}</p>
        </div>
        <button type="button" onClick={onClose} aria-label={t("projects.close")} className="rounded p-1 text-muted-foreground hover:bg-muted"><X className="h-4 w-4" aria-hidden /></button>
      </div>
      {error && <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-2 text-sm text-destructive">{error}</p>}
      {notice && <p role="status" className="rounded-md border border-success/40 bg-success/10 p-2 text-sm">{notice}</p>}
      {!detail && !error && <div className="flex justify-center p-6"><Loader2 className="h-5 w-5 animate-spin" aria-hidden /></div>}
      {note && (
        <>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
            <span>r{note.revision_number}</span>
            {note.universe && <span>{note.universe}</span>}
            <span>{t("projects.dataAsOf")}: {note.data_as_of}</span>
            <span>{t("projects.verification")}: {note.verification_status}</span>
          </div>
          {note.evidence_missing && <p className="flex items-center gap-1 text-xs text-warning"><AlertTriangle className="h-3.5 w-3.5" aria-hidden />{t("projects.evidenceMissing")}</p>}
          <pre className="max-h-96 overflow-auto whitespace-pre-wrap rounded-md bg-muted/40 p-3 font-sans text-sm">{note.content}</pre>
          {note.evidence.length > 0 && (
            <details className="text-sm">
              <summary className="cursor-pointer">{t("projects.evidence")}</summary>
              <pre className="mt-2 overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify(note.evidence, null, 2)}</pre>
            </details>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="button" className={button} aria-expanded={revising} onClick={() => setRevising((open) => !open)}>{t("projects.addRevision")}</button>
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
                  <span className="font-medium">r{revision.revision_number}</span>
                  <span>{t("projects.dataAsOf")}: {revision.data_as_of}</span>
                  <span>{t("projects.verification")}: {revision.verification_status}</span>
                  <span className="text-muted-foreground">{revision.created_at}</span>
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
