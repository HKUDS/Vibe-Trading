import { expect, it } from "vitest";
import { criterionCovered, criterionEvidenceCount } from "../goal-criteria";

it("counts only evidence attached to the selected criterion", () => {
  const snapshot = { evidence: [{ criterion_id: "a" }, {}, { criterion_id: "a" }] };
  expect(criterionEvidenceCount(snapshot, "a")).toBe(2);
  expect(criterionCovered(snapshot, { criterion_id: "a", status: "pending" })).toBe(true);
  expect(criterionCovered(snapshot, { criterion_id: "b", status: "OPEN" })).toBe(false);
  expect(criterionCovered(snapshot, { criterion_id: "b", status: "met" })).toBe(true);
});
