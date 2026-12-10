import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
  decay_history: [{ decay_signal: "warning", ic_ratio: 0.55, rolling_ir: 0.4, consecutive_warnings: 1, detail: "sharpe fell", created_at: "2026-12-02" }],
  evidence: { found: true, rows: [{ regime: "bear_market", trades_in_regime: 14, return_in_regime: -0.05, excess_in_regime: 0.02, sharpe_in_regime: 0.3, max_drawdown_in_regime: -0.12, evidence_quality: "adequate", decay_status: "fresh", warnings: ["thin sample"], last_verified: "2026-12-01" }] },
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
    { revision_id: "note_1_r1", revision_number: 1, data_as_of: "2026-12-01", verification_status: "verified", created_at: "2026-12-01T10:00:00Z" },
    { revision_id: "note_1_r2", revision_number: 2, data_as_of: "2026-12-02", verification_status: "unverified", created_at: "2026-12-02T10:00:00Z" },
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

  it("compares two note revisions, exports the comparison and the note, and adds a revision", async () => {
    const createObjectURL = vi.fn(() => "blob:export");
    const revokeObjectURL = vi.fn();
    Object.assign(URL, { createObjectURL, revokeObjectURL });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    apiMock.compareProjectNote.mockResolvedValue({ comparison: {
      note_id: "note_1", from: { revision_number: 1 }, to: { revision_number: 2 },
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
    await waitFor(() => expect(apiMock.compareProjectNote).toHaveBeenCalledWith("note_1", 1, 2));
    expect(await within(panel).findByText(/\+Costs halve the Sharpe\./)).toBeInTheDocument();

    fireEvent.click(within(panel).getByRole("button", { name: "Export comparison Markdown" }));
    await waitFor(() => expect(apiMock.exportProjectNoteComparison).toHaveBeenCalledWith("note_1", 1, 2, "markdown"));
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
