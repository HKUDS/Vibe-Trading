import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { LinkedProjects } from "../LinkedProjects";

const apiMock = vi.hoisted(() => ({ getLinkedProjects: vi.fn() }));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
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
