import { useEffect, useState } from "react";
import { LinkResearch } from "./LinkResearch";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { FolderKanban } from "lucide-react";
import { api, type LinkedProject } from "@/lib/api";

/**
 * The research projects that link a run or a Research Lab study. Renders
 * the optional picker even when the reverse lookup is unavailable.
 */
type Target = { runId: string; studyId?: never } | { studyId: string; runId?: never };
type Props = Target & { allowLink?: boolean; reportPin?: string };

export function LinkedProjects(props: Props) {
  return <ProjectLinks key={JSON.stringify([props.runId, props.studyId, props.reportPin])} {...props} />;
}

function ProjectLinks({ runId, studyId, allowLink, reportPin }: Props) {
  const { t } = useTranslation();
  const [projects, setProjects] = useState<LinkedProject[]>([]);

  const [added, setAdded] = useState<LinkedProject[]>([]);

  useEffect(() => {
    const target = runId ? { run_id: runId } : studyId ? { study_id: studyId } : null;
    if (!target) return;
    let active = true;
    Promise.resolve()
      .then(() => api.getLinkedProjects(target))
      .then((result) => { if (active) setProjects(result.projects ?? []); })
      .catch(() => { if (active) setProjects([]); });
    return () => { active = false; };
  }, [runId, studyId]);

  // A slow initial lookup must not overwrite a just-confirmed link.
  const links = new Map([...projects, ...added].map(p => [p.project_id, p]));
  return <>
    {links.size > 0 && <div className="flex flex-wrap items-center gap-2 text-xs" aria-label={t("projects.linkedProjects")} role="group">
      <span className="inline-flex items-center gap-1 text-muted-foreground"><FolderKanban className="h-3.5 w-3.5" aria-hidden />{t("projects.linkedProjects")}</span>
      {Array.from(links.values()).map((project) => (
        <Link key={project.project_id} to={`/projects/${encodeURIComponent(project.project_id)}`}
          className="rounded-full border px-2 py-0.5 text-foreground hover:border-primary/40 hover:text-primary">
          {project.name}
          {project.status === "archived" && <span className="text-muted-foreground"> · {t("projects.status_archived")}</span>}
        </Link>
      ))}
    </div>}
    {allowLink && <LinkResearch
      evidence={runId !== undefined ? { run_id: runId, report_sha256: reportPin } : { study_id: studyId, report_sha256: reportPin }}
      onLinked={p => setAdded(rows => [...rows.filter(row => row.project_id !== p.project_id), p])}
    />}
  </>;
}
