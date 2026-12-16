import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { LinkResearch } from "../LinkResearch";
import { ResearchRecords } from "../ResearchRecords";
import type { ProjectDetail } from "@/lib/api";

const mock = vi.hoisted(() => ({ createProject: vi.fn(), listProjects: vi.fn(), getProject: vi.fn(), save: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: mock, request: mock.save }));

beforeAll(async () => { await i18n.changeLanguage("en"); });
it.each([{ study_id: "study1" }, { paper_account_id: "p1", binding_id: "a".repeat(32), version: "b".repeat(64) }])(
  "archives the reviewed evidence with the selected idea only after confirmation", async (evidence) => {
    mock.listProjects.mockResolvedValue({ projects: [{ project_id: "prj_1", name: "Rates" }] });
    mock.getProject.mockResolvedValue({ ideas: [{ idea_id: "idea_2", title: "Momentum" }] });
    mock.save.mockResolvedValue({ linked: [] });
    render(<MemoryRouter><LinkResearch evidence={evidence} /></MemoryRouter>);
    expect(mock.listProjects).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Link to project"));
    await screen.findByRole("option", { name: "Rates" });
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "prj_1" } });
    await screen.findByRole("option", { name: "Momentum" });
    fireEvent.change(screen.getByLabelText(i18n.t("projects.ideas")), { target: { value: "idea_2" } });
    expect(mock.save).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(i18n.t("projects.save")));
    await waitFor(() => expect(mock.save).toHaveBeenCalledWith("/api/projects/links", {
      method: "POST", body: JSON.stringify({ id: "idea_2", runs: [evidence] }),
    }));
    expect(await screen.findByRole("link", { name: "Rates" })).toHaveAttribute("href", "/projects/prj_1");
  });

it("keeps stale evidence visible without linking to the wrong simulation", () => {
  const detail = { project: { project_id: "prj_1", status: "active" }, ideas: [], research: [
    { entry_id: "prj_1", linked_at: "2026-12-14", kind: "paper", available: false, run_id: "old", confirmed_sessions: 99, report_sha256: "stale", performance_start: "2026-11-01", paper_return: "9", paper_drawdown: "-0.01" },
    { entry_id: "prj_1", linked_at: "2026-12-14", kind: "paper", available: true, account_id: "new", binding_id: "current", version: "v1", run_id: "source", report_sha256: "abc",
      confirmed_sessions: 2, confirmed_through: "2026-12-08",
      performance_gap: "missing", performance_gap_date: "2026-12-07" },
  ] } as unknown as ProjectDetail;
  render(<MemoryRouter><ResearchRecords detail={detail} /></MemoryRouter>);
  expect(screen.getByText(i18n.t("projects.changedEvidence"))).toBeInTheDocument();
  expect(screen.getByRole("link", { name: i18n.t("paper.title") })).toHaveAttribute("href", "/paper-trading?account=new&binding=current&version=v1");
  expect(screen.getByRole("link", { name: i18n.t("reports.fullReport") })).toHaveAttribute("href", "/runs/source?report_sha256=abc");
  expect(screen.getByText("2026-12-08").parentElement).toHaveTextContent(i18n.t("projects.paperCloses", { total: 2 }));
  expect(screen.queryByText(/99/)).toBeNull();
  expect(screen.queryByText("900%")).toBeNull();
  expect(screen.getByText("2026-12-07").parentElement).toHaveTextContent(i18n.t("projects.missingSession"));
  expect(screen.getByRole("link", { name: i18n.t("projects.review") })).toHaveAttribute("href", "/scheduled?project=prj_1");
});

it("distinguishes checked files from report-only links and hides stale counts", () => {
  const detail = { project: {}, ideas: [], research: [13, 0, 99].map(checked_files => ({
    entry_id: "project", linked_at: "2026-12-14", kind: "run", run_id: String(checked_files),
    available: checked_files !== 99, checked_files,
  })) } as unknown as ProjectDetail;
  const { container } = render(<MemoryRouter><ResearchRecords detail={detail} /></MemoryRouter>);
  expect(container).toHaveTextContent(i18n.t("projects.checkedFiles", { total: 13 }));
  expect(container).toHaveTextContent(i18n.t("projects.reportOnly"));
  expect(container).not.toHaveTextContent(i18n.t("projects.checkedFiles", { total: 99 }));
});

