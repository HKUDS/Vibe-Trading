import { ApiError } from "@/lib/api";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import i18n from "@/i18n";
import { Projects } from "../Projects";

const apiMock = vi.hoisted(() => ({
  listProjects: vi.fn(),
  createProject: vi.fn(),
  updateProject: vi.fn(),
  getProject: vi.fn(),
  createProjectIdea: vi.fn(),
  getProjectIdea: vi.fn(),
  setIdeaLifecycle: vi.fn(),
  getProjectNote: vi.fn(),
  createProjectNote: vi.fn(),
  reviseProjectNote: vi.fn(),
  compareProjectNote: vi.fn(),
  exportProjectNoteComparison: vi.fn(),
  exportProjectNote: vi.fn(),
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});

const summary = {
  project_id: "prj_1", name: "Momentum study", question: "Does 12-1 momentum survive costs?", status: "active",
  source: "user", session_id: null, turn_id: null, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-02T00:00:00Z",
  idea_count: 2, note_count: 1, run_count: 3,
};

const detail = {
  project: summary,
  ideas: [
    { idea_id: "idea_1", kind: "strategy", title: "12-1 momentum", stage: "testing", lifecycle: "active", universe: "SPX" },
    { idea_id: "idea_2", kind: "hypothesis", title: "Costs kill it", stage: "exploring", lifecycle: null, universe: "" },
  ],
  notes: [{ note_id: "note_1", subject: "Cost review", revision: 2, data_as_of: "2026-12-02", idea_id: "idea_1" }],
  links: [{ edge_id: "e1", kind: "thesis", src: "prj_1", dst: "memory:thesis/NVDA", attrs: {}, source: "agent", session_id: null, turn_id: null, created_at: "", stale: false }],
};

const ideaDetail = {
  idea: {
    idea_id: "idea_1", project_id: "prj_1", kind: "strategy", title: "12-1 momentum", universe: "SPX", stage: "testing",
    lifecycle: "active", thesis: "Winners keep winning.", signal_definition: "12-1 month return", validation_status: "unvalidated",
    disabled_reason: null,
  },
  runs: [{ run: { root: "runs", path: "20261201_mom" }, metrics: { sharpe: 1.25, total_return: 0.18, label: "x" } }],
  links: [],
  governance: { registered: false, four_eyes_violation: false, note: "no owner recorded" },
  bench_history: [{ bench_type: "initial", category: "alive", sharpe: 1.1, annual_return: 0.12, max_drawdown: -0.2, ic_mean: null, ir: null, test_start: null, test_end: null, created_at: "2026-12-01" }],
  decay_history: [{ definition_matches: false, decay_signal: "warning", ic_ratio: 0.55, rolling_ir: 0.4, consecutive_warnings: 1, detail: "sharpe fell", created_at: "2026-12-02" }],
  evidence: { found: true, rows: [{ definition_matches: false, regime: "bear_market", trades_in_regime: 14, return_in_regime: -0.05, excess_in_regime: 0.02, sharpe_in_regime: 0.3, max_drawdown_in_regime: -0.12, evidence_quality: "adequate", decay_status: "fresh", warnings: ["thin sample"], last_verified: "2026-12-01" }] },
};

const noteRevision = {
  revision_id: "note_1_r2", note_id: "note_1", project_id: "prj_1", revision_number: 2, previous_revision_id: "note_1_r1",
  subject: "Cost review", universe: "SPX", content: "Costs halve the Sharpe.", content_hash: "h2", provenance_hash: "p2",
  data_as_of: "2026-12-02", created_at: "2026-12-02T10:00:00Z", evidence: [{ source_uri: "https://example.test/a" }],
  evidence_missing: false, verification_status: "unverified", completeness: "complete", idea_id: "idea_1",
  goal_id: null, session_id: null, run_id: null, source: "user",
};
const noteDetail = {
  note: noteRevision,
  revisions: [
    { revision_id: "note_1_r1", revision_number: 1, identity_hash: "a".repeat(64), data_as_of: "2026-12-01", verification_status: "verified", created_at: "2026-12-01T10:00:00Z" },
    { revision_id: "note_1_r2", revision_number: 2, identity_hash: "b".repeat(64), data_as_of: "2026-12-02", verification_status: "unverified", created_at: "2026-12-02T10:00:00Z" },
  ],
};

function renderAt(path: string) {
  const router = createMemoryRouter(
    [{ path: "/projects", element: <Projects /> }, { path: "/projects/:projectId", element: <Projects /> }],
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

describe("Projects page", () => {
  beforeAll(async () => { await i18n.changeLanguage("en"); });
  beforeEach(() => {
    Object.values(apiMock).forEach((mock) => mock.mockReset());
    apiMock.listProjects.mockResolvedValue({ projects: [summary] });
    apiMock.getProject.mockResolvedValue(detail);
    apiMock.getProjectIdea.mockResolvedValue(ideaDetail);
    apiMock.getProjectNote.mockResolvedValue(noteDetail);
  });

  it("shows reported project metrics including zero without inventing missing figures", async () => {
    apiMock.listProjects.mockResolvedValue({ projects: [{ ...summary,
      latest_run: { run_id: "run-12", codes: ["SPY"], total_return: 0, max_drawdown: -0.12 } }] });
    renderAt("/projects");
    expect(await screen.findByText("run-12")).toBeVisible();
    expect(screen.getByText("0.00%")).toBeVisible();
    expect(screen.getByText("-12.00%")).toBeVisible();
    expect(screen.queryByText("Sharpe Ratio")).toBeNull();
  });

  it("lists projects with their counts, filters by status, creates and archives", async () => {
    apiMock.createProject.mockResolvedValue({ project: summary, created: true });
    apiMock.updateProject.mockResolvedValue({ project: { ...summary, status: "archived" } });
    renderAt("/projects");

    const link = await screen.findByRole("link", { name: "Momentum study" });
    expect(link).toHaveAttribute("href", "/projects/prj_1");
    expect(apiMock.listProjects).toHaveBeenCalledWith("active");
    const row = link.closest("li")!;
    expect(within(row).getByText("Ideas").nextSibling).toHaveTextContent("2");
    expect(within(row).getByText("Notes").nextSibling).toHaveTextContent("1");
    expect(within(row).getByText("Runs").nextSibling).toHaveTextContent("3");

    fireEvent.click(screen.getByRole("button", { name: "Archived" }));
    await waitFor(() => expect(apiMock.listProjects).toHaveBeenLastCalledWith("archived"));
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(apiMock.listProjects).toHaveBeenLastCalledWith("all"));

    fireEvent.click(screen.getByRole("button", { name: "New project" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: " Value tilt " } });
    fireEvent.change(screen.getByLabelText("Research question (optional)"), { target: { value: "Is value back?" } });
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));
    await waitFor(() => expect(apiMock.createProject).toHaveBeenCalledWith({ name: "Value tilt", question: "Is value back?" }));

    fireEvent.click(await screen.findByRole("button", { name: "Archive Momentum study" }));
    await waitFor(() => expect(apiMock.updateProject).toHaveBeenCalledWith("prj_1", { status: "archived" }));
  });

  it("edits the project and shows an idea's runs, governance, bench, decay and regime evidence", async () => {
    apiMock.updateProject.mockResolvedValue({ project: summary });
    apiMock.setIdeaLifecycle.mockResolvedValue({ idea: { ...ideaDetail.idea, lifecycle: "disabled" } });
    renderAt("/projects/prj_1");

    expect(await screen.findByRole("heading", { name: "Momentum study" })).toBeInTheDocument();
    expect(screen.getByText("Does 12-1 momentum survive costs?")).toBeInTheDocument();
    expect(screen.getByText("NVDA")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Research question"), { target: { value: "After costs?" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(apiMock.updateProject).toHaveBeenCalledWith("prj_1", { name: "Momentum study", question: "After costs?" }));

    fireEvent.click(await screen.findByRole("button", { name: /12-1 momentum/ }));
    const panel = await screen.findByRole("region", { name: "12-1 momentum" });
    expect(apiMock.getProjectIdea).toHaveBeenCalledWith("idea_1");
    expect(await within(panel).findByRole("link", { name: "20261201_mom" })).toHaveAttribute("href", "/runs/20261201_mom");
    expect(within(panel).getByText("+1.25")).toBeInTheDocument();
    expect(within(panel).getByText(/Unregistered model/)).toBeInTheDocument();
    expect(within(panel).getByText("alive")).toBeInTheDocument();
    expect(within(panel).getAllByText("Earlier definition · excluded")).toHaveLength(2);
    expect(within(panel).getByText("sharpe fell")).toBeInTheDocument();
    expect(within(panel).getByText("bear_market")).toBeInTheDocument();
    expect(within(panel).getByText("thin sample")).toBeInTheDocument();
    expect(within(panel).getByText("Changes the research lifecycle only. Nothing is traded.")).toBeInTheDocument();

    fireEvent.change(within(panel).getByLabelText("Reason"), { target: { value: "decayed in 2026" } });
    apiMock.getProjectIdea.mockResolvedValue({ ...ideaDetail, idea: { ...ideaDetail.idea, lifecycle: "disabled", disabled_reason: "decayed in 2026" } });
    fireEvent.click(within(panel).getByRole("button", { name: "Disable" }));
    await waitFor(() => expect(apiMock.setIdeaLifecycle).toHaveBeenCalledWith("idea_1", "disable", "decayed in 2026"));
    expect(await within(panel).findByText("Lifecycle set to Disabled.")).toBeInTheDocument();
    expect(within(panel).getByText("Disabled: decayed in 2026")).toBeInTheDocument();
  });

  it("adds an idea and a note to the project", async () => {
    apiMock.createProjectIdea.mockResolvedValue({ idea: { idea_id: "idea_3" }, created: true });
    apiMock.createProjectNote.mockResolvedValue({ revision: { ...noteRevision, note_id: "note_9" }, created: true });
    renderAt("/projects/prj_1");
    await screen.findByRole("heading", { name: "Momentum study" });

    fireEvent.click(screen.getByRole("button", { name: "Add idea" }));
    fireEvent.change(screen.getByLabelText("Kind"), { target: { value: "factor" } });
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Short-term reversal" } });
    fireEvent.submit(screen.getByLabelText("Title").closest("form")!);
    await waitFor(() => expect(apiMock.createProjectIdea).toHaveBeenCalledWith("prj_1", { kind: "factor", title: "Short-term reversal", stage: "exploring" }));

    fireEvent.click(screen.getByRole("button", { name: "Add note" }));
    fireEvent.change(screen.getByLabelText("Research subject"), { target: { value: "Turnover" } });
    fireEvent.change(screen.getByLabelText("Data as of"), { target: { value: "2026-12-05" } });
    fireEvent.change(screen.getByLabelText("About idea (optional)"), { target: { value: "idea_1" } });
    fireEvent.change(screen.getByLabelText("Content (Markdown)"), { target: { value: "Turnover is 40%/month." } });
    fireEvent.change(screen.getByLabelText("Additional evidence URIs (one per line)"), { target: { value: "https://example.test/t\n" } });
    fireEvent.click(screen.getByRole("button", { name: "Save note" }));
    await waitFor(() => expect(apiMock.createProjectNote).toHaveBeenCalledWith("prj_1", {
      subject: "Turnover", body: "Turnover is 40%/month.", data_as_of: "2026-12-05", idea_id: "idea_1",
      evidence: [{ source_uri: "https://example.test/t" }],
    }));
  });

  it("opens a specific investigation revision from the note history", async () => {
    const ref = "note_1_r1@" + "e".repeat(64);
    apiMock.getProjectNote.mockResolvedValueOnce({ ...noteDetail, revisions: [
      { ...noteDetail.revisions[0], project_revision: ref, filing_kind: "investigation" }, noteDetail.revisions[1],
    ] });
    renderAt("/projects/prj_1?note=note_1");
    expect(await screen.findByRole("link", { name: "Investigation note · r1" })).toHaveAttribute(
      "href", "/projects/prj_1?note=" + encodeURIComponent(ref));
  });

  it("retains a link to an older filing in the note history", async () => {
    const ref = "note_1_r1@" + "c".repeat(64);
    apiMock.getProjectNote.mockResolvedValueOnce({ ...noteDetail, revisions: [
      { ...noteDetail.revisions[0], project_revision: ref }, noteDetail.revisions[1],
    ] });
    renderAt("/projects/prj_1?note=note_1");
    expect(await screen.findByRole("link", { name: "Filed review · r1" })).toHaveAttribute(
      "href", "/projects/prj_1?note=" + encodeURIComponent(ref));
  });

  it("opens the archived briefing read-only and links separately to the latest version", async () => {
    const ref = "note_1_r1@" + "a".repeat(64);
    apiMock.getProjectNote.mockResolvedValueOnce({ ...noteDetail, note: { ...noteRevision,
      revision_id: "note_1_r1", revision_number: 1, identity_hash: "a".repeat(64), content: "Archived view" } });
    renderAt("/projects/prj_1?note=" + encodeURIComponent(ref));
    expect(await screen.findByText("Archived view")).toBeVisible();
    expect(apiMock.getProjectNote).toHaveBeenCalledWith(ref);
    expect(screen.queryByText("Add revision")).toBeNull();
    expect(screen.getByText("Export r1 only")).toBeVisible();
    apiMock.exportProjectNote.mockRejectedValueOnce(new ApiError("changed", 422));
    fireEvent.click(screen.getByRole("button", { name: "Export Markdown" }));
    expect(await screen.findByText(/original review is missing/)).toBeVisible();
    expect(apiMock.exportProjectNote).toHaveBeenCalledWith(ref, "markdown");
    fireEvent.click(screen.getByRole("link", { name: "Open latest revision" }));
    expect(await screen.findByText(noteRevision.content)).toBeVisible();
    expect(screen.getByText("Add revision")).toBeVisible();
  });

  it("does not display the latest version when the requested review differs", async () => {
    renderAt("/projects/prj_1?note=note_1_r1%40" + "a".repeat(64));
    expect(await screen.findByText(/original review is missing/)).toBeVisible();
    expect(screen.queryByText(noteRevision.content)).toBeNull();
  });

  it("opens the Reports filing read-only even when a later revision breaks the project overview", async () => {
    const ref = "note_1_r1@" + "a".repeat(64);
    apiMock.getProject.mockRejectedValueOnce(new ApiError("Malformed revision", 422));
    apiMock.getProjectNote.mockResolvedValueOnce({
      note: { ...noteRevision, revision_id: "note_1_r1", revision_number: 1,
        identity_hash: "a".repeat(64), content: "Original answer" },
      revisions: [noteDetail.revisions[0]], revision_history_incomplete: true,
    });
    renderAt("/projects/prj_1?note=" + encodeURIComponent(ref));
    expect(await screen.findByText("Original answer")).toBeVisible();
    expect(screen.getByRole("alert")).toHaveTextContent("Unable to load research projects");
    expect(screen.getByText(/Revision history is incomplete/)).toBeVisible();
    expect(screen.queryByText(i18n.t("projects.openLatest"))).toBeNull();
    expect(apiMock.getProjectNote).toHaveBeenCalledWith(ref);
    expect(screen.getByText("Export r1 only")).toBeVisible();
    expect(screen.queryByText("Add revision")).toBeNull();
    expect(screen.queryByText(noteRevision.content)).toBeNull();
  });

  it("checks the original snapshots even when the owner only filed the weight change", async () => {
    apiMock.getProjectNote.mockResolvedValue({ ...noteDetail, investigation_check: {
      receipt: "matches", note_text: "changed", details: "changed", changed_fields: ["model"], prior_receipts: "changed", snapshots: "changed", market_files: "changed", reports: [],
    }, note: { ...noteRevision, evidence: [{
      kind: "investigation", ticket_id: "ticket",
      trigger: { source: "local", topic: "portfolio_weight_pp", value: -10 },
    }] } });
    renderAt("/projects/prj_1?note=note_1");
    const panel = within(await screen.findByRole("region", { name: "Cost review" }));
    expect(await panel.findByText(/Filed investigation details/)).toHaveTextContent("Evidence differs");
    expect(panel.getByText(/Filed investigation details/)).toHaveTextContent("Model");
    expect(await panel.findByText(/Question and conclusion/)).toHaveTextContent("Evidence differs");
    expect(await panel.findByText(/Earlier investigation receipts/)).toHaveTextContent("Evidence differs");
    expect(await panel.findByText(/Daily market data files/)).toHaveTextContent("Evidence differs");
    expect(await panel.findByText(/Opening and closing portfolio snapshots/)).toHaveTextContent("Evidence differs");
    expect(panel.getByText(/Original inbox receipt/)).toHaveTextContent("matches the filed record");
    expect(panel.getByText("-1,000")).toBeVisible();
    expect(panel.queryByText("Sum of contributions (percentage points)")).toBeNull();
    expect(panel.queryAllByRole("definition")).toHaveLength(0);
  });

  it("shows the recorded model, tools and portfolio trigger above the investigation", async () => {
    apiMock.getProjectNote.mockResolvedValue({ ...noteDetail, investigation_check: {
      receipt: "matches", snapshots: "changed", reports: [
        { run_id: "baseline", status: "matches", report_sha256: "a".repeat(64), checked_files: 2 },
        { run_id: "damaged", status: "unavailable", report_sha256: "b".repeat(64) },
      ],
    }, note: { ...noteRevision, evidence: [{
      kind: "investigation", ticket_id: "ticket", model: "offline-test", tools: ["financial_rigor"],
      trigger: { source: "local", topic: "portfolio_weight_pp", value: -1.125 },
      weight_effects: { price: 1.25, fx: -0.375, inventory: 0, denominator: -2 },
    }] } });
    renderAt("/projects/prj_1?note=note_1");
    const panel = await screen.findByRole("region", { name: "Cost review" });
    expect(await within(panel).findByText("offline-test")).toBeVisible();
    expect(within(panel).getByText("financial_rigor")).toBeVisible();
    expect(within(panel).getByText(/Original inbox receipt/)).toHaveTextContent("matches the filed record");
    expect(within(panel).getByText(/Opening and closing portfolio snapshots/)).toHaveTextContent("Evidence differs");
    expect(within(panel).getByRole("link", { name: "baseline" })).toHaveAttribute("href",
      "/runs/baseline?report_sha256=" + "a".repeat(64));
    expect(within(panel).getByText("damaged")).toBeVisible();
    expect(within(panel).queryByRole("link", { name: "damaged" })).toBeNull();
    expect(within(panel).getAllByText("-1.125")).toHaveLength(2);
    expect(within(panel).getByText("Sum of contributions (percentage points)")).toBeVisible();
    expect(within(panel).getAllByRole("definition").map(row => row.textContent)).toEqual(["-2", "+1.25", "-0.375", "0"]);
  });

  it("marks historical measurements and keeps the original report pin on navigation", async () => {
    const digest = "e".repeat(64);
    apiMock.getProjectIdea.mockResolvedValueOnce({ ...ideaDetail,
      runs: [{ ...ideaDetail.runs[0], report_sha256: digest, launch_matches: false },
        { run: { root: "runs", path: "study-7" }, study_id: "7", report_sha256: digest, launch_matches: false }],
      bench_history: [{ ...ideaDetail.bench_history[0], launch_matches: false }],
    });
    renderAt("/projects/prj_1?idea=idea_1");
    const panel = within(await screen.findByRole("region", { name: "12-1 momentum" }));
    expect(panel.getByRole("link", { name: "20261201_mom" })).toHaveAttribute("href", "/runs/20261201_mom?report_sha256=" + digest);
    expect(panel.getByRole("link", { name: "study-7" })).toHaveAttribute("href", "/research-lab?job=7&report_sha256=" + digest);
    expect(panel.getAllByText(/current idea differs/)).toHaveLength(3);
  });

  it("does not retroactively verify a review after a missing baseline becomes readable", async () => {
    const id = "note_0123456789ab";
    apiMock.getProjectNote.mockResolvedValue({ ...noteDetail, review_checks: {
      [id]: { status: "no_baseline", current_status: "matches" },
    }, note: { ...noteRevision, review_links: [
      { kind: "investigation", edge_id: id, project_revision: id + "_r1@" + "b".repeat(64), available_at_filing: false },
    ] } });
    renderAt("/projects/prj_1?note=note_1");
    const entry = within((await screen.findByRole("link", { name: id + "_r1" })).closest("li")!);
    expect(entry.getByText("No comparable evidence at filing")).toBeVisible();
    expect(entry.queryByText(/matches the filed record/)).toBeNull();
  });

  it("flags a changed hypothesis independently of a matching investigation", async () => {
    const id = "note_0123456789ab";
    apiMock.getProjectNote.mockResolvedValue({ ...noteDetail, review_checks: {
      [id]: { status: "matches", current_status: "matches", idea_status: "changed", current_stage: "testing" },
    }, note: { ...noteRevision, review_links: [
      { kind: "investigation", edge_id: id, project_revision: id + "_r1@" + "b".repeat(64),
        available_at_filing: true, idea_id: "idea_1", idea_title: "Portfolio drift", idea_stage: "exploring" },
    ] } });
    renderAt("/projects/prj_1?note=note_1");
    const title = await screen.findByText("Portfolio drift");
    expect(title.closest("details")).toHaveAttribute("open");
    const entry = within(title.closest("li")!);
    expect(entry.getByText("Research definition changed since filing")).toHaveClass("text-warning");
    expect(entry.getByText(/matches the filed record/)).toBeVisible();
    expect(entry.getByRole("link", { name: "Open current idea" })).toHaveAttribute("href", "/projects/prj_1?idea=idea_1");
  });

  it("keeps the reviewed investigation separate from newer edits", async () => {
    const id = "note_0123456789ab";
    const ref = id + "_r1@" + "b".repeat(64);
    apiMock.getProjectNote.mockResolvedValue({ ...noteDetail, review_checks: {
      [id]: { status: "unavailable", current_status: "unavailable", newer_revision: true },
    }, note: { ...noteRevision, review_links: [
      { kind: "investigation", edge_id: id, project_revision: ref, available_at_filing: true },
    ] } });
    renderAt("/projects/prj_1?note=note_1");
    const original = await screen.findByRole("link", { name: id + "_r1" });
    expect(original.closest("details")).toHaveAttribute("open");
    expect(original.getAttribute("href")).toContain("?note=" + encodeURIComponent(ref));
    const entry = within(original.closest("li")!);
    expect(entry.getByText(/Cannot verify the original link/)).toBeVisible();
    expect(entry.getByRole("link", { name: "Open latest revision" }).getAttribute("href")).toContain("?note=" + id);
    fireEvent.click(original);
    await waitFor(() => expect(apiMock.getProjectNote).toHaveBeenCalledWith(ref));
  });

  it("keeps definition changes separate from report matches and opens the current idea", async () => {
    apiMock.getProjectNote.mockResolvedValue({ ...noteDetail, review_checks: {
      edge: { status: "matches", idea_status: "changed", current_stage: "testing", launch_matches: false },
    }, note: { ...noteRevision, review_links: [
      { kind: "study", edge_id: "edge", run_id: "study-replay", report_sha256: "d".repeat(64),
        available_at_filing: true, idea_id: "idea_1", idea_title: "Original signal", idea_stage: "exploring" },
    ] } });
    renderAt("/projects/prj_1?note=note_1");
    const title = await screen.findByText("Original signal");
    expect(title.closest("details")).toHaveAttribute("open");
    const entry = within(title.closest("li")!);
    expect(entry.getByText("Research definition changed since filing")).toHaveClass("text-warning");
    expect(entry.getByText(/matches the filed record/)).toBeVisible();
    expect(entry.getByText(/current idea differs/)).toBeVisible();
    expect(entry.getByText("Exploring")).toBeVisible();
    expect(entry.getByText("Testing")).toBeVisible();
    fireEvent.click(entry.getByRole("link", { name: "Open current idea" }));
    await waitFor(() => expect(apiMock.getProjectIdea).toHaveBeenCalledWith("idea_1"));
  });

  it("keeps the filed return periods visible when later transfers change", async () => {
    apiMock.getProjectNote.mockResolvedValue({ ...noteDetail, review_checks: {
      shadow: { status: "changed", changed_sections: ["transfers"] },
    }, note: { ...noteRevision, review_links: [
      { kind: "paper", edge_id: "shadow", run_id: "momentum", report_sha256: "a".repeat(64),
        version: "b".repeat(64), available_at_filing: true, confirmed_sessions: 3,
        performance_start: "2026-12-07", paper_periods: [
          { start: "2026-12-08", end: "2026-12-08", sessions: 1, funded: false },
          { start: "2026-12-09", end: "2026-12-09", sessions: 1, funded: true, twr: 0.02, max_drawdown: 0 },
        ] },
    ] } });
    renderAt("/projects/prj_1?note=note_1");
    const table = await screen.findByRole("table", { name: i18n.t("portfolio.attribution.gapNote") });
    expect(within(table).getByText(i18n.t("portfolio.attribution.gap"))).toBeVisible();
    expect(within(table).getByText("2%")).toBeVisible();
    expect(within(table).getByText("2026-12-09")).toBeVisible();
  });

  it.each(["paper-closes-v2", "paper-closes-v3", "paper-closes-v4"])("shows the pinned strategy and %s scope", async (schema) => {
    const hash = "a".repeat(64);
    const version = "b".repeat(64);
    apiMock.getProjectNote.mockResolvedValue({ ...noteDetail, review_checks: {
      edge1: { status: "extended", new_confirmed_sessions: 3, launch_matches: true },
      edge4: { status: "changed", changed_sections: ["orders", "fills", "transfers", "baskets"], basket_version_gap: "2026-12-08",
        performance_gap: "invalid", performance_gap_date: "2026-12-09" },
      edge2: { status: "no_baseline" },
      edge3: { status: "unavailable" },
    }, note: { ...noteRevision, review_links: [
      { kind: "paper", edge_id: "edge1", run_id: "momentum", report_sha256: hash, version,
        idea_id: "idea_1", launch_sha256: "7".repeat(64), idea_definition_sha256: "8".repeat(64),
        available_at_filing: true, confirmed_sessions: 2, confirmed_through: "2026-12-08",
        performance_start: "2026-12-07", paper_return: "0.05555555", paper_drawdown: "0.0",
        attachment_sha256: "f".repeat(64), history_schema: schema, holding_sessions: 1, recorded_fills: 0,
        recorded_orders: schema !== "paper-closes-v2" ? 2 : undefined,
        recorded_baskets: schema === "paper-closes-v4" ? 0 : undefined,
        recorded_corporate_events: schema === "paper-closes-v4" ? 0 : undefined,
        confirmed_sha256: "c".repeat(64), compared_revision: 1, compared_identity: "a".repeat(64), new_confirmed_sessions: 1 },
      { kind: "paper", edge_id: "edge4", run_id: "another", report_sha256: hash,
        available_at_filing: true, confirmed_sessions: 1, confirmed_sha256: "d".repeat(64),
        compared_revision: 1, compared_identity: "a".repeat(64), confirmed_history_changed: true, changed_sections: "corporate" },
      { kind: "study", edge_id: "edge2", run_id: "study-test", report_sha256: hash, available_at_filing: false },
      { kind: "run", edge_id: "edge3", run_id: "legacy", report_sha256: hash },
    ] } });
    renderAt("/projects/prj_1?note=note_1");
    expect(await screen.findByText("Since filing · 3 new confirmed closes")).toBeVisible();
    expect(screen.getByText("Evidence differs from the filed record")).toHaveClass("text-warning");
    expect(screen.getByText("Orders · Fills · Applied transfers · Basket receipts")).toBeVisible();
    expect(screen.getByText(/Basket and target strategy versions differ/)).toHaveTextContent("2026-12-08");
    expect(Boolean(screen.queryByText("Basket receipts · 0"))).toBe(schema === "paper-closes-v4");
    expect(screen.getByText("2026-12-09").parentElement).toHaveTextContent("Check the closing balance");
    const performance = screen.getByText("2026-12-07").parentElement;
    expect(performance).toHaveTextContent("Total return 5.56%");
    expect(performance).toHaveTextContent("Max drawdown 0%");
    expect(screen.getByText("Corporate action postings")).toBeVisible();
    expect(screen.getByText("Cannot verify the original link or its files now")).toBeVisible();
    expect(screen.getByText(/definition already differed/)).toBeVisible();
    expect(screen.queryByText(/current idea differs/)).toBeNull();
    expect(screen.getByText(version)).toBeVisible();
    expect(screen.getByText(/Confirmed closes for this strategy version · 2/)).toBeVisible();
    expect(screen.getByText(/Confirmed closes for this strategy version · 2/)).toHaveTextContent("2026-12-08");
    expect(screen.getByText("c".repeat(64))).toBeVisible();
    expect(screen.getByText(/Closing holdings recorded for 1 of 2 sessions · 0 fills recorded/)).toHaveClass("text-warning");
    const orders = screen.queryByText("Orders recorded on confirmed dates · 2");
    const limited = screen.queryByText(/earlier check omitted order quantities/);
    const events = screen.queryByText("Corporate actions posted on confirmed dates · 0");
    const legacy = screen.getAllByText("This check omitted corporate action postings.");
    expect(legacy).toHaveLength(schema === "paper-closes-v4" ? 1 : 2);
    if (schema === "paper-closes-v4") expect(events).toBeVisible();
    else expect(events).toBeNull();
    if (schema !== "paper-closes-v2") {
      expect(orders).toBeVisible();
      expect(limited).toBeNull();
    } else {
      expect(orders).toBeNull();
      expect(limited).toBeVisible();
    }
    expect(screen.getByText("f".repeat(64))).toBeVisible();
    expect(screen.getByText(/Paper strategy attachment/)).toBeVisible();
    expect(screen.getByText(/Earlier checks did not cover holdings or fills/)).toBeVisible();
    expect(screen.getByText(/New confirmed closes since revision 1 · 1/)).toBeVisible();
    expect(screen.getByText(/Earlier records differ from revision 1/)).toBeVisible();
    expect(screen.getByText("Evidence unavailable or changed when filed")).toBeVisible();
    expect(screen.getByRole("link", { name: "momentum" })).toHaveAttribute("href", `/runs/momentum?report_sha256=${hash}`);
    expect(screen.getByRole("link", { name: "study-test" })).toHaveAttribute("href", `/research-lab?job=test&report_sha256=${hash}`);
  });

  it("selects the captured baseline across an intervening filing", async () => {
    const ref = "note_1_r1@" + "a".repeat(64);
    apiMock.getProjectNote.mockResolvedValueOnce({
      note: { ...noteRevision, revision_number: 3, revision_id: "note_1_r3", review_links: [{
        kind: "paper", edge_id: "paper", run_id: "tracked", available_at_filing: true,
        confirmed_sessions: 2, confirmed_sha256: "c".repeat(64), compared_revision: 1,
        compared_identity: "a".repeat(64), new_confirmed_sessions: 1,
      }] },
      revisions: [{ ...noteDetail.revisions[0], project_revision: ref }, noteDetail.revisions[1],
        { revision_number: 3, revision_id: "note_1_r3", identity_hash: "c".repeat(64) }],
    });
    renderAt("/projects/prj_1?note=note_1");
    expect(await screen.findByLabelText("From revision")).toHaveValue("1");
    expect(screen.getByLabelText("To revision")).toHaveValue("3");
    expect(screen.getByText(/From revision · r1/)).toHaveAttribute("href", "/projects/prj_1?note=" + encodeURIComponent(ref));
  });

  it("rejects a comparison returned for different revision contents", async () => {
    apiMock.compareProjectNote.mockResolvedValueOnce({ comparison: {
      note_id: "note_1", from: noteDetail.revisions[0], to: { ...noteDetail.revisions[1], identity_hash: "e".repeat(64) },
      content: { changed: true, diff: ["+Replacement"] }, evidence: { changed: false }, metadata: {},
    } });
    renderAt("/projects/prj_1?note=note_1");
    fireEvent.click(await screen.findByRole("button", { name: "Compare" }));
    expect(await screen.findByText(/original review is missing/)).toBeVisible();
    expect(screen.queryByText("+Replacement")).toBeNull();
    expect(screen.queryByText("Export comparison Markdown")).toBeNull();
  });

  it("discards an in-flight comparison download when the selected revision changes", async () => {
    const create = vi.fn();
    Object.assign(URL, { createObjectURL: create });
    apiMock.compareProjectNote.mockResolvedValueOnce({ comparison: {
      note_id: "note_1", from: noteDetail.revisions[0], to: noteDetail.revisions[1],
      content: { changed: false }, evidence: { changed: false }, metadata: {},
    } });
    let finish!: (value: unknown) => void;
    apiMock.exportProjectNoteComparison.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    renderAt("/projects/prj_1?note=note_1");
    fireEvent.click(await screen.findByRole("button", { name: "Compare" }));
    fireEvent.click(await screen.findByRole("button", { name: "Export comparison Markdown" }));
    fireEvent.change(screen.getByLabelText("From revision"), { target: { value: "2" } });
    await act(async () => finish({ export: { filename: "stale.md", media_type: "text/markdown", content: "old" } }));
    expect(create).not.toHaveBeenCalled();
  });

  it.each([undefined, "0".repeat(64)])("does not attribute growth to an unverified earlier filing (%s)", async identity => {
    apiMock.getProjectNote.mockResolvedValueOnce({ ...noteDetail, note: { ...noteRevision, review_links: [
      { kind: "paper", edge_id: "edge1", run_id: "momentum", available_at_filing: true,
        confirmed_sessions: 2, confirmed_sha256: "c".repeat(64), compared_revision: 1,
        compared_identity: identity, new_confirmed_sessions: 1 },
    ] } });
    renderAt("/projects/prj_1?note=note_1");
    expect(await screen.findByText("No direct check between these revisions.")).toBeInTheDocument();
    expect(screen.queryByText(/New confirmed closes since revision/)).toBeNull();
  });

  it("compares two note revisions, exports the comparison and the note, and adds a revision", async () => {
    const createObjectURL = vi.fn(() => "blob:export");
    const revokeObjectURL = vi.fn();
    Object.assign(URL, { createObjectURL, revokeObjectURL });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    apiMock.compareProjectNote.mockResolvedValue({ comparison: {
      note_id: "note_1", from: { revision_number: 1, identity_hash: "a".repeat(64) }, to: { revision_number: 2, identity_hash: "b".repeat(64) },
      paper_comparison: [{ edge_id: "edge1", status: "extended", new_confirmed_sessions: 2,
        from: {version: "ab".repeat(32), available_at_filing: true, confirmed_sessions: 1},
        to: {version: "ab".repeat(32), available_at_filing: true, confirmed_sessions: 3, confirmed_through: "2026-12-09"} },
        {edge_id: "edge2", status: "removed", to: null,
          from: {version: "cd".repeat(32), available_at_filing: false}}],
      content: { changed: true, diff: ["-Costs are small.", "+Costs halve the Sharpe."], truncated: false },
      evidence: { changed: false }, metadata: { verification_status: { from: "verified", to: "unverified" } },
    } });
    apiMock.exportProjectNoteComparison.mockResolvedValue({ export: { filename: "note_1_r1_r2.md", media_type: "text/markdown", content: "# cmp", sha256: "x" } });
    apiMock.exportProjectNote.mockResolvedValue({ export: { filename: "note_1.json", media_type: "application/json", content: "{}", sha256: "y" } });
    apiMock.reviseProjectNote.mockResolvedValue({ revision: { ...noteRevision, revision_number: 3 }, created: true });
    renderAt("/projects/prj_1?note=note_1");

    const panel = await screen.findByRole("region", { name: "Cost review" });
    expect(await within(panel).findByText("Costs halve the Sharpe.")).toBeInTheDocument();
    expect(within(panel).getByLabelText("From revision")).toHaveValue("1");
    expect(within(panel).getByLabelText("To revision")).toHaveValue("2");

    fireEvent.click(within(panel).getByRole("button", { name: "Compare" }));
    const pins = { from_identity: "a".repeat(64), to_identity: "b".repeat(64) };
    await waitFor(() => expect(apiMock.compareProjectNote).toHaveBeenCalledWith("note_1", 1, 2, pins));
    expect(await within(panel).findByText(/\+Costs halve the Sharpe\./)).toBeInTheDocument();

    expect(within(panel).getByText("New confirmed closes since revision 1 · 2")).toBeInTheDocument();
    expect(within(panel).getByText("Tracking link removed")).toBeInTheDocument();
    expect(within(panel).getAllByText("abababababab")).toHaveLength(2);
    fireEvent.click(within(panel).getByRole("button", { name: "Export comparison Markdown" }));
    await waitFor(() => expect(apiMock.exportProjectNoteComparison).toHaveBeenCalledWith("note_1", 1, 2, "markdown", pins));
    fireEvent.click(within(panel).getByRole("button", { name: "Export JSON" }));
    await waitFor(() => expect(apiMock.exportProjectNote).toHaveBeenCalledWith("note_1", "json"));
    await waitFor(() => expect(click).toHaveBeenCalledTimes(2));
    expect(createObjectURL).toHaveBeenCalledTimes(2);

    fireEvent.click(within(panel).getByRole("button", { name: "Add revision" }));
    expect(within(panel).getByLabelText("Content (Markdown)")).toHaveValue("Costs halve the Sharpe.");
    fireEvent.change(within(panel).getByLabelText("Content (Markdown)"), { target: { value: "Costs cut the Sharpe by 60%." } });
    fireEvent.change(within(panel).getByLabelText("Additional evidence URIs (one per line)"), { target: { value: "https://example.test/b" } });
    fireEvent.click(within(panel).getByRole("button", { name: "Save revision" }));
    await waitFor(() => expect(apiMock.reviseProjectNote).toHaveBeenCalledWith("note_1", {
      body: "Costs cut the Sharpe by 60%.", data_as_of: "2026-12-02",
      evidence: [{ source_uri: "https://example.test/a" }, { source_uri: "https://example.test/b" }],
    }));
    expect(await within(panel).findByText("Saved revision r3.")).toBeInTheDocument();
    click.mockRestore();
  });
});
