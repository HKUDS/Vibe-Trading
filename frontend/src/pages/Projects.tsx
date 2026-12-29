import { deskPage } from "@/components/desk/ui";
import { formatMetricVal } from "@/lib/formatters";
import { ResearchRecords } from "@/components/projects/ResearchRecords";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { useTranslation } from "react-i18next";
import { Archive, ArchiveRestore, ArrowLeft, FolderKanban, Lightbulb, Loader2, NotebookPen, Pencil, Plus, RefreshCw } from "lucide-react";
import {
  api,
  type IdeaKind,
  type ProjectDetail,
  type ProjectStatus,
  type ProjectSummary,
} from "@/lib/api";
import { errorText, evidenceFromText, todayIso } from "@/lib/projects";
import { shortTitle, displayDate, readableModel } from "@/components/projects/researchInputs";
import { IdeaPanel } from "@/components/projects/IdeaPanel";
import { NotePanel } from "@/components/projects/NotePanel";
import { IDEA_KINDS, IDEA_STAGES, LifecycleBadge, StageBadge, StatusBadge } from "@/components/projects/badges";

type ListFilter = ProjectStatus | "all";
const FILTERS: ListFilter[] = ["active", "archived", "all"];
const field = "mt-1 w-full rounded-md border bg-background px-3 py-2 text-sm";
const button = "inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm transition hover:bg-muted disabled:opacity-50";

export function Projects() {
  const { projectId } = useParams<{ projectId: string }>();
  return projectId ? <ProjectDetailView key={projectId} projectId={projectId} /> : <ProjectList />;
}

