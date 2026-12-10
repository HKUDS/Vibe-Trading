import { useEffect, useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { FolderKanban } from "lucide-react";
import { api, type LinkedProject } from "@/lib/api";

/**
 * The research projects that link a run or a Research Lab study. Renders
 * nothing when none do, or when the lookup fails: it is context, not the page.
 */
export function LinkedProjects({ runId, studyId }: { runId?: string; studyId?: string }) {
  const { t } = useTranslation();
  const [projects, setProjects] = useState<LinkedProject[]>([]);

  useEffect(() => {
    setProjects([]);
    const target = runId ? { run_id: runId } : studyId ? { study_id: studyId } : null;
    if (!target) return;
    let active = true;
    Promise.resolve()
      .then(() => api.getLinkedProjects(target))
      .then((result) => { if (active) setProjects(result.projects ?? []); })
      .catch(() => { if (active) setProjects([]); });
    return () => { active = false; };
  }, [runId, studyId]);

  if (projects.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs" aria-label={t("projects.linkedProjects")} role="group">
      <span className="inline-flex items-center gap-1 text-muted-foreground"><FolderKanban className="h-3.5 w-3.5" aria-hidden />{t("projects.linkedProjects")}</span>
      {projects.map((project) => (
        <Link key={project.project_id} to={`/projects/${encodeURIComponent(project.project_id)}`}
          className="rounded-full border px-2 py-0.5 text-foreground hover:border-primary/40 hover:text-primary">
          {project.name}
          {project.status === "archived" && <span className="text-muted-foreground"> · {t("projects.status_archived")}</span>}
        </Link>
      ))}
    </div>
  );
}
