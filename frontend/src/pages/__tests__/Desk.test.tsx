import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { Desk } from "../Desk";

const desk = vi.hoisted(() => ({ catalog: vi.fn(), runs: vi.fn(), plan: vi.fn(), copy: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: { desk } }));

beforeEach(async () => {
  await i18n.changeLanguage("en");
  desk.catalog.mockReset().mockResolvedValue({ templates: ["builtin/investment_committee"], definitions: [] });
  desk.runs.mockReset().mockResolvedValue([{ id: "prior", definition_id: "builtin/investment_committee", status: "completed" }]);
  desk.plan.mockReset().mockImplementation(async (id: string) => ({
    definition_id: id, revision: 1, schema_version: 1, as_of: null,
    data_requirements: [{ data_surface: "income_statement", tool_name: "financial_statements", required: true }],
    variables: [{ name: "target", value_type: "instrument", required: true }],
    budget: { tokens: 3000000, requests: null, seconds: 1200 },
  }));
  desk.copy.mockReset().mockResolvedValue({ definition_id: "user/local" });
});

it("lists actual plans, uses a namespaced copy, and opens saved workflows and past runs", async () => {
  render(<Desk />, { wrapper: MemoryRouter });
  fireEvent.click(await screen.findByRole("button", { name: "Investment Committee" }));
  expect(await screen.findByText("income_statement")).toBeVisible();
  expect(screen.getByText("3,000,000")).toBeVisible();
  expect(screen.getByRole("button", { name: "Run Desk" })).toBeDisabled();

  fireEvent.change(screen.getByLabelText("Copy ID (letters, numbers, _ or -)"), { target: { value: "local" } });
  fireEvent.click(screen.getByRole("button", { name: "Copy template" }));
  expect(desk.copy).toHaveBeenCalledWith("builtin/investment_committee", "user/local");
  expect(await screen.findByRole("link", { name: "Open editor" })).toHaveAttribute("href", "/desk/edit?id=user%2Flocal");
  expect(within(screen.getByRole("link", { name: /Investment Committee/ })).getByText("Completed")).toBeVisible();
});
