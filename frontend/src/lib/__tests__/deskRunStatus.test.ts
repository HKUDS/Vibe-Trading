import {
  applyDeskEvent,
  buildDeskStatusFromRunDetail,
  buildDeskStatusFromStarted,
  buildDeskStatusFromToolResultPreview,
  mergeDeskRunUsage,
  stopDeskRun,
} from "../deskRunStatus";

it("projects Desk metadata from live, replay and tool-result records", () => {
  const live = buildDeskStatusFromStarted({ run_id: "r1", kind: "desk", preview: true })!;
  expect(live).toMatchObject({ kind: "desk", preview: true });
  expect(mergeDeskRunUsage(live, { tasks: [] })).toMatchObject({ kind: "desk", preview: true });
  expect(mergeDeskRunUsage(live, { preview: false }).preview).toBe(false);
  expect(buildDeskStatusFromRunDetail({ id: "r1", kind: "desk", preview: false }, ""))
    .toMatchObject({ kind: "desk", preview: false });
  expect(buildDeskStatusFromToolResultPreview('{"run_id":"r1","kind":"desk","preview":true}'))
    .toMatchObject({ kind: "desk", preview: true });
  expect(buildDeskStatusFromStarted({ run_id: "classic", preview: "true" })).not.toHaveProperty("preview");
});

it("hydrates and retains the frozen definition metadata without changing a classic card", () => {
  const snapshot = { definition_id: "user/local", revision: 2, display_name: "Launch name" };
  const live = buildDeskStatusFromStarted({ run_id: "r1", kind: "desk", preset: "old_alias" })!;
  const detail = { id: "r1", kind: "desk", ...snapshot };
  const hydrated = mergeDeskRunUsage(live, detail);
  expect(hydrated).toMatchObject({ ...snapshot, preset: "old_alias" });
  expect(mergeDeskRunUsage(hydrated, { kind: "desk" })).toMatchObject(snapshot);
  expect(buildDeskStatusFromRunDetail(detail, "")).toMatchObject(snapshot);
  expect(buildDeskStatusFromRunDetail({ ...detail, kind: "classic" }, "")).not.toHaveProperty("definition_id");
});

describe("deskStatus server timestamps", () => {
  it("leaves the run start unset until a server timestamp arrives", () => {
    const nowSpy = vi.spyOn(Date, "now").mockImplementation(() => {
      throw new Error("client clock must not seed swarm status");
    });

    const initial = buildDeskStatusFromStarted({
      run_id: "run-1",
      status: "pending",
      tasks: [],
    })!;
    expect(initial.startedAt).toBe(0);

    const started = applyDeskEvent(initial, {
      type: "run_started",
      timestamp: "2026-07-29T12:00:00Z",
    });
    expect(started.startedAt).toBe(Date.parse("2026-07-29T12:00:00Z"));
    expect(nowSpy).not.toHaveBeenCalled();
  });

  it("derives agent elapsed time only from paired server event timestamps", () => {
    const initial = buildDeskStatusFromStarted({
      run_id: "run-2",
      status: "running",
      agents: [{ id: "analyst" }],
      tasks: [{ id: "task-1", agent_id: "analyst", status: "pending" }],
    })!;
    const started = applyDeskEvent(initial, {
      type: "task_started",
      agent_id: "analyst",
      task_id: "task-1",
      timestamp: "2026-07-29T12:00:00Z",
    });
    const completed = applyDeskEvent(started, {
      type: "task_completed",
      agent_id: "analyst",
      task_id: "task-1",
      timestamp: "2026-07-29T12:00:05Z",
    });
    const missingCompletionTimestamp = applyDeskEvent(started, {
      type: "task_completed",
      agent_id: "analyst",
      task_id: "task-1",
    });

    expect(completed.agents[0].elapsed_s).toBe(5);
    expect(missingCompletionTimestamp.agents[0].elapsed_s).toBeUndefined();
  });

  it("seeds parsed and truncated previews only from serialized server times", () => {
    const parsed = buildDeskStatusFromToolResultPreview(JSON.stringify({
      run_id: "run-3",
      preset: "demo",
      status: "completed",
      tasks: [{
        started_at: "2026-07-29T12:00:01Z",
        completed_at: "2026-07-29T12:00:08Z",
      }],
    }))!;
    const truncated = buildDeskStatusFromToolResultPreview(
      '{"run_id":"run-4","preset":"demo","status":"completed","started_at":"2026-07-29T12:00:02Z","completed_at":"2026-07-29T12:00:09Z"',
    )!;

    expect(parsed.startedAt).toBe(Date.parse("2026-07-29T12:00:01Z"));
    expect(parsed.completedAt).toBe(Date.parse("2026-07-29T12:00:08Z"));
    expect(truncated.startedAt).toBe(Date.parse("2026-07-29T12:00:02Z"));
    expect(truncated.completedAt).toBe(Date.parse("2026-07-29T12:00:09Z"));
  });
});

