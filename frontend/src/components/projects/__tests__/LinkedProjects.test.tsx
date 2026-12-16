import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { LinkedProjects } from "../LinkedProjects";

const apiMock = vi.hoisted(() => ({ getLinkedProjects: vi.fn(), getProject: vi.fn(), listProjects: vi.fn(), save: vi.fn() }));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock, request: apiMock.save };
});

describe("LinkedProjects", () => {
  beforeAll(async () => { await i18n.changeLanguage("en"); });
  beforeEach(() => apiMock.getLinkedProjects.mockReset());

  it("links the projects that reference a run", async () => {
    apiMock.getLinkedProjects.mockResolvedValue({ projects: [
      { project_id: "prj_1", name: "Momentum study", status: "active" },
      { project_id: "prj_2", name: "Old idea", status: "archived" },
    ] });
    render(<MemoryRouter><LinkedProjects runId="20261201_mom" /></MemoryRouter>);

    expect(await screen.findByRole("link", { name: "Momentum study" })).toHaveAttribute("href", "/projects/prj_1");
    expect(screen.getByRole("link", { name: /Old idea/ })).toHaveTextContent("Archived");
    expect(apiMock.getLinkedProjects).toHaveBeenCalledWith({ run_id: "20261201_mom" });
  });

  it("looks a Research Lab study up by its id and renders nothing when no project links it", async () => {
    apiMock.getLinkedProjects.mockResolvedValue({ projects: [] });
    const { container } = render(<MemoryRouter><LinkedProjects studyId="0123456789abcdef0123456789abcdef" /></MemoryRouter>);

    await waitFor(() => expect(apiMock.getLinkedProjects).toHaveBeenCalledWith({ study_id: "0123456789abcdef0123456789abcdef" }));
    expect(container).toBeEmptyDOMElement();
  });
});

it("keeps every confirmed destination through a late lookup and resets on a new report", async () => {
  await i18n.changeLanguage("en");
  const projects = ["First", "Second", "Third"].map(name => ({ name, project_id: name, status: "active" }));
  let resolve!: (data: { projects: typeof projects }) => void;
  apiMock.getLinkedProjects.mockReturnValueOnce(new Promise(done => { resolve = done; }))
    .mockResolvedValue({ projects: [] });
  apiMock.listProjects.mockResolvedValue({ projects });
  apiMock.getProject.mockResolvedValue({ ideas: [] });
  apiMock.save.mockResolvedValue({ linked: [{}] });
  const page = (pin: string) => <MemoryRouter><LinkedProjects studyId="audit" allowLink reportPin={pin} /></MemoryRouter>;
  const view = render(page("original"));
  for (const name of ["Second", "Third"]) {
    fireEvent.click(screen.getByText("Link to project"));
    fireEvent.change(await screen.findByRole("combobox"), { target: { value: name } });
    fireEvent.click(screen.getByText("Save"));
    expect(await screen.findByRole("link", { name })).toHaveAttribute("href", "/projects/" + name);
    expect(apiMock.save).toHaveBeenLastCalledWith("/api/projects/links", {
      method: "POST", body: JSON.stringify({ id: name, runs: [{ study_id: "audit", report_sha256: "original" }] }),
    });
  }
  resolve({ projects: projects.slice(0, 2) });
  await screen.findByRole("link", { name: "First" });
  expect(screen.getAllByRole("link")).toHaveLength(3);
  view.rerender(page("changed"));
  expect(screen.queryByRole("link")).toBeNull();
  await waitFor(() => expect(apiMock.getLinkedProjects).toHaveBeenCalledTimes(2));
});
