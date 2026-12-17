import type { GoalCriterion, GoalEvidence } from "./api";

type EvidenceSnapshot = { evidence: ReadonlyArray<Pick<GoalEvidence, "criterion_id">> };

export function isCriterionStatusMet(status: string): boolean {
  return !["", "pending", "open", "unsatisfied"].includes(status.toLowerCase());
}

export function criterionEvidenceCount(snapshot: EvidenceSnapshot, criterionId: string): number {
  return snapshot.evidence.filter((item) => item.criterion_id === criterionId).length;
}

export function criterionCovered(snapshot: EvidenceSnapshot, criterion: Pick<GoalCriterion, "criterion_id" | "status">): boolean {
  return isCriterionStatusMet(criterion.status) || criterionEvidenceCount(snapshot, criterion.criterion_id) > 0;
}