describe("deskStatus cancellation events", () => {
  it("marks a mid-flight worker cancelled, not failed, on task_cancelled", () => {
    const initial = buildDeskStatusFromStarted({
      run_id: "run-cancel",
      status: "running",
      agents: [{ id: "analyst" }],
      tasks: [{ id: "task-1", agent_id: "analyst", status: "pending" }],
    })!;
    const started = applyDeskEvent(initial, {
      type: "task_started",
      agent_id: "analyst",
      task_id: "task-1",
      timestamp: "2026-08-22T09:00:00Z",
    });
    const cancelled = applyDeskEvent(started, {
      type: "task_cancelled",
      task_id: "task-1",
      timestamp: "2026-08-22T09:00:07Z",
      data: { iterations: 2 },
    });

    expect(cancelled.agents[0].status).toBe("cancelled");
    expect(cancelled.agents[0].iterations).toBe(2);
    expect(cancelled.agents[0].elapsed_s).toBe(7);
    expect(cancelled.agents[0].error).toBeUndefined();
  });

  it("maps the worker-side worker_cancelled event the same way", () => {
    const initial = buildDeskStatusFromStarted({
      run_id: "run-cancel-2",
      status: "running",
      agents: [{ id: "analyst" }],
      tasks: [{ id: "task-1", agent_id: "analyst", status: "in_progress" }],
    })!;
    const cancelled = applyDeskEvent(initial, {
      type: "worker_cancelled",
      agent_id: "analyst",
      task_id: "task-1",
      data: { iterations: 1 },
    });
    expect(cancelled.agents[0].status).toBe("cancelled");
  });
});

describe("deskStatus user stop", () => {
  const runningRun = () => {
    const initial = buildDeskStatusFromStarted({
      run_id: "run-stop",
      status: "running",
      agents: [{ id: "analyst" }, { id: "trader" }],
      tasks: [
        { id: "task-1", agent_id: "analyst", status: "in_progress" },
        { id: "task-2", agent_id: "trader", status: "completed" },
      ],
    })!;
    return initial;
  };

  it("settles the run and its in-flight workers as cancelled", () => {
    const stopped = stopDeskRun(runningRun(), 1_700_000_005_000);

    expect(stopped.status).toBe("cancelled");
    expect(stopped.completedAt).toBe(1_700_000_005_000);
    expect(stopped.agents.map((agent) => agent.status)).toEqual([
      "cancelled",
      "done",
    ]);
  });

  it("ignores events that were already in flight when the user pressed stop", () => {
    const stopped = stopDeskRun(runningRun(), 1_700_000_005_000);
    const late = applyDeskEvent(stopped, {
      type: "run_completed",
      timestamp: "2026-08-22T09:00:09Z",
      data: { status: "completed" },
    });

    // A late completion must not repaint a stopped card as a finished run.
    expect(late.status).toBe("cancelled");
    expect(late.completedAt).toBe(1_700_000_005_000);
  });

  it("still lets a cancelled run report its own cancellation event", () => {
    const stopped = stopDeskRun(runningRun(), 1_700_000_005_000);
    const echoed = applyDeskEvent(stopped, {
      type: "run_completed",
      data: { status: "cancelled" },
    });
    expect(echoed.status).toBe("cancelled");
  });
});
