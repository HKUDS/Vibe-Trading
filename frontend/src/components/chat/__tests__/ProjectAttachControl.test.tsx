import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { ApiError } from "@/lib/api";
import { ProjectAttachControl } from "../ProjectAttachControl";

const apiMock = vi.hoisted(() => ({
  getSessionProject: vi.fn(),
  setSessionProject: vi.fn(),
  listProjects: vi.fn(),
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});

const pinned = { project_id: "prj_1", pinned: true, name: "Momentum study", status: "active" };

function renderControl() {
  return render(<MemoryRouter><ProjectAttachControl sessionId="s1" refreshKey={0} /></MemoryRouter>);
}

describe("ProjectAttachControl", () => {
  beforeAll(async () => { await i18n.changeLanguage("en"); });
  beforeEach(() => {
    Object.values(apiMock).forEach((mock) => mock.mockReset());
    apiMock.listProjects.mockResolvedValue({ projects: [
      { project_id: "prj_1", name: "Momentum study", status: "active" },
      { project_id: "prj_2", name: "Value tilt", status: "active" },
    ] });
  });

  it("shows a pinned attach and detaches it", async () => {
    apiMock.getSessionProject.mockResolvedValue({ project: pinned });
    apiMock.setSessionProject.mockResolvedValue({ project: null });
    renderControl();

    expect(await screen.findByRole("link", { name: "Momentum study" })).toHaveAttribute("href", "/projects/prj_1");
    expect(screen.getByText("Pinned")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Detach" }));

    await waitFor(() => expect(apiMock.setSessionProject).toHaveBeenCalledWith("s1", null));
    expect(await screen.findByText("No project")).toBeInTheDocument();
  });

  it("distinguishes a failed project read from a confirmed empty session", async () => {
    apiMock.getSessionProject.mockRejectedValueOnce(new Error("private path")).mockResolvedValue({ project: null });
    renderControl();
    expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("projects.loadError"));
    expect(screen.queryByText("No project")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("No project")).toBeInTheDocument();
    expect(apiMock.setSessionProject).not.toHaveBeenCalled();
  });

  it("does not reopen a cancelled picker when its list arrives", async () => {
    let resolve!: (value: { projects: unknown[] }) => void;
    apiMock.listProjects.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
    apiMock.getSessionProject.mockResolvedValue({ project: null });
    renderControl();
    fireEvent.click(await screen.findByRole("button", { name: "Attach a project" }));
    await waitFor(() => expect(apiMock.listProjects).toHaveBeenCalledOnce());
    expect(screen.queryByText("No active projects")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await act(async () => resolve({ projects: [pinned] }));
    expect(screen.queryByRole("combobox")).toBeNull();
  });

  it("attaches an active project picked from the list", async () => {
    apiMock.getSessionProject.mockResolvedValue({ project: null });
    apiMock.setSessionProject.mockResolvedValue({ project: { ...pinned, project_id: "prj_2", name: "Value tilt" } });
    renderControl();

    fireEvent.click(await screen.findByRole("button", { name: "Attach a project" }));
    await waitFor(() => expect(apiMock.listProjects).toHaveBeenCalledWith("active"));
    fireEvent.change(await screen.findByRole("combobox", { name: "Attach a project" }), { target: { value: "prj_2" } });
    fireEvent.click(screen.getByRole("button", { name: "Attach" }));

    await waitFor(() => expect(apiMock.setSessionProject).toHaveBeenCalledWith("s1", "prj_2"));
    expect(await screen.findByRole("link", { name: "Value tilt" })).toBeInTheDocument();
    expect(screen.getByText("Pinned")).toBeInTheDocument();
  });

  it("asks the user to wait when the session is busy", async () => {
    apiMock.getSessionProject.mockResolvedValue({ project: pinned });
    apiMock.setSessionProject.mockRejectedValue(new ApiError("Cannot change the project while a turn is running", 409));
    renderControl();

    fireEvent.click(await screen.findByRole("button", { name: "Detach" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Wait for the turn to finish, then try again.");
    expect(screen.getByRole("link", { name: "Momentum study" })).toBeInTheDocument();
  });
});
