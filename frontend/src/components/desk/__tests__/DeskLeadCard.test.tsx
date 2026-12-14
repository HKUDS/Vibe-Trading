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
  required_progress: { completed: 1, total: 2 },
  evidence_ids: [], usage: {}, subtasks: [{
    step_id: "bull", role_id: "builtin/bull_bear_debate", status: "complete",
    attempt_id: "bull-1", tokens_used: 20, elapsed_seconds: 3,
  }, {
    step_id: "bear", role_id: "builtin/bull_bear_debate", status: "failed",
    attempt_id: "bear-1", tokens_used: 3, elapsed_seconds: 1,
  }, {
    step_id: "optional", role_id: "builtin/bull_bear_debate", status: "complete",
    attempt_id: "optional-1", tokens_used: 7, elapsed_seconds: 2,
  }],
};

beforeEach(async () => { localStorage.clear(); await i18n.changeLanguage("en"); });
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

it("polls independently, links to the run and stops after the partial verdict", async () => {
  vi.useFakeTimers();
  const read = vi.spyOn(api, "getSwarmRun").mockResolvedValueOnce({ lead: run }).mockResolvedValue({
    lead: { ...run, status: "partial", summary: "One role remains outstanding." },
  });
  await act(async () => { render(<DeskLeadCard runId={run.run_id} />, { wrapper: MemoryRouter }); });

  expect(screen.getByRole("link", { name: run.title })).toHaveAttribute("href", "/desk/runs/committee");
  const progress = screen.getByRole("progressbar", { name: "Required steps completed" });
  expect(progress).toHaveAttribute("value", "1");
  expect(progress).toHaveAttribute("max", "2");

  await act(async () => { vi.advanceTimersByTime(2000); });
  expect(screen.getByText("Partial")).toBeVisible();
  expect(screen.getByText("One role remains outstanding.")).toBeVisible();
  expect(screen.queryByRole("progressbar")).toBeNull();
  await act(async () => { vi.advanceTimersByTime(6000); });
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
  render(<DeskReport runId="committee" markdown={'## Findings\n\n> [E1] · [E2]\n\n<!-- desk-citations-v2 [[15,19,"E1"]] -->'}
    debates={[]} leadEvidence={["E1"]} />, { wrapper: MemoryRouter });

  fireEvent.click(screen.getByRole("button", { name: /E1/ }));
  expect(await screen.findByText("Preview source")).toBeVisible();
  expect(read).toHaveBeenCalledExactlyOnceWith("committee", undefined, undefined);
  expect(screen.queryByRole("button", { name: /E2/ })).toBeNull();
});


it.each([true, false])("restarts unfinished Desk chat research with resume=%s", async (resume) => {
  const next = Promise.withResolvers<Record<string, unknown>>();
  const read = vi.spyOn(api, "getSwarmRun").mockResolvedValueOnce({ lead: { ...run, status: "partial" } }).mockReturnValue(next.promise);
  const retry = vi.spyOn(api, "retrySwarmRun").mockResolvedValue({ id: "next-run", status: "pending", preset_name: "user/research" });
  await act(async () => { render(<DeskLeadCard runId={run.run_id} title="Research" />, { wrapper: MemoryRouter }); });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: resume ? "Resume unfinished work" : "Run again from scratch" })));
  expect(retry).toHaveBeenCalledExactlyOnceWith(run.run_id, resume);
  expect(read).toHaveBeenLastCalledWith("next-run");
  expect(screen.getByRole("link")).toHaveAttribute("href", "/desk/runs/next-run");
  expect(screen.queryByText("Partial")).toBeNull();
  expect(localStorage.getItem(`swarm-continuation:${run.run_id}`)).toBe("next-run");
});


it("hides unsupported actions on archived Desk chat history", async () => {
  vi.spyOn(api, "getSwarmRun").mockResolvedValue({ lead: { ...run, status: "failed" }, can_resume: false, can_retry: false });
  await act(async () => { render(<DeskLeadCard runId={run.run_id} />, { wrapper: MemoryRouter }); });
  expect(screen.getByText("Failed")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Resume unfinished work" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Run again from scratch" })).toBeNull();
});
