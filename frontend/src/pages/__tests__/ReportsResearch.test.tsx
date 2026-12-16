import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { Reports } from "../Reports";

const reports = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api: { reports } }));

it("opens a completed study at its listed digest and flags legacy evidence", async () => {
  const id = "b".repeat(32);
  const digest = "a".repeat(64);
  const study = {
    run_id: id, source: "research", created_at: "2026-12-10T00:00:00Z",
    status: "completed", study_action: "factor_audit", version: digest,
    report_sha256: digest, report_hash_origin: "read_time", parts: ["analysis"],
  };
  reports.mockImplementation(async (params: URLSearchParams) => {
    const items = params.get("source") === "research" ? [study] : [];
    return { items, total: items.length, errors: [], statuses: ["completed"] };
  });
  render(<Reports />, { wrapper: MemoryRouter });
  fireEvent.click(await screen.findByRole("button", { name: "Research Lab" }));
  expect(await screen.findByText("Factor contracts")).toBeVisible();
  expect(screen.getByText("Unverified")).toBeVisible();
  expect(screen.getByRole("link", { name: "Full Report" })).toHaveAttribute(
    "href", `/research-lab?job=${id}&report_sha256=${digest}`,
  );
  expect(screen.getByRole("combobox", { name: "Export" })).toHaveValue("analysis");
});

it("opens the original project review even after another revision was filed", async () => {
  const version = "c".repeat(64);
  const project = "prj_123456789abc";
  const note = "note_123456789abc_r1";
  const review = {
    run_id: `${project}_${note}`, source: "review", created_at: "2026-12-10T00:00:00Z",
    status: "completed", prompt: "Weekly check", project_id: project,
    project_revision: `${note}@${version}`, version, parts: ["markdown"],
  };
  reports.mockImplementation(async (params: URLSearchParams) => {
    const items = params.get("source") === "review" ? [review] : [];
    return { items, total: items.length, errors: [], statuses: ["completed"] };
  });
  render(<Reports />, { wrapper: MemoryRouter });
  fireEvent.click(await screen.findByRole("button", { name: "Filed review" }));
  expect(await screen.findByText("Weekly check")).toBeVisible();
  expect(screen.getByText("Unverified")).toBeVisible();
  expect(screen.getByRole("link", { name: "Full Report" })).toHaveAttribute(
    "href", `/projects/${project}?note=${note}%40${version}`,
  );
  expect(screen.getByRole("combobox", { name: "Export" })).toHaveValue("markdown");
});