function ProjectList() {
  const { t, i18n } = useTranslation();
  const [filter, setFilter] = useState<ListFilter>("active");
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [question, setQuestion] = useState("");
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const request = useRef(0);

  const load = useCallback(async (status: ListFilter) => {
    const id = ++request.current;
    setLoading(true);
    setError(null);
    try {
      const result = await api.listProjects(status);
      if (request.current === id) setProjects(result.projects);
    } catch (err) {
      if (request.current === id) setError(errorText(err, t("projects.loadError")));
    } finally {
      if (request.current === id) setLoading(false);
    }
  }, [t]);

  useEffect(() => { void load(filter); }, [filter, load]);

  async function create(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      await api.createProject({ name: name.trim(), question: question.trim() });
      setName("");
      setQuestion("");
      setCreating(false);
      await load(filter);
    } catch (err) {
      setError(errorText(err, t("projects.saveError")));
    } finally {
      setSaving(false);
    }
  }

  async function setStatus(project: ProjectSummary, status: ProjectStatus) {
    setBusyId(project.project_id);
    setError(null);
    try {
      await api.updateProject(project.project_id, { status });
      await load(filter);
    } catch (err) {
      setError(errorText(err, t("projects.saveError")));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="min-h-screen">
      <div className={deskPage}>
        <section className="flex flex-wrap items-end justify-between gap-4 border-b pb-6">
          <div>
            <h1 className="flex items-center gap-3 text-2xl font-semibold tracking-tight"><FolderKanban className="h-6 w-6 text-primary" aria-hidden />{t("projects.title")}</h1>
            <p className="mt-2 max-w-3xl text-sm text-muted-foreground">{t("projects.subtitle")}</p>
          </div>
          <div className="flex gap-2">
            <button type="button" className={button} onClick={() => setCreating((open) => !open)} aria-expanded={creating}>
              <Plus className="h-4 w-4" aria-hidden />{t("projects.newProject")}
            </button>
            <button type="button" className={button} disabled={loading} onClick={() => void load(filter)}>
              <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} aria-hidden />{t("projects.refresh")}
            </button>
          </div>
        </section>

        {creating && (
          <form className="space-y-3 rounded-lg border bg-card p-4" onSubmit={(event) => void create(event)}>
            <h2 className="font-medium">{t("projects.createTitle")}</h2>
            <label className="block text-sm">{t("projects.name")}
              <input required maxLength={200} className={field} value={name} onChange={(event) => setName(event.target.value)} />
            </label>
            <label className="block text-sm">{t("projects.questionOptional")}
              <textarea rows={3} maxLength={5000} className={field} value={question} onChange={(event) => setQuestion(event.target.value)} />
            </label>
            <div className="flex gap-2">
              <button type="submit" disabled={saving || !name.trim()} className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">
                {saving ? t("projects.saving") : t("projects.create")}
              </button>
              <button type="button" className={button} onClick={() => setCreating(false)}>{t("projects.cancel")}</button>
            </div>
          </form>
        )}

        <div role="group" aria-label={t("projects.filterLabel")} className="flex flex-wrap gap-2">
          {FILTERS.map((value) => (
            <button key={value} type="button" aria-pressed={filter === value} onClick={() => setFilter(value)}
              className={`rounded-full border px-4 py-1.5 text-sm ${filter === value ? "border-primary/40 bg-primary/10 text-primary" : "text-muted-foreground hover:bg-muted"}`}>
              {t(`projects.filter_${value}`)}
            </button>
          ))}
        </div>

        {error && <div role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">{error}</div>}

        {loading && projects.length === 0 ? (
          <div className="flex justify-center p-8"><Loader2 className="h-5 w-5 animate-spin" aria-hidden /></div>
        ) : projects.length === 0 ? (
          <section className="rounded-lg border border-dashed p-8 text-center">
            <h2 className="font-medium">{filter === "active" ? t("projects.emptyTitle") : t("projects.emptyFiltered")}</h2>
            {filter === "active" && <p className="mt-2 text-sm text-muted-foreground">{t("projects.emptyHint")}</p>}
          </section>
        ) : (
          <ul className="divide-y rounded-lg border bg-card">
            {projects.map((project) => (
              <li key={project.project_id} className="flex flex-wrap items-start gap-4 p-4">
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Link to={`/projects/${encodeURIComponent(project.project_id)}`} className="font-medium text-foreground hover:text-primary hover:underline">{project.name}</Link>
                    <StatusBadge status={project.status} />
                  </div>
                  {project.question && <p className="line-clamp-2 text-sm text-muted-foreground">{project.question}</p>}
                  <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                    {([["ideasCount", project.idea_count], ["notesCount", project.note_count], ["runsCount", project.run_count]] as const).map(([label, count]) => (
                      <div key={label} className="flex gap-1"><dt>{t(`projects.${label}`)}</dt><dd className="font-medium text-foreground">{count}</dd></div>
                    ))}
                    {project.updated_at && <div className="flex gap-1"><dt>{t("projects.updated")}</dt><dd>{new Date(project.updated_at).toLocaleString(i18n.language)}</dd></div>}
                  </dl>
                  {project.latest_run && <LatestRun run={project.latest_run} />}
                </div>
                {project.status === "active" ? (
                  <button type="button" className={button} disabled={busyId === project.project_id}
                    aria-label={t("projects.archiveAria", { name: project.name })} onClick={() => void setStatus(project, "archived")}>
                    <Archive className="h-4 w-4" aria-hidden />{t("projects.archive")}
                  </button>
                ) : (
                  <button type="button" className={button} disabled={busyId === project.project_id}
                    aria-label={t("projects.unarchiveAria", { name: project.name })} onClick={() => void setStatus(project, "active")}>
                    <ArchiveRestore className="h-4 w-4" aria-hidden />{t("projects.unarchive")}
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

function ProjectDetailView({ projectId }: { projectId: string }) {
  const { t } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const [detail, setDetail] = useState<ProjectDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState("");
  const [question, setQuestion] = useState("");
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState<"idea" | "note" | null>(null);
  const request = useRef(0);
  const ideaId = searchParams.get("idea");
  const noteId = searchParams.get("note");
  const selectedSeries = noteId?.split("@")[0].replace(/_r[0-9]+$/, "");

  const load = useCallback(async () => {
    const id = ++request.current;
    setError(null);
    try {
      const result = await api.getProject(projectId);
      if (request.current === id) setDetail(result);
    } catch (err) {
      if (request.current === id) setError(errorText(err, t("projects.loadError")));
    } finally {
      if (request.current === id) setLoading(false);
    }
  }, [projectId, t]);

  useEffect(() => { void load(); }, [load]);

  function select(kind: "idea" | "note" | null, id?: string) {
    const next = new URLSearchParams();
    if (kind && id) next.set(kind, id);
    setSearchParams(next);
  }

  async function saveProject(event: FormEvent) {
    event.preventDefault();
    if (!detail) return;
    setSaving(true);
    setError(null);
    try {
      await api.updateProject(projectId, { name: name.trim(), question: question.trim() });
      setEditing(false);
      await load();
    } catch (err) {
      setError(errorText(err, t("projects.saveError")));
    } finally {
      setSaving(false);
    }
  }

  async function setStatus(status: ProjectStatus) {
    setSaving(true);
    setError(null);
    try {
      await api.updateProject(projectId, { status });
      await load();
    } catch (err) {
      setError(errorText(err, t("projects.saveError")));
    } finally {
      setSaving(false);
    }
  }

  if (loading && !detail) {
    return <div className="flex justify-center p-12"><Loader2 className="h-5 w-5 animate-spin" aria-hidden /></div>;
  }

  const project = detail?.project;
  const notePanel = noteId && (
    <NotePanel key={projectId + ":" + noteId} projectId={projectId} noteId={noteId} onClose={() => select(null)} onChanged={() => void load()} />
  );
  const standaloneFiling = !detail && !ideaId && noteId?.includes("@");
  return (
    <div className="min-h-screen">
      <div className={deskPage}>
        <Link to="/projects" className="inline-flex w-fit items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="h-4 w-4 rtl:rotate-180" aria-hidden />{t("projects.back")}
        </Link>
        {error && <div role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
          {standaloneFiling ? t("projects.loadError") : error}
        </div>}
        {standaloneFiling && notePanel}
        {project && detail && (
          <>
            <section className="border-b pb-6">
              {editing ? (
                <form className="max-w-3xl space-y-3" onSubmit={(event) => void saveProject(event)}>
                  <label className="block text-sm">{t("projects.name")}
                    <input required maxLength={200} className={field} value={name} onChange={(event) => setName(event.target.value)} />
                  </label>
                  <label className="block text-sm">{t("projects.question")}
                    <textarea rows={3} maxLength={5000} className={field} value={question} onChange={(event) => setQuestion(event.target.value)} />
                  </label>
                  <div className="flex gap-2">
                    <button type="submit" disabled={saving || !name.trim()} className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">
                      {saving ? t("projects.saving") : t("projects.save")}
                    </button>
                    <button type="button" className={button} onClick={() => setEditing(false)}>{t("projects.cancel")}</button>
                  </div>
                </form>
              ) : (
                <div className="flex flex-wrap items-start justify-between gap-4">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h1 className="text-2xl font-semibold tracking-tight">{project.name}</h1>
                      <StatusBadge status={project.status} />
                    </div>
                    <p className="mt-2 max-w-3xl whitespace-pre-wrap text-sm text-muted-foreground">{project.question}</p>

                  </div>
                  <div className="flex flex-wrap gap-2">
                    {project.status === "active" && <Link to="/" className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
                      state={{ projectDraft: {
                        id: projectId, name: project.name,
                        text: t("projects.researchDraft", { question: project.question?.trim() || project.name }),
                      } }}>
                      {t("projects.askResearch")}
                    </Link>}
                    <button type="button" className={button} onClick={() => { setName(project.name); setQuestion(project.question); setEditing(true); }}>
                      <Pencil className="h-4 w-4" aria-hidden />{t("projects.edit")}
                    </button>
                    {project.status === "active" ? (
                      <button type="button" className={button} disabled={saving} onClick={() => void setStatus("archived")}>
                        <Archive className="h-4 w-4" aria-hidden />{t("projects.archive")}
                      </button>
                    ) : (
                      <button type="button" className={button} disabled={saving} onClick={() => void setStatus("active")}>
                        <ArchiveRestore className="h-4 w-4" aria-hidden />{t("projects.unarchive")}
                      </button>
                    )}
                  </div>
                </div>
              )}
              {project.status === "archived" && <p className="mt-3 rounded-md border border-warning/40 bg-warning/10 p-2 text-xs">{t("projects.archivedBanner")}</p>}
            </section>

            {!ideaId && <ResearchRecords detail={detail} />}

            <div className="grid min-w-0 grid-cols-1 gap-6 lg:grid-cols-[minmax(280px,0.8fr)_minmax(0,1.6fr)]">
              <div className="min-w-0 space-y-6">
                <section aria-labelledby="project-ideas" className="space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <h2 id="project-ideas" className="flex items-center gap-2 font-medium"><Lightbulb className="h-4 w-4 text-primary" aria-hidden />{t("projects.ideas")}</h2>
                    <button type="button" className={button} aria-expanded={form === "idea"} onClick={() => setForm(form === "idea" ? null : "idea")}>
                      <Plus className="h-4 w-4" aria-hidden />{t("projects.addIdea")}
                    </button>
                  </div>
                  {form === "idea" && (
                    <IdeaForm projectId={projectId} onDone={async (createdId) => { setForm(null); await load(); if (createdId) select("idea", createdId); }} />
                  )}
                  {detail.ideas.length === 0 && <p className="text-sm text-muted-foreground">{t("projects.noIdeas")}</p>}
                  <ul className="space-y-2">
                    {detail.ideas.map((idea) => (
                      <li key={idea.idea_id}>
                        <button type="button" aria-current={ideaId === idea.idea_id ? "true" : undefined} onClick={() => select("idea", idea.idea_id)}
                          className={`w-full rounded-lg border p-3 text-start transition hover:bg-muted/50 ${ideaId === idea.idea_id ? "border-primary/50 bg-primary/5" : ""}`}>
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-medium">{idea.title}</span>
                            <span className="text-xs text-muted-foreground">{t(`projects.kind_${idea.kind}`)}</span>
                          </div>
                          <div className="mt-2 flex flex-wrap gap-1.5">
                            <StageBadge stage={idea.stage} />
                            {idea.lifecycle && <LifecycleBadge lifecycle={idea.lifecycle} />}
                            {idea.universe && <span className="text-xs text-muted-foreground">{idea.universe}</span>}
                          </div>
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>

                <section aria-labelledby="project-notes" className="space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <h2 id="project-notes" className="flex items-center gap-2 font-medium"><NotebookPen className="h-4 w-4 text-primary" aria-hidden />{t("projects.notes")}</h2>
                    <button type="button" className={button} aria-expanded={form === "note"} onClick={() => setForm(form === "note" ? null : "note")}>
                      <Plus className="h-4 w-4" aria-hidden />{t("projects.addNote")}
                    </button>
                  </div>
                  {form === "note" && (
                    <NoteForm projectId={projectId} ideas={detail.ideas} onDone={async (createdId) => { setForm(null); await load(); if (createdId) select("note", createdId); }} />
                  )}
                  {detail.notes.length === 0 && <p className="text-sm text-muted-foreground">{t("projects.noNotes")}</p>}
                  <ul className="space-y-2">
                    {detail.notes.filter(n=>!n.subject.startsWith("factor-bars/v1 · ")).map((note) => {
                      const [schema, ticker] = note.subject.split(" · ");
                      const trial = schema === "thesis-strategy/v1" || schema === "strategy-feedback/v1";
                      const title = schema === "thesis-strategy/v1" ? t("thesisTrade.title") : t("thesisTrade.review");
                      return (
                      <li key={note.note_id}>
                        <button type="button" aria-current={selectedSeries === note.note_id ? "true" : undefined} onClick={() => trial && note.idea_id
                          ? setSearchParams({ idea: note.idea_id, trial: note.note_id + "_r" + note.revision })
                          : select("note", note.note_id)}
                          className={`w-full rounded-lg border p-3 text-start transition hover:bg-muted/50 ${selectedSeries === note.note_id ? "border-primary/50 bg-primary/5" : ""}`}>
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-medium">{trial ? title + " · " + ticker : note.model ? readableModel(note.model) : shortTitle(note.subject) ? t("casebook."+shortTitle(note.subject),{defaultValue:note.subject}) : note.subject}</span>
                            <span className="text-xs text-muted-foreground">{note.revision>1 ? t("casebook.revision")+" "+note.revision : ""}</span>
                          </div>
                          <p className="mt-1 text-xs text-muted-foreground">{t("projects.dataAsOf")}: {displayDate(note.data_as_of)}</p>
                        </button>
                      </li>
                    )})}
                  </ul>
                </section>

                {detail.links.length > 0 && (
                  <section aria-labelledby="project-links" className="space-y-2">
                    <h2 id="project-links" className="font-medium">{t("projects.links")}</h2>
                    <ul className="space-y-1 text-sm">
                      {detail.links.map((edge) => (
                        <li key={edge.edge_id} className="rounded-md border px-3 py-2">
                          <span className="text-xs text-muted-foreground">{t(edge.kind === "goal" ? "projects.linkGoal" : "projects.linkThesis")}</span>{" "}
                          <span className="font-mono text-xs">{edge.kind === "goal" ? edge.src : String(edge.dst).replace(/^memory:thesis\//, "")}</span>
                        </li>
                      ))}
                    </ul>
                  </section>
                )}
              </div>

              <div className={ideaId ? "order-first min-w-0 lg:order-last" : "min-w-0"}>
                {ideaId ? (
                  <IdeaPanel key={ideaId} ideaId={ideaId} onClose={() => select(null)} onChanged={() => void load()} />
                ) : notePanel || (
                  <p className="rounded-lg border border-dashed p-8 text-center text-sm text-muted-foreground">{t("projects.selectHint")}</p>
                )}
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function IdeaForm({ projectId, onDone }: { projectId: string; onDone: (createdId?: string) => Promise<void> }) {
  const { t } = useTranslation();
  const [kind, setKind] = useState<IdeaKind>("hypothesis");
  const [title, setTitle] = useState("");
  const [thesis, setThesis] = useState("");
  const [universe, setUniverse] = useState("");
  const [stage, setStage] = useState("exploring");
  const [ticker, setTicker] = useState("");
  const [risk, setRisk] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const result = await api.createProjectIdea(projectId, {
        kind, title: title.trim(), stage,
        ...(kind === "hypothesis" && ticker.trim() ? { instruments: ticker.toUpperCase().trim().split(/[,，\s]+/).filter(Boolean) } : {}),
        ...(kind === "hypothesis" && risk.trim() ? { invalidation: risk.trim() } : {}),
        ...(thesis.trim() ? { thesis: thesis.trim() } : {}),
        ...(universe.trim() ? { universe: universe.trim() } : {}),
      });
      await onDone(result.idea.idea_id);
    } catch (err) {
      setError(errorText(err, t("projects.saveError")));
      setSaving(false);
    }
  }

  return (
    <form className="space-y-3 rounded-lg border bg-card p-3" onSubmit={(event) => void submit(event)}>
      <div className="grid grid-cols-2 gap-2">
        <label className="block text-sm">{t("projects.kind")}
          <select className={field} value={kind} onChange={(event) => setKind(event.target.value as IdeaKind)}>
            {IDEA_KINDS.map((value) => <option key={value} value={value}>{t(`projects.kind_${value}`)}</option>)}
          </select>
        </label>
        <label className="block text-sm">{t("projects.stage")}
          <select className={field} value={stage} onChange={(event) => setStage(event.target.value)}>
            {IDEA_STAGES.map((value) => <option key={value} value={value}>{t(`projects.stage_${value}`)}</option>)}
          </select>
        </label>
      </div>
      <label className="block text-sm">{t("projects.ideaTitle")}
        <input required className={field} value={title} onChange={(event) => setTitle(event.target.value)} />
      </label>
      <label className="block text-sm">{t("projects.thesis")}
        <textarea rows={3} className={field} value={thesis} onChange={(event) => setThesis(event.target.value)} />
      </label>
      {kind === "hypothesis" && (
        <>
          <label className="block text-sm">{t("thesisTrade.symbol")}
            <input className={field} placeholder="AAPL.US" value={ticker} onChange={event => setTicker(event.target.value)} />
          </label>
          <label className="block text-sm">{t("thesisTrade.risk")}
            <textarea className={field} rows={2} value={risk} onChange={event => setRisk(event.target.value)} />
          </label>
        </>
      )}
      <label className="block text-sm">{t("projects.universe")}
        <input className={field} value={universe} onChange={(event) => setUniverse(event.target.value)} />
      </label>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <button type="submit" disabled={saving || !title.trim()} className="w-full rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">
        {saving ? t("projects.saving") : t("projects.addIdea")}
      </button>
    </form>
  );
}

function NoteForm({ projectId, ideas, onDone }: {
  projectId: string;
  ideas: ProjectDetail["ideas"];
  onDone: (createdId?: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [subject, setSubject] = useState("");
  const [universe, setUniverse] = useState("");
  const [dataAsOf, setDataAsOf] = useState(() => todayIso());
  const [body, setBody] = useState("");
  const [ideaId, setIdeaId] = useState("");
  const [evidence, setEvidence] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const records = evidenceFromText(evidence);
      const result = await api.createProjectNote(projectId, {
        subject: subject.trim(), body, data_as_of: dataAsOf.trim(),
        ...(universe.trim() ? { universe: universe.trim() } : {}),
        ...(ideaId ? { idea_id: ideaId } : {}),
        ...(records.length ? { evidence: records } : {}),
      });
      await onDone(result.revision.note_id);
    } catch (err) {
      setError(errorText(err, t("projects.saveError")));
      setSaving(false);
    }
  }

  return (
    <form className="space-y-3 rounded-lg border bg-card p-3" onSubmit={(event) => void submit(event)}>
      <label className="block text-sm">{t("projects.subject")}
        <input required className={field} value={subject} onChange={(event) => setSubject(event.target.value)} />
      </label>
      <div className="grid grid-cols-2 gap-2">
        <label className="block text-sm">{t("projects.dataAsOf")}
          <input required className={field} value={dataAsOf} onChange={(event) => setDataAsOf(event.target.value)} placeholder="YYYY-MM-DD" />
        </label>
        <label className="block text-sm">{t("projects.universe")}
          <input className={field} value={universe} onChange={(event) => setUniverse(event.target.value)} />
        </label>
      </div>
      {ideas.length > 0 && (
        <label className="block text-sm">{t("projects.aboutIdea")}
          <select className={field} value={ideaId} onChange={(event) => setIdeaId(event.target.value)}>
            <option value="">{t("projects.noIdea")}</option>
            {ideas.map((idea) => <option key={idea.idea_id} value={idea.idea_id}>{idea.title}</option>)}
          </select>
        </label>
      )}
      <label className="block text-sm">{t("projects.body")}
        <textarea required rows={7} className={field} value={body} onChange={(event) => setBody(event.target.value)} />
      </label>
      <label className="block text-sm">{t("projects.additionalEvidence")}
        <textarea rows={2} className={field} value={evidence} onChange={(event) => setEvidence(event.target.value)} />
      </label>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <button type="submit" disabled={saving || !subject.trim() || !body.trim()} className="w-full rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">
        {saving ? t("projects.saving") : t("projects.saveNote")}
      </button>
    </form>
  );
}

function LatestRun({ run }: { run: NonNullable<ProjectSummary["latest_run"]> }) {
  const { t } = useTranslation();
  return <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums">
    <div className="flex gap-1"><dt className="text-muted-foreground">{t("projects.latestRun")}</dt>
      <dd className="break-all"><bdi>{run.run_id}</bdi> {run.codes?.join(" · ")}</dd></div>
    {([["total_return", "totalReturn"], ["annual_return", "annualizedReturn"],
      ["sharpe", "sharpeRatio"], ["max_drawdown", "maxDrawdown"]] as const).map(([key, label]) => {
      const value = run[key];
      return value != null && Number.isFinite(value) && <div key={key} className="flex gap-1">
        <dt className="text-muted-foreground">{t(`compare.${label}`)}</dt>
        <dd dir="ltr">{formatMetricVal(key, value)}</dd>
      </div>;
    })}
  </dl>;
}
