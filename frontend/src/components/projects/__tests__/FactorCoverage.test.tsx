import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import type { ProjectIdea } from "@/lib/api";
import { ExtensionEditor, ExtensionResult } from "../ResearchExtensions";
import type { DocumentRow } from "../researchInputs";

it.each([false, true])("shows the signal-visible roster and incomplete membership (deduplicated=%s)", async (compact) => {
  await i18n.changeLanguage("en");
  const current = {
    schema: "factor-search/v1", revision: "note_1_r1", created_at: "",
    document: { result: { attempts: [{ round: 1, status: "insufficient", score: null, coverage: [
      { day: "2024-09-23", roster_day: "2024-09-23", known_on: "2024-09-09",
        known_at: "2024-09-09T13:30:00+00:00", members: ["PLTR.US"], missing: [],
        unavailable: [], unknown_membership: [], coverage: 1 },
      { day: "2024-09-24", members: [], missing: [], unavailable: [], unknown_membership: ["AAL.US"], coverage: null },
    ] }] } },
  } as DocumentRow;
  if (compact) {
    const result = current.document.result as { attempts: { coverage?: unknown[]; coverage_refs?: string[] }[]; coverage_catalog?: Record<string, unknown> };
    const coverage = result.attempts[0].coverage!;
    result.coverage_catalog = { a: coverage[0], b: coverage[1] };
    result.attempts[0].coverage_refs = ["a", "b"];
    delete result.attempts[0].coverage;
  }
  render(<MemoryRouter><ExtensionResult current={current} history={[]} idea={{ idea_id: "i" } as ProjectIdea}
    begin={vi.fn()} select={vi.fn()} /></MemoryRouter>);
  const tables = screen.getAllByRole("table");
  const coverage = within(tables[1]);
  expect(coverage.getByText("PLTR.US")).toBeVisible();
  expect(coverage.getByText("2024-09-09T13:30:00+00:00")).toBeVisible();
  expect(coverage.getByText("100%")).toBeVisible();
  expect(coverage.getByText("AAL.US")).toBeVisible();
  expect(screen.queryByText("0%")).toBeNull();
});

it("selects the saved historical panel without retaining inline prices or a second roster", async () => {
  await i18n.changeLanguage("en");
  const change = vi.fn();
  render(<ExtensionEditor mode="factorSearch" idea={{ idea_id: "i" } as ProjectIdea} history={[
    { schema: "history-panel/v1", revision: "note_panel_r1", created_at: "", document: {} },
  ]} form={{ base: ["local:formula0"], budget: 1, bars: [{ close: 1 }], source: "old sample",
    membership: [], theme: "old_screen" }} change={change} fail={vi.fn()} />);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "note_panel_r1" } });
  const value = change.mock.calls[0][0];
  expect(value).toMatchObject({ panel: "note_panel_r1", base: ["local:formula0"], budget: 1 });
  for (const field of ["bars", "source", "membership", "theme"]) expect(value).not.toHaveProperty(field);
});
