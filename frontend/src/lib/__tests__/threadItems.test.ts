import { buildTranscript, historyReply, type ThreadView } from "@/lib/threadItems";
import type { ThreadDisplayItem } from "@/lib/api";

function item(partial: Partial<ThreadDisplayItem>): ThreadDisplayItem {
  return {
    seq: 1,
    ts: 100,
    turn_id: "turn-1",
    type: "turn_start",
    ...partial,
  };
}

function interruptedView(): ThreadView {
  const view = emptyThreadView();
  return {
    ...view,
    loaded: true,
    entries: [
      { key: "start", seq: 1, turnId: "turn-1", type: "turn_start", state: "recorded", item: item({ seq: 1 }), receivedAt: 100_000 },
      { key: "end", seq: 2, turnId: "turn-1", type: "turn_end", state: "recorded", item: item({ seq: 2, ts: 101, type: "turn_end", status: "interrupted" }), receivedAt: 101_000 },
    ],
  };
}

describe("buildTranscript", () => {
  it("only plots the server projection of a successful lookup", () => {
    const prices = [{ symbol: "ABC", source: "local", currency: "USD", start: "2026-01-06", end: "2026-01-07", closes: [6, 7] }];
    function replay(status: string, observed_prices?: typeof prices) {
      const view = interruptedView();
      view.entries[1] = {
        key: "result", seq: 2, turnId: "turn-1", type: "tool_result", state: "recorded",
        item: item({ seq: 2, type: "tool_result", name: "get_market_data", status, observed_prices, content: JSON.stringify(prices) }),
        receivedAt: 100_500,
      };
      return buildTranscript(view, {}, {
        displayUser: content => ({ content }), interruptedLabel: "Interrupted", failedLabel: "Failed",
      }).find(row => row.type === "thinking")?.meta?.activity?.steps[0].prices;
    }
    expect(replay("ok", prices)).toEqual(prices);
    expect(replay("error", prices)).toBeUndefined();
    expect(replay("ok")).toBeUndefined();
  });

  it("shows the recovered reply text for an interrupted turn", () => {
    const rows = buildTranscript(interruptedView(), {
      "turn-1": { content: "Recovered partial response" },
    }, {
      displayUser: (content) => ({ content }),
      interruptedLabel: "Interrupted",
      failedLabel: "Failed",
    });

    expect(rows.map((row) => row.type)).toEqual(["turn_status", "commentary"]);
    expect(rows[1]).toMatchObject({
      content: "Recovered partial response",
      meta: { turnId: "turn-1", partial: true },
    });
  });

  it("shows a failed turn's retained answer once and its reason in the error row after a reload", () => {
    const end = item({
      seq: 3, ts: 102, type: "turn_end", status: "failed",
      summary: "Observed findings\n\nExecution failed: provider output truncated",
      error: "provider output truncated",
    });
    const view: ThreadView = {
      ...emptyThreadView(),
      loaded: true,
      entries: [
        { key: "start", seq: 1, turnId: "turn-1", type: "turn_start", state: "recorded", item: item({ seq: 1 }), receivedAt: 100_000 },
        { key: "final", seq: 2, turnId: "turn-1", type: "assistant", state: "recorded",
          item: item({ seq: 2, ts: 101, type: "assistant", content: "Observed findings", phase: "final" }), receivedAt: 101_000 },
        { key: "end", seq: 3, turnId: "turn-1", type: "turn_end", state: "recorded", item: end, receivedAt: 102_000 },
      ],
    };
    const rows = buildTranscript(view, { "turn-1": historyReply(end) }, {
      displayUser: (content) => ({ content }),
      interruptedLabel: "Interrupted",
      failedLabel: "Failed",
    });

    const shown = rows.map((row) => row.content).join("\n");
    expect(shown.split("Observed findings").length - 1).toBe(1);
    expect(rows.some((row) => row.content === "provider output truncated")).toBe(true);
  });
});

describe("saved paper receipts", () => {
  const id = "a".repeat(32);
  it.each([
    ["paper_trade", { account_id: id }, id],
    ["paper_account", { id, base_currency: "USD" }, id],
    ["paper_trade", { error: "invalid", account_id: id }, undefined],
    ["paper_trade", { status: "rejected", account_id: id }, undefined],
    ["paper_trade", { status: "settled", account_id: id }, id],
    ["paper_trade", { account_id: "../outside" }, undefined],
    ["another_tool", { account_id: id }, undefined],
  ] as const)("resolves the account on replay for %s", (name, receipt, expected) => {
    const view = interruptedView();
    view.entries.splice(1, 0, {
      key: "result", seq: 2, turnId: "turn-1", type: "tool_result", state: "recorded",
      item: item({ seq: 2, type: "tool_result", name, status: "ok", content: JSON.stringify(receipt) }),
      receivedAt: 100_500,
    });
    const rows = buildTranscript(view, {}, {
      displayUser: (content) => ({ content }), interruptedLabel: "Interrupted", failedLabel: "Failed",
    });
    expect(rows.find((row) => row.type === "run_complete")?.paperAccountId).toBe(expected);
    const failed = "error" in receipt || ("status" in receipt && receipt.status === "rejected");
    expect(rows.find(row => row.type === "thinking")?.meta?.activity?.steps[0].status).toBe(failed ? "error" : "ok");
  });
});

function emptyThreadView(): ThreadView {
  return { loaded: false, cursor: 0, entries: [], liveAssistant: null, queued: [] };
}

it.each(["completed", "failed", "interrupted"] as const)("keeps only verified writes in a %s turn", (endStatus) => {
  const view = interruptedView();
  const name = endStatus === "failed" ? "write_file" : "edit_file";
  view.entries[1].item.status = endStatus;
  for (const [i, status] of ["ok", "error"].entries()) {
    const seq = i + 2;
    view.entries.splice(1, 0, {
      key: String(seq), seq, turnId: "turn-1", type: "tool_result", state: "recorded",
      item: item({ seq, type: "tool_result", name, status,
        written_output: { session_id: "demo", seq, filename: status + ".md", sha256: "a".repeat(64) } }),
      receivedAt: 100_500,
    });
  }
  const rows = buildTranscript(view, {}, {
    displayUser: content => ({ content }), interruptedLabel: "Interrupted", failedLabel: "Failed",
  });
  const answer = rows.find(row => row.type === "answer");
  expect(answer?.meta?.outputs?.map(f => f.filename)).toEqual(["ok.md"]);
  expect(!!answer?.meta?.partial).toBe(endStatus !== "completed");
  expect(rows.some(row => row.type === "error")).toBe(endStatus === "failed");
});