it("shows the sharing scope and files only the selected investigation receipt", async () => {
  mock.listProjects.mockResolvedValue({ projects: [{ project_id: "prj_1", name: "Rates" }] });
  mock.getProject.mockResolvedValue({ ideas: [] });
  const ref = "note_1_r1@" + "b".repeat(64);
  mock.save.mockResolvedValue({ linked: [{ note_id: "note_1", project_revision: ref }] });
  render(<MemoryRouter><LinkResearch evidence={{ investigation_id: "ticket", receipt_sha256: "digest" }} /></MemoryRouter>);
  fireEvent.click(screen.getByText("Link to project"));
  expect(screen.getByText(/visible to project Agents/)).toBeVisible();
  await screen.findByRole("option", { name: "Rates" });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "prj_1" } });
  fireEvent.click(screen.getByText(i18n.t("projects.save")));
  expect(await screen.findByRole("link", { name: "Rates" })).toHaveAttribute("href", "/projects/prj_1?note=" + encodeURIComponent(ref));
  expect(mock.save).toHaveBeenLastCalledWith("/api/projects/links", {
    method: "POST", body: JSON.stringify({ id: "prj_1", runs: [{ investigation_id: "ticket", receipt_sha256: "digest" }] }),
  });
});


it("requires separate consent when the project changes before sharing weight contributions", async () => {
  mock.listProjects.mockResolvedValue({ projects: [
    { project_id: "prj_1", name: "Rates" }, { project_id: "prj_2", name: "FX" },
  ] });
  mock.getProject.mockResolvedValue({ ideas: [] });
  mock.save.mockRejectedValueOnce(new Error("scope changed")).mockResolvedValue({ linked: [{ note_id: "note_2" }] });
  const evidence = { investigation_id: "ticket", receipt_sha256: "digest" };
  render(<MemoryRouter><LinkResearch evidence={evidence} canShareWeights /></MemoryRouter>);
  fireEvent.click(screen.getByText("Link to project"));
  await screen.findByRole("option", { name: "FX" });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "prj_1" } });
  const permission = screen.getByRole("checkbox", { name: /four weight contributions/ });
  expect(permission).not.toBeChecked();
  fireEvent.click(permission);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "prj_2" } });
  expect(permission).not.toBeChecked();
  fireEvent.click(permission);
  fireEvent.click(screen.getByText(i18n.t("projects.save")));
  expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("projects.shareWeightsError"));
  fireEvent.click(screen.getByText(i18n.t("projects.save")));
  expect(await screen.findByRole("link", { name: "FX" })).toHaveAttribute("href", "/projects/prj_2?note=note_2");
  expect(mock.save).toHaveBeenLastCalledWith("/api/projects/links", {
    method: "POST", body: JSON.stringify({ id: "prj_2", runs: [{ ...evidence, include_weight_effects: true }] }),
  });
});

it("carries the same source digest to Lab and Paper and omits Lab for native ledger reports", () => {
  const detail = { project: { project_id: "prj_1", status: "active" }, ideas: [], research: [
    { entry_id: "prj_1", linked_at: "2026-12-14", kind: "run", available: true, run_id: "base", report_sha256: "abc" },
    { entry_id: "prj_1", linked_at: "2026-12-14", kind: "run", available: true, run_id: "native", report_sha256: "def", has_lab_prices: false },
  ] } as unknown as ProjectDetail;
  render(<MemoryRouter><ResearchRecords detail={detail} /></MemoryRouter>);
  expect(screen.getByRole("link", { name: i18n.t("researchLab.title") })).toHaveAttribute("href", "/research-lab?run=base&report_sha256=abc");
  expect(screen.getAllByRole("link", { name: i18n.t("paper.title") }).map(link => link.getAttribute("href"))).toEqual([
    "/paper-trading?run=base&report_sha256=abc&project=prj_1", "/paper-trading?run=native&report_sha256=def&project=prj_1",
  ]);
});

