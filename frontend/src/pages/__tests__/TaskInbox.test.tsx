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
it("explains why a revoked portfolio review cannot be approved", async () => {
  mount();
  const approve = await screen.findByRole("button", { name: "Confirm" });
  api.mockRejectedValueOnce(new Error("weight_revoked"));
  fireEvent.click(approve);
  expect((await screen.findByRole("alert")).textContent).toContain("Check the portfolio and subscription");
  expect(approve.isConnected).toBe(true);
});
it("defaults to review and supports external observations", async () => {
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /Event rules/ }));
  fireEvent.change(screen.getByPlaceholderText("AAPL"), { target: { value: "msft" } });
  fireEvent.change(screen.getByLabelText("Source"), { target: { value: "api" } });
  fireEvent.change(screen.getByLabelText("API · Source"), {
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
    symbol: "MSFT.US",
    source: "feed",
    topic: "earnings.surprise",
    mode: "review",
    cooldown: 3600,
  });
});
it("accepts plain US tickers, blocks unsupported markets and sends the chosen interval in seconds", async () => {
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /Event rules/ }));
  const ticker = screen.getByPlaceholderText("AAPL");
  const save = screen.getByRole("button", { name: /Save/ });
  expect(save).toBeDisabled();
  fireEvent.change(ticker, { target: { value: "0700.HK" } });
  expect(save).toBeDisabled();
  fireEvent.change(ticker, { target: { value: "msft" } });
  fireEvent.change(screen.getByLabelText(/Minimum time between alerts/), { target: { value: "900" } });
  fireEvent.click(save);
  await waitFor(() => expect(api).toHaveBeenCalledWith("/api/inbox/rules", expect.anything()));
  const body = JSON.parse(String(api.mock.calls.find(([url]) => url === "/api/inbox/rules")![1]?.body));
  expect(body).toMatchObject({ symbol: "MSFT.US", cooldown: 900, mode: "review" });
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

it.each([false, true])("shares weight drivers only on explicit opt-in (%s)", async (share) => {
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /Event rules/ }));
  fireEvent.change(screen.getByPlaceholderText("AAPL"), { target: { value: "msft" } });
  for (const value of ["agent", "portfolio_weight_pp"]) {
    const option = document.querySelector(`option[value="${value}"]`)!;
    fireEvent.change(option.closest("select")!, { target: { value } });
  }
  const checkbox = screen.getByRole("checkbox", { name: /Share price, FX/ });
  expect(checkbox).not.toBeChecked();
  if (share) fireEvent.click(checkbox);
  fireEvent.change(screen.getByRole("textbox", { name: /objective|research|question/i }), {
    target: { value: "Explain the move" },
  });
  fireEvent.submit(checkbox.closest("form")!);
  await waitFor(() => expect(api).toHaveBeenCalledWith("/api/inbox/rules", expect.anything()));
  const body = api.mock.calls.find(([url]) => url === "/api/inbox/rules")![1]?.body;
  expect(JSON.parse(String(body)).include_weight_effects).toBe(share || undefined);
});

it("displays signed drivers and allows linking completed variants", async () => {
  api.mockResolvedValueOnce({
    worker: false, counts: { active: 0, history: 1, attention: 0 }, rules: [], total: 1,
    items: [{
      id: "done", kind: "agent", state: "completed", updated: 1, symbol: "AAPL.US",
      event: { source: "local", topic: "portfolio_weight_pp", value: -1.2500015 },
      weight_effects: { price: 1.75, fx: 0, inventory: -1, denominator: -2 },
      result: { variants: [{ fast: 10, slow: 40, run_id: "variant" }] },
    }],
  });
  mount();
  expect(await screen.findByText("Weight drivers (percentage points)")).toBeVisible();
  expect(screen.getByText("+1.75")).toBeVisible();
  expect(screen.getByText("-1.25")).toBeVisible();
  expect(screen.getByText("-125.00015")).toBeVisible();
  expect(screen.getByText("-1.2500015")).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("The contributions do not add up");
  expect(screen.getByText("-2")).toBeVisible();
  expect(screen.getAllByRole("definition").map(row => row.textContent)).toEqual(["-2", "+1.75", "-1", "0"]);
  expect(screen.getByRole("button", { name: "Link to project" })).toBeVisible();
});

