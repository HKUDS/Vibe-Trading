import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { api } from "@/lib/api";
import type { DeskDefinition } from "@/components/desk/types";
import type { SwarmRunStatus } from "@/types/agent";
import { SwarmStatusCard } from "../SwarmStatusCard";

const definition: DeskDefinition = {
  definition_id: "user/credit-research",
  display_name: "Credit: 収益 & FX",
  revision: 1,
  schema_version: 1,
  nodes: [],
  edges: [],
};
const status: SwarmRunStatus = {
  runId: "run-1",
  kind: "desk",
  preset: definition.definition_id,
  status: "completed",
  currentLayer: 0,
  totalLayers: 0,
  startedAt: 0,
  agents: [],
};

beforeEach(async () => {
  await i18n.changeLanguage("en");
});

it("shows the migrated name and secondary ID in the Desk chat card", async () => {
  const getDefinition = vi.spyOn(api.desk, "definition").mockResolvedValue(definition);
  render(<SwarmStatusCard status={status} />, { wrapper: MemoryRouter });

  const title = await screen.findByText("Credit: 収益 & FX");
  expect(title.parentElement).toHaveClass("font-semibold");
  expect(screen.getByText(definition.definition_id)).toHaveClass("font-mono", "text-xs");
  expect(screen.getByRole("link", { name: "View in Desk" })).toHaveAttribute("href", "/desk/runs/run-1");
  expect(getDefinition).toHaveBeenCalledExactlyOnceWith(definition.definition_id, expect.any(AbortSignal));
});

it("keeps the localized label for a bare built-in preset with no display name", async () => {
  const getDefinition = vi.spyOn(api.desk, "definition")
    .mockResolvedValue({ ...definition, definition_id: "builtin/etf_allocation_desk", display_name: null });
  await act(async () => {
    render(<SwarmStatusCard status={{ ...status, preset: "etf_allocation_desk" }} />, { wrapper: MemoryRouter });
  });

  expect(getDefinition).toHaveBeenCalledExactlyOnceWith("builtin/etf_allocation_desk", expect.any(AbortSignal));
  expect(screen.getByText("ETF Allocation Desk")).toBeVisible();
  expect(screen.queryByText("builtin/etf_allocation_desk")).toBeNull();
});

it("cancels the stale Desk name lookup when the chat card switches to a classic run", async () => {
  const pending = Promise.withResolvers<DeskDefinition>();
  const getDefinition = vi.spyOn(api.desk, "definition").mockReturnValue(pending.promise);
  const { rerender } = render(<SwarmStatusCard status={status} />, { wrapper: MemoryRouter });
  const signal = getDefinition.mock.calls[0][1];

  rerender(<SwarmStatusCard status={{ ...status, kind: "classic", preset: "demo_team" }} />);
  await act(async () => pending.resolve(definition));

  expect(signal?.aborted).toBe(true);
  expect(getDefinition).toHaveBeenCalledOnce();
  expect(screen.getByText("Demo team")).toBeVisible();
  expect(screen.queryByText("Credit: 収益 & FX")).toBeNull();
});


it("resumes a partial Desk without displaying its old report as the new result", async () => {
  localStorage.clear();
  const getRun = Promise.withResolvers<Record<string, unknown>>();
  vi.spyOn(api, "getSwarmRun").mockReturnValue(getRun.promise);
  vi.spyOn(api.desk, "definition").mockResolvedValue(definition);
  const retry = vi.spyOn(api, "retrySwarmRun").mockResolvedValue({ id: "next-desk", status: "pending", preset_name: definition.definition_id });
  const { unmount } = render(<SwarmStatusCard status={{ ...status, revision: 1,
    reportIsPartial: true, finalReport: "Old partial findings", total_input_tokens: 12345,
  }} />, { wrapper: MemoryRouter });
  expect(screen.getByText("Old partial findings")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Resume unfinished work" }));
  await waitFor(() => expect(retry).toHaveBeenCalledExactlyOnceWith("run-1", true));
  await waitFor(() => expect(screen.getByRole("link", { name: "View in Desk" })).toHaveAttribute("href", "/desk/runs/next-desk"));
  expect(screen.queryByText("Old partial findings")).toBeNull();
  expect(screen.queryByText("12,345")).toBeNull();
  expect(screen.queryByRole("button", { name: "Resume unfinished work" })).toBeNull();
  unmount();
  localStorage.clear();
});
