import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, expect, it, vi } from "vitest";
import { request } from "@/lib/api";
import { TaskInbox } from "../TaskInbox";
vi.mock("@/lib/api", () => ({ request: vi.fn() }));
const api = vi.mocked(request);
beforeEach(() => {
  api.mockReset().mockResolvedValue({
    worker: true,
    counts: { active: 0, attention: 1, history: 0 },
    total: 1,
    rules: [],
    items: [
      {
        id: "one",
        state: "review",
        kind: "research",
        symbol: "AAPL.US",
        updated: 1,
        tries: 0,
      },
    ],
  });
});
function mount() {
  render(
    <MemoryRouter>
      <TaskInbox />
    </MemoryRouter>,
  );
}
it("opens a notification by ticket, focuses the receipt and can return to the normal list", async () => {
  render(<MemoryRouter initialEntries={["/scheduled?task=one"]}><TaskInbox /></MemoryRouter>);
  expect(await screen.findByRole("article")).toHaveFocus();
  expect(api).toHaveBeenCalledWith("/api/inbox?ticket=one&limit=1");
  fireEvent.click(screen.getByRole("button", {name: /^All\b/}));
  await waitFor(() => expect(api).toHaveBeenCalledWith("/api/inbox?view=all&offset=0&limit=6"));
});

it("never displays the first task in place of an unavailable notification result", async () => {
  render(<MemoryRouter initialEntries={["/scheduled?task=other"]}><TaskInbox /></MemoryRouter>);
  expect(await screen.findByRole("status")).toHaveTextContent(/connection/);
  expect(screen.queryByRole("article")).toBeNull();
});

it("approves a single receipt and reloads", async () => {
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith(
      "/api/inbox/items/one/approve",
      expect.objectContaining({ method: "POST" }),
    ),
  );
});
it("defaults to review and supports external observations", async () => {
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /Event rules/ }));
  fireEvent.change(screen.getByLabelText("Source"), {
    target: { value: "feed" },
  });
  fireEvent.change(screen.getByPlaceholderText("earnings.surprise"), {
    target: { value: "earnings.surprise" },
  });
  fireEvent.click(screen.getByRole("button", { name: /Save/ }));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith(
      "/api/inbox/rules",
      expect.objectContaining({ method: "POST" }),
    ),
  );
  expect(
    JSON.parse(
      String(
        api.mock.calls.find(([url]) => url === "/api/inbox/rules")![1]?.body,
      ),
    ),
  ).toMatchObject({
    source: "feed",
    topic: "earnings.surprise",
    mode: "review",
    cooldown: 3600,
  });
});
it("keeps inbox outages separate from scheduler form alerts", async () => {
  api.mockRejectedValueOnce(new Error("offline"));
  mount();
  expect(await screen.findByRole("status")).toHaveTextContent(/connection/);
  expect(screen.queryByRole("alert")).toBeNull();
});
it("renders real markdown findings and hides process controls on a managed host", async () => {
  api.mockResolvedValueOnce({
    worker: true,
    managed: true,
    counts: { active: 0, attention: 0, history: 1 },
    total: 1,
    rules: [],
    items: [
      {
        id: "investigation",
        kind: "agent",
        symbol: "MSFT.US",
        updated: 1,
        state: "completed",
        run_id: "verified",
        result: {
          summary: "**No advantage**\n\n- compare the benchmark",
          evidence: ["backtest"],
          total_return: 0.0485,
        },
      },
    ],
  });
  mount();
  fireEvent.click(await screen.findByText(/View findings/));
  expect(screen.getByText("No advantage").tagName).toBe("STRONG");
  expect(screen.getByText(/Server managed/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Finish and stop" })).toBeNull();
  expect(screen.getByRole("link")).toHaveAttribute("href", "/runs/verified");
});
it("shows measured progress, opens variants and submits instructions", async () => {
  api.mockResolvedValueOnce({
    worker: true,
    counts: { active: 1, history: 0, attention: 0 },
    total: 1,
    rules: [],
    items: [
      {
        id: "live",
        kind: "agent",
        symbol: "AAPL.US",
        state: "running",
        tries: 1,
        updated: 1,
        result: {
          iterations: 8,
          limit: 50,
          timeline: [{ tool: "backtest", status: "completed", seconds: 2.3 }],
          variants: [
            {
              fast: 10,
              slow: 40,
              run_id: "variant",
              total_return: 0.1,
              max_drawdown: -0.2,
            },
          ],
        },
      },
    ],
  });
  mount();
  expect(
    (await screen.findByText("MA 10/40")).closest("a")?.getAttribute("href"),
  ).toBe("/runs/variant");
  expect(screen.queryByText("5,000%")).toBeNull();
  fireEvent.click(screen.getByText("Add instructions"));
  const input = screen.getByLabelText("Add instructions");
  fireEvent.change(input, { target: { value: "Stress volatility" } });
  fireEvent.submit(input.closest("form")!);
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/api/inbox/items/live/steer", {
      method: "POST",
      body: JSON.stringify({ message: "Stress volatility" }),
    }),
  );
});