it("distinguishes a verified replay from a report without checked inputs", () => {
  const detail = { project: {}, ideas: [], research: [{
    entry_id: "project", linked_at: "2026-12-14", kind: "study", study_id: "example",
    available: true, checked_files: 0, replay_files: 7,
  }] } as unknown as ProjectDetail;
  const { container } = render(<MemoryRouter><ResearchRecords detail={detail} /></MemoryRouter>);
  expect(container).toHaveTextContent(i18n.t("researchLab.replayInputs"));
  expect(container).toHaveTextContent(i18n.t("projects.checkedFiles", { total: 7 }));
  expect(container).not.toHaveTextContent(i18n.t("projects.reportOnly"));
});

it("distinguishes verified factor inputs from a report without checked inputs", () => {
  const detail = { project: {}, ideas: [], research: [{
    entry_id: "project", linked_at: "2026-12-14", kind: "study", study_id: "example",
    available: true, checked_files: 0, factor_audit: true, audit_files: 7,
  }] } as unknown as ProjectDetail;
  const { container } = render(<MemoryRouter><ResearchRecords detail={detail} /></MemoryRouter>);
  expect(container).toHaveTextContent(i18n.t("researchLab.auditInputs"));
  expect(container).toHaveTextContent(i18n.t("projects.checkedFiles", { total: 7 }));
  expect(container).not.toHaveTextContent(i18n.t("projects.reportOnly"));
});

it("creates a first project in place and retries filing without duplicating the project", async () => {
  vi.clearAllMocks();
  mock.listProjects.mockResolvedValue({ projects: [] });
  mock.createProject.mockRejectedValueOnce(new Error("invalid name"))
    .mockResolvedValue({ project: { project_id: "prj_new", name: "Warmup" } });
  mock.getProject.mockResolvedValue({ ideas: [] });
  mock.save.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ linked: [] });
  const evidence = { study_id: "audit", report_sha256: "pinned" };
  render(<MemoryRouter><LinkResearch evidence={evidence} /></MemoryRouter>);
  fireEvent.click(screen.getByText("Link to project"));
  const create = await screen.findByRole("button", { name: "Create project" });
  expect(create).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: " Warmup " } });
  fireEvent.change(screen.getByLabelText("Research question (optional)"), { target: { value: "When?" } });
  fireEvent.click(create);
  expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("projects.saveError"));
  expect(screen.getByLabelText("Name")).toHaveValue(" Warmup ");
  fireEvent.click(create);
  expect(await screen.findByRole("combobox")).toHaveValue("prj_new");
  expect(mock.createProject).toHaveBeenCalledWith({ name: "Warmup", question: "When?" });
  expect(mock.save).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Save"));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByText("Save"));
  expect(await screen.findByRole("link", { name: "Warmup" })).toHaveAttribute("href", "/projects/prj_new");
  expect(mock.createProject).toHaveBeenCalledTimes(2);
  expect(mock.save).toHaveBeenLastCalledWith("/api/projects/links", {
    method: "POST", body: JSON.stringify({ id: "prj_new", runs: [evidence] }),
  });
});

it("drops sharing consent on project creation and clears the destination on receipt changes", async () => {
  vi.clearAllMocks();
  mock.listProjects.mockResolvedValue({ projects: [{ project_id: "prj_old", name: "Old" }] });
  mock.createProject.mockResolvedValue({ project: { project_id: "prj_new", name: "New" } });
  mock.getProject.mockResolvedValue({ ideas: [] });
  const picker = (digest: string) => <MemoryRouter><LinkResearch canShareWeights
    evidence={{ investigation_id: "ticket", receipt_sha256: digest }} /></MemoryRouter>;
  const view = render(picker("first"));
  fireEvent.click(screen.getByText("Link to project"));
  const select = await screen.findByRole("combobox");
  fireEvent.change(select, { target: { value: "prj_old" } });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.change(select, { target: { value: "new" } });
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "New" } });
  fireEvent.click(screen.getByText("Create project"));
  expect(await screen.findByRole("checkbox")).not.toBeChecked();
  fireEvent.click(screen.getByRole("checkbox"));
  view.rerender(picker("second"));
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByText("Save")).toBeNull();
  expect(mock.save).not.toHaveBeenCalled();
});

