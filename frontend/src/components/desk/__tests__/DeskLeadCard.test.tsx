import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { api } from "@/lib/api";
import { DeskLeadCard } from "../DeskLeadCard";
import { DeskReport } from "../DeskReport";
import type { DeskLeadRun } from "../types";

const run: DeskLeadRun = {
  run_id: "committee", status: "running", title: "Investment committee",
  summary: "", error: null, missing_steps: ["bear"], unverified_count: 0,
  evidence_ids: [], usage: {}, subtasks: [{
    step_id: "bull", role_id: "builtin/bull_bear_debate", status: "complete",
    attempt_id: "bull-1", tokens_used: 20, elapsed_seconds: 3,
  }],
};

beforeEach(async () => { await i18n.changeLanguage("en"); });
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

it("polls independently, links to the run and stops after the partial verdict", async () => {
  vi.useFakeTimers();
  const read = vi.spyOn(api, "getSwarmRun").mockResolvedValueOnce({ lead: run }).mockResolvedValue({
    lead: { ...run, status: "partial", summary: "One role remains outstanding." },
  });
  await act(async () => { render(<DeskLeadCard runId={run.run_id} />, { wrapper: MemoryRouter }); });

  expect(screen.getByRole("link", { name: run.title })).toHaveAttribute("href", "/desk/runs/committee");
  expect(screen.getByRole("progressbar")).toHaveAttribute("value", "1");
  expect(screen.getByRole("progressbar")).toHaveAttribute("max", "2");

  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(screen.getByText("Partial")).toBeVisible();
  expect(screen.getByText("One role remains outstanding.")).toBeVisible();
  expect(screen.queryByRole("progressbar")).toBeNull();
  await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
  expect(read).toHaveBeenCalledTimes(2);
});

it("opens footnotes that refer to evidence in the lead projection", async () => {
  const read = vi.spyOn(api.desk, "evidence").mockResolvedValue({
    node_id: "lead",
    snapshot: { snapshot_id: "snapshot", version: 1, evidence_ids: ["E1"] },
    projection: {
      as_of: "2026-12-11T12:00:00Z", projection_hash: "hash",
      records: [{
        evidence_id: "E1", subject: "NVDA.US", field: "revenue",
        source: "Preview source", locator: "fixture:revenue", value: 10,
        unit: null, currency: null, adjustment: null, observed_at: null, available_at: null,
        retrieved_at: "2026-12-11T12:00:00Z",
      }],
    },
  });
  render(<DeskReport runId="committee" markdown={"## Findings\n\n> [E1] · [E2]"}
    debates={[]} leadEvidence={["E1"]} />, { wrapper: MemoryRouter });

  fireEvent.click(screen.getByRole("button", { name: /E1/ }));
  expect(await screen.findByText("Preview source")).toBeVisible();
  expect(read).toHaveBeenCalledExactlyOnceWith("committee", undefined, undefined);
  expect(screen.queryByRole("button", { name: /E2/ })).toBeNull();
});
