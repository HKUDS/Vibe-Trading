import { useTranslation } from "react-i18next";
import { cn } from "@/lib/utils";
import type { IdeaKind } from "@/lib/api";

export const IDEA_KINDS: IdeaKind[] = ["hypothesis", "strategy", "factor"];
/** `src/projects/models.py` STAGES. */
export const IDEA_STAGES = ["exploring", "testing", "validated", "rejected", "monitoring"] as const;
/** `ArtifactStatus` values, the lifecycle of a strategy or factor. */
const LIFECYCLES = ["created", "benching", "active", "monitoring", "decayed", "disabled"] as const;

const pill = "inline-flex items-center rounded-full border px-2 py-0.5 text-[11px]";

function known<T extends string>(values: readonly T[], value: string): value is T {
  return (values as readonly string[]).includes(value);
}

export function StatusBadge({ status }: { status: string }) {
  const { t } = useTranslation();
  const archived = status === "archived";
  return (
    <span className={cn(pill, archived ? "text-muted-foreground" : "border-success/40 bg-success/10 text-success")}>
      {t(archived ? "projects.status_archived" : "projects.status_active")}
    </span>
  );
}

export function StageBadge({ stage }: { stage: string }) {
  const { t } = useTranslation();
  const tone = stage === "validated" ? "border-success/40 bg-success/10 text-success"
    : stage === "rejected" ? "border-danger/40 bg-danger/10 text-danger" : "text-muted-foreground";
  return (
    <span className={cn(pill, tone)}>
      <span className="sr-only">{t("projects.stage")}: </span>
      {known(IDEA_STAGES, stage) ? t(`projects.stage_${stage}`) : stage}
    </span>
  );
}

export function LifecycleBadge({ lifecycle }: { lifecycle: string }) {
  const { t } = useTranslation();
  const tone = lifecycle === "active" ? "border-primary/40 bg-primary/10 text-primary"
    : lifecycle === "decayed" || lifecycle === "disabled" ? "border-warning/50 bg-warning/10" : "text-muted-foreground";
  return (
    <span className={cn(pill, tone)}>
      <span className="sr-only">{t("projects.lifecycle")}: </span>
      {known(LIFECYCLES, lifecycle) ? t(`projects.lifecycle_${lifecycle}`) : lifecycle}
    </span>
  );
}
