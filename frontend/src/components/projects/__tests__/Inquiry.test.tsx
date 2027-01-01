import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import i18n from "@/i18n";
import type { ProjectIdea } from "@/lib/api";
import { InquiryResult } from "../Inquiry";
import type { DocumentRow, Data } from "../researchInputs";

function row(revision: string, schema: string, document: Data): DocumentRow {
  return { revision, schema: schema + "/v1", document, created_at: "2026-01-02" };
}
it("pins a quantitative start, distinguishes a correction and opens a separate scenario", async () => {
  await i18n.changeLanguage("en");
  const f = row("f", "financial-facts", {
    facts: [
      { metric: "revenue", verification_status: "verified", period_end: "2025-03-31", scope: "annual" },
    ],
  });
  const th = row("t", "thesis-case", { input: { facts: ["f"], claim: "Scope", driver: "gross_margin" } });
  const rev = row("r", "thesis-review", { input: { case_ref: "t" } });
  const a = row("a", "research-inquiry", {
    input: { action: "evaluate", review: "r", plan: "p" },
    result: {
      case_ref: "t",
      outcome: "alternative",
      mean: 0.39,
      dependencies: [
        { revision: "f", statement: "Pricing", status: "preserved" },
        { revision: "f", statement: "Volume", status: "review", new_period: ["q2"] },
      ],
    },
  });
  const props = {
    history: [f, th, rev, a],
    idea: { idea_id: "i" } as ProjectIdea,
    select: vi.fn(),
    begin: vi.fn(),
  };
  const ui = render(<InquiryResult {...props} current={f} />);
  fireEvent.click(screen.getByText(/2025-03-31/));
  expect(props.begin).toHaveBeenLastCalledWith(
    "inquiry",
    expect.objectContaining({ case_ref: "t", anomaly: expect.objectContaining({ revision: "f" }) }),
  );
  ui.rerender(<InquiryResult {...props} current={a} />);
  expect(screen.getByText("Pricing").parentElement).toHaveTextContent("Preserved");
  expect(screen.getByText("Volume").parentElement).toHaveTextContent("Review correction");
  fireEvent.click(screen.getByText("q2"));
  expect(props.select).toHaveBeenCalledWith("q2");
  fireEvent.click(screen.getByText("Local scenario"));
  expect(props.begin).toHaveBeenLastCalledWith(
    "inquiry",
    expect.objectContaining({ action: "scenario", field: "gross_margin", assessment: "a" }),
  );
});
