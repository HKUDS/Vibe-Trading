import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import type { ProjectIdea } from "@/lib/api";
import { ResearchBook } from "../ResearchBook";
import { draft, revise, schemas } from "../researchInputs";

const request = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ request, api: {} }));
beforeAll(async () => {
  await i18n.changeLanguage("en");
});
beforeEach(() => request.mockReset());
const idea = {
  idea_id: "idea_1",
  project_id: "prj_1",
  kind: "hypothesis",
  instruments: ["DEMO"],
} as ProjectIdea;
const mount = (item = idea) =>
  render(
    <MemoryRouter>
      <ResearchBook idea={item} />
    </MemoryRouter>,
  );

it("separates eligible forward records from catch-up returns", async () => {
  request.mockResolvedValue({
    stages: [
      { stage: "shadow", source: "qualifies", total_return: 0.12 },
      { stage: "shadow", reason: "late_decision", source: "replayed", total_return: 9 },
    ],
  });
  mount({ ...idea, kind: "strategy" });
  expect(await screen.findByText("12%")).toBeInTheDocument();
  expect(screen.getByText(/replayed/)).toHaveTextContent(i18n.t("casebook.late_decision"));
  expect(screen.queryByText("900%")).toBeNull();
});
it("preserves source, opening and revision in the review draft", () => {
  const a = {
    schema: schemas.thesis,
    revision: "a",
    created_at: "",
    document: { input: { ...draft("thesis", idea, []), facts: ["f1"] } },
  };
  const b = {
    schema: schemas.review,
    revision: "b",
    created_at: "",
    document: { input: { case_ref: "a", observations: ["f2"] }, alignment: { opening: { revenue: 7 } } },
  };
  expect(revise(b, [a, b])).toMatchObject({
    facts: ["f1", "f2"],
    review_ref: "b",
    reason: "",
    opening: { revenue: 7 },
  });
});
it("requires explicit watch confirmation and preserves a refused draft", async () => {
  request
    .mockResolvedValueOnce({ documents: [] })
    .mockResolvedValueOnce({ rule: "Review", added: ["DEMO"], members: ["DEMO"], removed: [] })
    .mockRejectedValueOnce(new Error("Changed"));
  mount();
  await waitFor(() => expect(screen.getByRole("button", { name: i18n.t("casebook.add") })).toBeEnabled());
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "watch" } });
  fireEvent.change(screen.getByLabelText(i18n.t("casebook.rule")), { target: { value: "Review" } });
  fireEvent.click(screen.getByRole("button", { name: i18n.t("casebook.preview") }));
  const button = await screen.findByRole("button", { name: i18n.t("projects.save") });
  expect(JSON.parse(request.mock.calls[1][1].body).confirm).toBe(false);
  fireEvent.click(button);
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(JSON.parse(request.mock.calls[2][1].body)).toMatchObject({
    confirm: true,
    input: { members: ["DEMO"] },
  });
});

it("opens an archived case and links a quote to its exact evidence revision", async () => {
  const { NoteResearch } = await import("../ResearchResults");
  render(
    <NoteResearch
      idea="idea_1"
      schema={schemas.thesis}
      text={JSON.stringify({
        input: {
          claim: "Pricing power",
          evidence_refs: [{ revision: "note_1_r2", locator: "A", quote: "Discounts" }],
        },
        valuation: { bridge: { A: 10, B: 12, C: 11, facts: 2, assumptions: -1, total: 1 } },
      })}
    />,
  );
  expect(screen.getByRole("link", { name: /note_1_r2/ })).toHaveAttribute(
    "href",
    "?idea=idea_1&revision=note_1_r2",
  );
  expect(screen.getByText("C − A")).toBeVisible();
});