it.each(["agent", "research", "backtest"])("keeps paused %s weight reviews visible without approval or follow-up controls", async (kind) => {
  api.mockResolvedValue({
    worker: false, counts: { active: 0, history: 1, attention: 1 }, total: 2,
    rules: [{ id: "policy", kind, topic: "portfolio_weight_pp", source: "local", enabled: false,
      mode: "review", symbol: "AAPL.US", threshold: 1, cooldown: 60, days: 30, daily_limit: 2 }],
    items: ["review", "completed"].map(state => ({
      id: state, kind, state, updated: 1, tries: 0, symbol: "AAPL.US", rule: "policy",
    })),
  });
  mount();
  expect(await screen.findAllByText("Paused")).toHaveLength(3); // rule and both tasks
  expect(screen.getByRole("button", { name: "Event rules · 1 · Paused 1" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
  expect(screen.getByRole("button", { name: "Cancel" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /Event rules/ }));
  expect(screen.getByText(/Pausing cancels queued investigations/)).toBeVisible();
});

it("offers project filing for the completed investigation even without a backtest", async () => {
  api.mockResolvedValueOnce({
    worker: false, counts: { active: 0, history: 1, attention: 0 }, rules: [], total: 1,
    items: [{ id: "file", kind: "agent", state: "completed", updated: 1, symbol: "AAPL.US",
      receipt_sha256: "current", result: { summary: "Question answered", evidence: ["financial_rigor"] } }],
  });
  mount();
  fireEvent.click(await screen.findByText(/View findings/));
  expect(screen.getByRole("button", { name: "Link to project" })).toBeVisible();
});

it.each([
  ["model_truncated", /Increase the output limit/],
  ["tool_call_as_text", /chat template support tool calls/],
] as const)("explains how to recover from %s", async (reason, recovery) => {
  api.mockResolvedValue({
    worker: false,
    counts: { active: 0, attention: 1, history: 0 },
    total: 1,
    rules: [],
    items: [{ id: "short", state: "failed", kind: "agent", reason,
      symbol: "AAPL.US", updated: 1, tries: 1 }],
  });
  mount();
  expect(await screen.findByText(recovery)).toBeVisible();
  expect(screen.queryByText(new RegExp(reason))).toBeNull();
});

it.each(["portfolio_opposing", "portfolio_units"])(
  "subscribes to %s without treating the flag as a percentage",
  async (topic) => {
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /Event rules/ }));
    fireEvent.change(screen.getByPlaceholderText("AAPL"), { target: { value: "msft" } });
    for (const value of ["agent", "portfolio_weight_pp", topic]) {
      const option = document.querySelector(`option[value="${value}"]`)!;
      fireEvent.change(option.closest("select")!, { target: { value } });
      if (value === "portfolio_weight_pp")
        fireEvent.click(screen.getByRole("checkbox", { name: /Share price, FX/ }));
    }
    expect(document.querySelector('input[name="threshold"]')).toBeNull();
    const objective = screen.getByRole("textbox", { name: /objective|research|question/i });
    fireEvent.change(objective, { target: { value: "Study opposing changes" } });
    fireEvent.submit(objective.closest("form")!);
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/inbox/rules", expect.anything()));
    const body = JSON.parse(String(api.mock.calls.find(([url]) => url === "/api/inbox/rules")![1]?.body));
    expect(body).toMatchObject({ mode: "review", threshold: 1, operator: "abs_gte", topic });
    expect(body.include_weight_effects).toBeUndefined();
  },
);

it("keeps cancellation available for damaged inputs without offering approval or follow-up", async () => {
  api.mockResolvedValueOnce({
    worker: true, counts: { active: 0, attention: 1, history: 1 }, total: 2, rules: [],
    items: ["review", "completed"].map(state => ({
      id: state, state, kind: "agent", symbol: "0700.HK", updated: 1, tries: 1, evidence_unavailable: true,
    })),
  });
  mount();
  expect(await screen.findAllByText(/Task inputs could not be verified/)).toHaveLength(2);
  expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
  expect(screen.queryByText(/Follow up/i)).toBeNull();
  expect(screen.getByRole("button", { name: "Cancel" })).toBeVisible();
});