it("shows the Paper version and asks for a fresh check after a rejected save", async () => {
  mock.listProjects.mockResolvedValue({ projects: [{ project_id: "prj_1", name: "Rates" }] });
  mock.getProject.mockResolvedValue({ ideas: [] });
  mock.save.mockRejectedValueOnce(new Error("changed"));
  const evidence = { paper_account_id: "p1", binding_id: "a".repeat(32), version: "b".repeat(64) };
  render(<MemoryRouter><LinkResearch evidence={evidence} /></MemoryRouter>);
  fireEvent.click(screen.getByText("Link to project"));
  await screen.findByRole("option", { name: "Rates" });
  expect(screen.getByTitle(evidence.version)).toHaveTextContent(evidence.version.slice(0, 12));
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "prj_1" } });
  fireEvent.click(screen.getByText(i18n.t("projects.save")));
  expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("projects.paperLinkError"));
});

it("keeps the Paper link and close count but hides returns from a conflicting basket", () => {
  const detail = { project: { project_id: "prj_1", status: "active" }, ideas: [], research: [
    { entry_id: "prj_1", linked_at: "2026-12-14", kind: "paper", available: true, account_id: "paper1",
      confirmed_sessions: 2, basket_version_gap: "2026-12-08", performance_start: "2026-12-07",
      paper_return: "0.17", paper_drawdown: "-0.03" },
  ] } as unknown as ProjectDetail;
  render(<MemoryRouter><ResearchRecords detail={detail} /></MemoryRouter>);
  expect(screen.getByText(/Basket and target strategy versions differ/)).toHaveTextContent("2026-12-08");
  expect(screen.getByText(i18n.t("projects.paperCloses", { total: 2 }))).toBeVisible();
  expect(screen.queryByText(/17%|3%/)).toBeNull();
  expect(screen.getByRole("link", { name: i18n.t("paper.title") })).toHaveAttribute("href", "/paper-trading?account=paper1");
});

it.each(["valid", "archived", "missing idea", "changed report"])("checks the source before preselecting Paper evidence (%s)", async state => {
  const project = { project_id: "prj_1", name: "Rates", status: state === "archived" ? "archived" : "active" };
  mock.listProjects.mockResolvedValue({ projects: [project] });
  mock.getProject.mockResolvedValue({ project, ideas: state === "missing idea" ? [] : [{ idea_id: "idea_2", title: "Momentum" }],
    research: [{ kind: "run", entry_id: "idea_2", available: true, run_id: "base", report_sha256: state === "changed report" ? "new" : "abc" }] });
  mock.save.mockClear().mockResolvedValue({ linked: [] });
  const evidence = { paper_account_id: "p1", binding_id: "current", version: "v1" };
  render(<MemoryRouter><LinkResearch evidence={evidence} origin={{ project: "prj_1", idea: "idea_2", run: "base", report: "abc" }} /></MemoryRouter>);
  fireEvent.click(screen.getByText("Link to project"));
  await screen.findByRole("option", { name: "Rates" });
  expect(mock.save).not.toHaveBeenCalled();
  if (state !== "valid") {
    expect(screen.getByRole("combobox")).toHaveValue("");
    expect(screen.queryByText(i18n.t("projects.save"))).toBeNull();
    return;
  }
  expect(screen.getByLabelText(i18n.t("projects.ideas"))).toHaveValue("idea_2");
  fireEvent.click(screen.getByText(i18n.t("projects.save")));
  expect(await screen.findByRole("link", { name: i18n.t("projects.review") })).toHaveAttribute("href", "/scheduled?project=prj_1");
  expect(mock.save).toHaveBeenCalledWith("/api/projects/links", {
    method: "POST", body: JSON.stringify({ id: "idea_2", runs: [evidence] }),
  });
});
