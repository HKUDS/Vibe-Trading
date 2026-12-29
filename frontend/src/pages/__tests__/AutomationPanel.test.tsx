import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { vi, expect, it } from "vitest";
import { AutomationPanel, ResearchControls } from "../AutomationPanel";
import { request } from "@/lib/api";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const task = {
  id: "paper:one",
  revision: "reviewed",
  kind: "paper",
  label: "First account",
  enabled: 1,
  ai: 0,
  due: 2_000_000_000,
  queued: 0,
  running: false,
  host: "api",
  details: { last_success: "2026-12-11" },
  history: [],
};

function respond(changes = {}) {
  vi.mocked(request).mockResolvedValueOnce({
    tasks: [{ ...task, ...changes }],
    total: 1,
    allowed: true,
    paper_allowed: true,
    research: { executable: true },
  });
}

it("shows first-run status, then pauses without promising another date", async () => {
  respond({ details: {} });
  render(<AutomationPanel account="one" />);
  expect(await screen.findByText("automation.never")).toBeVisible();
  expect(screen.getByText(/automation.on/)).toBeVisible();
  vi.mocked(request).mockResolvedValueOnce({ accepted: true });
  respond({ enabled: 0 });
  fireEvent.click(screen.getByText("automation.pause"));
  expect(await screen.findByText("automation.resume")).toBeVisible();
  expect(screen.getByText("—")).toBeVisible();
  expect(request).toHaveBeenCalledWith(
    "/api/automations?key=paper%3Aone&action=pause&revision=reviewed",
    { method: "POST" },
  );
});

it("keeps historical progress separate from offline execution", async () => {
  respond({
    host: null,
    history: [{ seq: 1, ended: 1_790_000_000, outcome: "settled", calls: 0 }],
  });
  render(<AutomationPanel account="one" />);
  expect(await screen.findByText("automation.offline")).toBeVisible();
  expect(screen.getByText(/2026-12-11/)).toBeVisible();
  expect(screen.getByText("paper.advance")).toBeEnabled();
  expect(screen.getByText("automation.unknown")).toBeVisible();
});

it("keeps thesis review dates visible and excludes AI diagnosis", async () => {
  respond({
    id: "thesis:AAPL",
    kind: "thesis",
    label: "AAPL",
    details: {
      horizons: { "1M": "2026-07-01", "3M": "2026-09-01" },
      reviews: ["| 1M | 2026-07-01 | +1% |"],
    },
  });
  render(
    <MemoryRouter>
      <AutomationPanel />
    </MemoryRouter>,
  );
  await waitFor(() => expect(screen.getByText(/✓ 1M/)).toBeVisible());
  expect(screen.getByRole("cell", { name: "+1%" })).toBeVisible();
  expect(screen.getByText(/3M/)).toBeVisible();
  expect(screen.queryByRole("checkbox")).toBeNull();
});


it("sends the reviewed revision when controlling research", async () => {
  const refresh = vi.fn().mockResolvedValue(undefined);
  vi.mocked(request).mockResolvedValueOnce({});
  render(<ResearchControls id="daily" revision="reviewed" failed={false} refresh={refresh} />);
  fireEvent.click(screen.getByText("automation.pause"));
  await waitFor(() => expect(refresh).toHaveBeenCalled());
  expect(request).toHaveBeenCalledWith(
    "/scheduled-runs/daily/automation?action=pause&revision=reviewed",
    { method: "POST" },
  );
});

it("retries an unavailable snapshot without claiming an empty list or exposing diagnostics", async () => {
  vi.mocked(request).mockRejectedValueOnce(new Error("/private/path"))
    .mockResolvedValueOnce({ total: 0, tasks: [], research: { enabled: false, running: false } });
  render(<MemoryRouter><AutomationPanel /></MemoryRouter>);
  expect(await screen.findByText("connection.requestFailed")).toBeVisible();
  expect(screen.queryByText(/private|automation.empty/)).toBeNull();
  fireEvent.click(screen.getByText("scheduled.retry"));
  expect(await screen.findByText("automation.empty")).toBeVisible();
  expect(screen.getByRole("link", { name: /paper.newAccount/ })).toHaveAttribute("href", "/paper-trading?setup=tracking");
  expect(screen.queryByText("scheduled.pauseResearch")).toBeNull();
});

it.each([
  [{ enabled: true, running: false }, "schedulerStopped"],
  [{ enabled: true, running: true, executable: true }, "schedulerRunning"],
  [undefined, "schedulerUnknown"],
])("keeps scheduler status separate from tracking jobs (%s)", async (research, key) => {
  vi.mocked(request).mockResolvedValueOnce({ total: 0, tasks: [], research });
  render(<AutomationPanel scheduleOnly />);
  expect(await screen.findByText("scheduled." + key)).toBeVisible();
});

it("returns to the last available page when the final task disappears", async () => {
  vi.mocked(request).mockClear()
    .mockResolvedValueOnce({ tasks: [task], total: 26 })
    .mockResolvedValueOnce({ tasks: [], total: 25 });
  respond({ label: "Remaining task" });
  render(<MemoryRouter><AutomationPanel /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "reports.next" }));
  expect(await screen.findByText("Remaining task")).toBeVisible();
  expect(vi.mocked(request).mock.calls.map(([url]) => url)).toEqual([
    "/api/automations?offset=0", "/api/automations?offset=25", "/api/automations?offset=0",
  ]);
});

it("changes only research dispatch and displays the server result", async () => {
  const running = { enabled: true, running: true, paused: false, executable: true };
  const paused = { ...running, paused: true, executable: false };
  vi.mocked(request).mockResolvedValueOnce({ total: 0, tasks: [], research: running })
    .mockResolvedValueOnce(paused)
    .mockResolvedValueOnce({ total: 0, tasks: [], research: paused })
    .mockRejectedValueOnce(new Error("Denied"));
  render(<AutomationPanel scheduleOnly />);
  fireEvent.click(await screen.findByText("scheduled.pauseResearch"));
  expect(await screen.findByText("scheduled.schedulerPaused")).toBeVisible();
  expect(request).toHaveBeenCalledWith("/scheduled-runs/status", {
    method: "PUT", body: JSON.stringify({ paused: true }),
  });
  fireEvent.click(screen.getByText("scheduled.resumeResearch"));
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.getByText("scheduled.schedulerPaused")).toBeVisible();
});

it("explains account incidents in the current status and history", async () => {
  respond({
    details: { reason: "strategy_digest_mismatch" },
    history: [{ seq: 1, ended: 1_790_000_000, outcome: "incident", reason: "cashflow_break", calls: 0 }],
  });
  render(<AutomationPanel account="one" />);
  expect(await screen.findByText("automation.strategyCheck")).toBeVisible();
  fireEvent.click(screen.getByText("automation.history"));
  expect(screen.getByText(/portfolio.comparison.flowBreak/)).toBeVisible();
  expect(screen.queryByText(/strategy_digest_mismatch|cashflow_break/)).toBeNull();
});