it("allows a damaged rule to be paused but never resumed", async () => {
  api.mockResolvedValue({
    worker: false, counts: { active: 0, attention: 0, history: 0 }, total: 0, items: [],
    rules: [
      { id: "damaged-active", enabled: true, evidence_unavailable: true },
      { id: "damaged-paused", enabled: false, evidence_unavailable: true },
    ],
  });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /Event rules · 2/ }));
  expect(screen.getAllByText(/cannot trigger research/)).toHaveLength(2);
  expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Pause" }));
  await waitFor(() => expect(api).toHaveBeenCalledWith("/api/inbox/items/damaged-active/pause", expect.anything()));
});

it("keeps the one-off study separate from the alert draft", async () => {
  mount();
  const rules = await screen.findByRole("button", {name:/Event rules/});
  const study = screen.getByRole("button", {name:/New task/});
  fireEvent.click(rules);
  fireEvent.change(screen.getByPlaceholderText("AAPL"), {target:{value:"MSFT"}});
  fireEvent.click(study);
  expect(screen.getByPlaceholderText("AAPL")).toHaveValue("");
  fireEvent.change(screen.getByPlaceholderText("AAPL"), {target:{value:"TSLA"}});
  fireEvent.change(document.querySelector('option[value="backtest"]')!.closest("select")!, {target:{value:"backtest"}});
  fireEvent.click(rules);
  expect(screen.getByPlaceholderText("AAPL")).toHaveValue("MSFT");
  expect(document.querySelector('option[value="research"]')!.closest("select")).toHaveValue("research");
  fireEvent.click(study);
  expect(screen.getByPlaceholderText("AAPL")).toHaveValue("TSLA");
});

it("shows the saved close check, keeps a fall negative and resets automatic execution", async () => {
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /Event rules/ }));
  expect(screen.getByLabelText("Event")).toHaveValue("close_return_pct");
  fireEvent.change(screen.getByPlaceholderText("AAPL"), { target: { value: "msft" } });
  fireEvent.change(screen.getByLabelText("Rule"), { target: { value: "lte" } });
  fireEvent.change(screen.getByLabelText(/Price change/), { target: { value: "1.5" } });
  fireEvent.change(screen.getByLabelText("When triggered"), { target: { value: "auto" } });
  expect(screen.getByText(/Falls by at least 1.5%/)).toBeVisible();
  api.mockResolvedValueOnce({ id: "daily" }).mockResolvedValue({
    worker: true, counts: {}, total: 0, items: [],
    rules: [{ id: "daily", source: "local", topic: "close_return_pct", operator: "lte", threshold: -1.5,
      mode: "auto", kind: "research", symbol: "MSFT.US", days: 365, enabled: true, cooldown: 3600, daily_limit: 2,
      check: { day: "2026-12-24", next_check: 1998493400, change_pct: 1.395, status: "threshold", ticket: null } }],
  });
  fireEvent.click(screen.getByRole("button", { name: /Save/ }));
  expect(await screen.findByText("Below threshold")).toBeVisible();
  expect(screen.getByText("+1.4%")).toBeVisible();
  expect(screen.queryByText("View this task")).toBeNull();
  expect(screen.queryByPlaceholderText("AAPL")).toBeNull();
  const body = api.mock.calls.find(([url]) => url === "/api/inbox/rules")![1]?.body;
  expect(JSON.parse(String(body))).toMatchObject({ topic: "close_return_pct", operator: "lte", threshold: -1.5, mode: "auto" });
  fireEvent.click(screen.getByRole("button", { name: /Event rules/ }));
  expect(screen.getByLabelText("When triggered")).toHaveValue("review");
  expect(screen.getByPlaceholderText("AAPL")).toHaveValue("");
});
