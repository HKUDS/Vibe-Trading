import { useEffect, useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { api, request, type ProjectIdeaSummary, type ResearchProject } from "@/lib/api";

type Evidence = { investigation_id: string; receipt_sha256: string } | { run_id: string; report_sha256?: string } | { study_id: string; report_sha256?: string } | { paper_account_id: string; binding_id: string; version: string };
const control = "max-w-full rounded-md border bg-background px-2 py-1 text-xs disabled:opacity-50";

type Props = {
  origin?: { project: string; idea: string | null; run: string; report: string };
  evidence: Evidence; canShareWeights?: boolean; onLinked?: (project: ResearchProject) => void };

export function LinkResearch(props: Props) {
  // A refreshed report or switched account needs its own destination and consent.
  return <EvidencePicker key={JSON.stringify([props.evidence, props.origin])} {...props} />;
}

function EvidencePicker({ evidence, origin: initialOrigin, canShareWeights = false, onLinked }: Props) {
  const { t } = useTranslation();
  // LinkResearch remounts this picker when the evidence or its origin changes.
  const [origin] = useState("paper_account_id" in evidence ? initialOrigin : undefined);
  const [open, expand] = useState(false);
  const [projects, setProjects] = useState<ResearchProject[]>();
  const [project, choose] = useState("");
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [question, setQuestion] = useState("");
  const [ideas, setIdeas] = useState<ProjectIdeaSummary[]>();
  const [idea, select] = useState("");
  const [saving, busy] = useState(false);
  const [failed, fail] = useState(false);
  const [shareWeights, setShareWeights] = useState(false);
  const offerWeights = canShareWeights && "investigation_id" in evidence;
  const [savedIdea, showIdea] = useState("");
  const [saved, finish] = useState<ResearchProject>();
  const [note, showNote] = useState("");

  useEffect(() => {
    if (!open) return;
    let current = true;
    fail(false);
    api.listProjects().then(async data => {
      if (!current) return;
      if (origin) {
        const active = data.projects.find(p => p.project_id === origin.project);
        const detail = active && await api.getProject(origin.project);
        if (!current) return;
        const match = detail && detail.project.status === "active" && detail.project.project_id === origin.project &&
          (!origin.idea || detail.ideas.some(i => i.idea_id === origin.idea)) &&
          detail.research?.some(row => row.kind === "run" && row.available &&
            row.run_id === origin.run && row.report_sha256 === origin.report &&
            (!origin.idea || row.entry_id === origin.idea));
        if (match) {
          choose(origin.project);
          setIdeas(detail.ideas);
          select(origin.idea || "");
        } else fail(true);
      }
      setProjects(data.projects);
      setCreating(!data.projects.length);
    })
      .catch(() => { if (current) fail(true); });
    return () => { current = false; };
  }, [open, origin]);

  useEffect(() => {
    if (!project || ideas) return;
    let current = true;
    api.getProject(project).then(data => { if (current) setIdeas(data.ideas); })
      .catch(() => { if (current) fail(true); });
    return () => { current = false; };
  }, [project, ideas]);

  function destination(id: string) {
    setCreating(id === "new");
    choose(id === "new" ? "" : id);
    setShareWeights(false);
    select("");
    setIdeas(undefined);
    fail(false);
  }

  async function create() {
    busy(true);
    fail(false);
    try {
      const { project: created } = await api.createProject({ name: name.trim(), question: question.trim() });
      setProjects(rows => [created, ...(rows ?? [])]);
      setName("");
      setQuestion("");
      destination(created.project_id);
    } catch { fail(true); }
    finally { busy(false); }
  }

  async function save() {
    busy(true);
    fail(false);
    try {
      const result = await request<{ linked: Array<{ note_id?: string; project_revision?: string }> }>("/api/projects/links", {
        method: "POST", body: JSON.stringify({ id: idea || project, runs: [offerWeights && shareWeights ? { ...evidence, include_weight_effects: true } : evidence] }),
      });
      showIdea(idea);
      showNote(result.linked[0]?.project_revision ?? result.linked[0]?.note_id ?? "");
      const target = projects?.find(p => p.project_id === project);
      if (target && onLinked) onLinked(target);
      else finish(target);
      expand(false);
    } catch { fail(true); }
    finally { busy(false); }
  }

  return <div className="flex max-w-full flex-wrap items-center gap-2 text-xs">
    {saved && <Link className="text-primary underline" to={`/projects/${encodeURIComponent(saved.project_id)}${note ? "?note=" + encodeURIComponent(note) : ""}`}>
      {saved.name}
    </Link>}
    {savedIdea && <Link className="underline" to={`/projects/${project}?idea=${savedIdea}`}>{t("casebook.stages")}</Link>}
    {saved && "paper_account_id" in evidence &&
      <Link className="text-primary underline" to={`/scheduled?project=${encodeURIComponent(saved.project_id)}`}>{t("projects.review")}</Link>}
    <button type="button" className={control} disabled={saving} onClick={() => { destination(""); setProjects(undefined); expand(!open); }}>
      {t(open ? "projects.cancel" : "projects.linkEvidence")}
    </button>
    {open && <>
      {!!projects?.length &&
        <select className={control} aria-label={t("projects.title")} disabled={saving} value={creating ? "new" : project}
          onChange={e => destination(e.target.value)}>
          <option value="">{t("projects.title")}</option>
          <option value="new">{t("projects.newProject")}</option>
          {projects.map(p => <option key={p.project_id} value={p.project_id}>{p.name}</option>)}
        </select>}
      {creating && <fieldset disabled={saving} className="grid w-full min-w-0 max-w-md gap-2 rounded-md border bg-card p-3">
        <legend className="px-1 font-medium">{t("projects.createTitle")}</legend>
        <label>{t("projects.name")}
          <input className={control + " mt-1 w-full"} maxLength={200} value={name} onChange={e => setName(e.target.value)} />
        </label>
        <label>{t("projects.questionOptional")}
          <textarea className={control + " mt-1 w-full"} rows={2} maxLength={5000} value={question} onChange={e => setQuestion(e.target.value)} />
        </label>
        <button type="button" disabled={!name.trim() || saving} className={control + " justify-self-start"} onClick={create}>
          {t(saving ? "projects.saving" : "projects.create")}
        </button>
      </fieldset>}
      {!!ideas?.length && <select className={control} aria-label={t("projects.ideas")} disabled={saving}
        value={idea} onChange={e => { select(e.target.value); setShareWeights(false); }}>
        <option value="">{t("projects.ideas")} —</option>
        {ideas.map(i => <option key={i.idea_id} value={i.idea_id}>{i.title}</option>)}
      </select>}
      {offerWeights && project && <label className="flex w-full max-w-xl items-start gap-2">
        <input type="checkbox" className="accent-primary" checked={shareWeights} disabled={saving}
          onChange={e => { setShareWeights(e.target.checked); fail(false); }} />
        {t("projects.shareWeights")}
      </label>}
      {project && <button type="button" disabled={saving} className={control} onClick={save}>{t("projects.save")}</button>}
      {"investigation_id" in evidence && <span className="w-full max-w-xl text-muted-foreground">{t("projects.shareFindings")}</span>}
      {"paper_account_id" in evidence && <span className="text-muted-foreground">
        {t("projects.paperVersion")} <code dir="ltr" title={evidence.version}>{evidence.version.slice(0, 12)}</code>
        {" · "}{t("projects.paperSource")}
      </span>}
      {failed && <span role="alert" className="text-destructive">
        {t(shareWeights ? "projects.shareWeightsError" : project || creating ? "projects.saveError" : "projects.loadError")}
        {project && "paper_account_id" in evidence && <> {t("projects.paperLinkError")}</>}
      </span>}
    </>}
  </div>;
}
