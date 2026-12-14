// @vitest-environment node

import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import i18n from "../../../i18n";
import { SwarmStatusCard } from "../SwarmStatusCard";
import {
  applySwarmEvent,
  buildSwarmStatusFromStarted,
  buildSwarmStatusFromToolResultPreview,
} from "@/lib/swarmStatus";
import type { SwarmRunStatus } from "@/types/agent";

function makeStatus(overrides: Partial<SwarmRunStatus> = {}): SwarmRunStatus {
  return {
    runId: "r1",
    preset: "demo_team",
    status: "running",
    currentLayer: 0,
    totalLayers: 2,
    startedAt: Date.now(),
    agents: [
      { agentId: "macro", status: "waiting", iterations: 0 },
      { agentId: "risk", status: "running", tool: "read_file", elapsed_s: 12, iterations: 2, lastText: "checking exposure" },
      { agentId: "pm", status: "done", tool: "write_file ok", elapsed_s: 30, iterations: 4, lastText: "report complete" },
      { agentId: "qa", status: "failed", error: "missing data" },
      { agentId: "ops", status: "blocked", error: "Blocked by qa" },
      { agentId: "retry_agent", status: "retry", tool: "retry 2" },
    ],
    ...overrides,
  };
}

describe("SwarmStatusCard", () => {
  beforeAll(async () => {
    await i18n.changeLanguage("en");
  });

  it("renders agent status rows", () => {
    const html = renderToStaticMarkup(<SwarmStatusCard status={makeStatus()} />);

    expect(html).toContain("Demo team");
    expect(html).toContain("Running");
    expect(html).toContain("Waiting");
    expect(html).toContain("Done");
    expect(html).toContain("Failed");
    expect(html).toContain("Blocked");
    expect(html).toContain("Retrying");
    expect(html).toContain("checking exposure");
    expect(html).toContain("missing data");
  });

  it("shows Desk preview metadata and a link to the Desk run", () => {
    const html = renderToStaticMarkup(<MemoryRouter>
      <SwarmStatusCard status={makeStatus({ runId: "r 1", preset: "etf_allocation_desk", kind: "desk", preview: true, status: "failed" })} />
    </MemoryRouter>);
    expect(html).toContain("Desk · Preview");
    expect(html).toContain("ETF Allocation Desk");
    expect(html).toContain("View in Desk");
    expect(html).toContain('href="/desk/runs/r%201"');
    expect(html).toContain("Resume unfinished work");
    expect(html).toContain("Run again from scratch");
  });

  it("shows the Desk link without a preview label on ordinary Desk runs", () => {
    const html = renderToStaticMarkup(<MemoryRouter>
      <SwarmStatusCard status={makeStatus({ kind: "desk", preview: false })} />
    </MemoryRouter>);
    expect(html).toContain('href="/desk/runs/r1"');
    expect(html).not.toContain("Preview");
  });

  it("shows empty state while waiting for events", () => {
    const html = renderToStaticMarkup(<SwarmStatusCard status={makeStatus({ agents: [] })} />);

    expect(html).toContain(
      "Desk is starting. The first updates will appear in a few seconds…",
    );
  });

  it.each([
    ["ar", "مكتب الأبحاث", "جارٍ تشغيل مكتب الأبحاث"],
    ["fa", "میز پژوهش", "میز پژوهش در حال راه‌اندازی است"],
  ])("uses the localized Desk name for an unnamed run in %s", async (language, title, startup) => {
    await i18n.changeLanguage(language);
    try {
      await vi.waitFor(() => expect(i18n.resolvedLanguage).toBe(language));
      const html = renderToStaticMarkup(
        <SwarmStatusCard status={makeStatus({ preset: "swarm", agents: [] })} />,
      );
      expect(html).toContain(`>${title}</span>`);
      expect(html).toContain(startup);
      expect(html).not.toContain(">Swarm</span>");
    } finally {
      await i18n.changeLanguage("en");
    }
  });

  it("renders honest indeterminate progress while totals are unknown", () => {
    const html = renderToStaticMarkup(
      <SwarmStatusCard
        status={makeStatus({ agents: [], currentLayer: 0, totalLayers: 0 })}
      />,
    );

    expect(html).not.toContain("0/1");
    expect(html).not.toContain("Round 1 of 1");
    expect(html).not.toContain('value="0" max="1"');
    expect(html).toContain('data-layer-state="indeterminate"');
    expect(html).toContain(
      "animate-[pulse-slide_2s_ease-in-out_infinite]",
    );
    expect(html.match(/animate-pulse/g)).toHaveLength(2);
    expect(html).toMatch(
      /<progress class="sr-only" aria-label="[^"]+"><\/progress>/,
    );
  });

  it("keeps determinate counts when real totals are available", () => {
    const html = renderToStaticMarkup(<SwarmStatusCard status={makeStatus()} />);

    expect(html).toContain("3/6 agents");
    expect(html).toContain("Round 1 of 2");
    expect(html).toContain('data-layer-state="determinate"');
    expect(html).toContain('role="progressbar"');
    expect(html).toContain('aria-valuemin="0"');
    expect(html).toContain('aria-valuetext="Round 1 of 2"');
    expect(html).toContain("grid h-1.5 min-w-0 gap-1");
    expect(html).not.toContain("grid h-2 min-w-0 gap-1");
    expect(html).not.toContain(
      "animate-[pulse-slide_2s_ease-in-out_infinite]",
    );
  });

  it("renders a static terminal empty state without active-run copy", () => {
    const html = renderToStaticMarkup(
      <SwarmStatusCard
        status={makeStatus({
          agents: [],
          status: "completed",
          currentLayer: 0,
          totalLayers: 0,
        })}
      />,
    );

    expect(html).toContain("Completed — details unavailable");
    expect(html).not.toContain("Assembling team");
    expect(html).not.toContain("Preparing layers");
    expect(html).not.toContain("The team is spinning up");
    expect(html).not.toContain("animate-pulse");
    expect(html).not.toContain("pulse-slide");
    expect(html).not.toContain("<progress");
  });

  it("uses translated preset names and humanizes custom preset ids", () => {
    const translated = renderToStaticMarkup(
      <SwarmStatusCard
        status={makeStatus({ preset: "value_investing_committee" })}
      />,
    );
    const custom = renderToStaticMarkup(
      <SwarmStatusCard status={makeStatus({ preset: "custom_alpha_team" })} />,
    );

    expect(translated).toContain("Value Investing Committee");
    expect(translated).not.toContain("value_investing_committee");
    expect(custom).toContain("Custom alpha team");
  });

  it("builds a card model from swarm.started payload", () => {
    const status = buildSwarmStatusFromStarted({
      run_id: "r-start",
      preset: "research_team",
      status: "running",
      agents: [{ id: "analyst", role: "Analyst" }],
      tasks: [{ id: "t1", agent_id: "analyst", status: "pending" }],
    });

    expect(status?.runId).toBe("r-start");
    expect(status?.agents[0]).toMatchObject({
      agentId: "analyst",
      taskId: "t1",
      role: "Analyst",
      status: "waiting",
    });
  });

  it("updates tool and completion state from swarm events", () => {
    const initial = buildSwarmStatusFromStarted({
      run_id: "r-events",
      preset: "research_team",
      status: "running",
      agents: [{ id: "analyst", role: "Analyst" }],
      tasks: [{ id: "t1", agent_id: "analyst", status: "pending" }],
    })!;

    const started = applySwarmEvent(initial, {
      type: "task_started",
      agent_id: "analyst",
      task_id: "t1",
      data: {},
      timestamp: "2026-06-07T12:00:00Z",
    });
    const called = applySwarmEvent(started, {
      type: "item.started",
      agent_id: "analyst",
      task_id: "t1",
      data: { kind: "tool.started", item: { type: "tool_result", name: "read_file" }, iteration: 0 },
      timestamp: "2026-06-07T12:00:01Z",
    });
    const done = applySwarmEvent(called, {
      type: "task_completed",
      task_id: "t1",
      data: { iterations: 3, summary: "analysis complete" },
      timestamp: "2026-06-07T12:00:05Z",
    });

    expect(done.agents[0]).toMatchObject({
      status: "done",
      tool: "read_file",
      iterations: 3,
      lastText: "analysis complete",
    });
  });

  it("builds fallback status from run_swarm tool result preview", () => {
    const status = buildSwarmStatusFromToolResultPreview('{"status":"completed","run_id":"r-final","preset":"demo"}');

    expect(status).toMatchObject({
      runId: "r-final",
      preset: "demo",
      status: "completed",
    });
  });
});

it("shows the available report and an explicit continuation entry on failure", () => {
  const html = renderToStaticMarkup(<SwarmStatusCard status={makeStatus({ status: "failed", finalReport: "Revenue $26B; VaR unavailable.", reportIsPartial: true })} />);
  expect(html).toContain("Revenue $26B; VaR unavailable.");
  expect(html).toContain("Partial results");
  expect(html).toContain("Continue unfinished work");
});

it("renders a Desk preview without loading report images or exposing raw HTML", () => {
  const html = renderToStaticMarkup(<MemoryRouter><SwarmStatusCard status={makeStatus({
    kind: "desk", status: "completed",
    finalReport: '<div id="report-html">HTML marker</div>\n\n![Report image](/report-image.svg)',
  })} /></MemoryRouter>);
  expect(html).not.toContain("<img");
  expect(html).not.toContain("HTML marker");
  expect(html).toContain("Report image");
});

it("offers only the allowed restart on a partial archived report without checkpoints", () => {
  const html = renderToStaticMarkup(<SwarmStatusCard status={makeStatus({
    status: "completed", reportIsPartial: true, can_resume: false, can_retry: true,
  })} />);
  expect(html).not.toContain("Continue unfinished work");
  expect(html).toContain("Run again from scratch");
});
