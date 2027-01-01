import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import type { ProjectIdea } from "@/lib/api";
import { ThesisStrategy, type Trial } from "../ThesisStrategy";
import type { DocumentRow } from "../researchInputs";

const { request, preview, write } = vi.hoisted(() => ({
  request: vi.fn(),
  preview: vi.fn(),
  write: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ request, paperApi: { preview, write } }));
beforeAll(async () => {
  await i18n.changeLanguage("en");
});
beforeEach(() => {
  vi.resetAllMocks();
  request.mockResolvedValue({ revision: "added" });
});
const idea = {
  idea_id: "idea_1",
  project_id: "prj_1",
  title: "Growth",
  thesis: "Subscriptions",
  invalidation_notes: "Margins",
  instruments: ["AAPL.US"],
} as ProjectIdea;
const period = {
  start: "2025-01-06",
  end: "2025-02-04",
  total_return: 0.05,
  drawdown: -0.04,
  first_target: 0,
  examples: [],
  fills: 2,
  run: "run1",
  report: "digest",
  benchmark: 0.1,
};
const trial: Trial = {
  revision: "test1",
  schema: "thesis-strategy/v1",
  created_at: "2025-05-06",
  input: {
    symbol: "AAPL.US",
    claim: "Subscriptions",
    risk: "Margins",
    source: "Report",
    available: "2024-11-01",
    eps: 5,
    multiple: 30,
    entry: 5,
    full: 20,
    cap: 25,
    cash: 10000,
    review_loss: 1,
    start: "2025-01-02",
    end: "2025-02-04",
  },
  result: {
    strategy: "idea_2",
    symbol: "AAPL.US",
    currency: "USD",
    provider: "sina",
    price: 150,
    claim: "Subscriptions",
    risk: "Margins",
    available: "2024-11-01",
    close: 120,
    margin: 20,
    weight: 25,
    backtest: period,
    replay: period,
  },
  check: { accounts: [], flags: ["drawdown"] },
};
function show(trials: Trial[] = [], history: DocumentRow[] = []) {
  render(
    <MemoryRouter>
      <ThesisStrategy initial="" idea={idea} history={history} trials={trials} refresh={vi.fn()} />
    </MemoryRouter>,
  );
}
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const fill = (name: string, value: string) =>
  fireEvent.change(screen.getByLabelText(name), { target: { value } });
const payload = () => JSON.parse(request.mock.calls[0][1].body);
it("previews prices and accepts integer cash before sending only assumptions", async () => {
  show();
  click("Set up test");
  fill("Publication date", "2024-11-01");
  fill("Annual EPS in trading currency", "5");
  fill("Assumed P/E", "30");
  fill("Earnings source", "Annual report");
  expect(screen.getByText("150 USD")).toBeInTheDocument();
  expect(screen.getByText("135")).toBeInTheDocument();
  expect((screen.getByLabelText(/Starting cash/) as HTMLInputElement).checkValidity()).toBe(true);
  click("Run backtest and replay");
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
  expect(payload().input).toMatchObject({
    symbol: "AAPL.US",
    eps: 5,
    multiple: 30,
    cash: 10000,
    claim: "Subscriptions",
  });
  expect(payload().input).not.toHaveProperty("price");
});
it("pins a DCF scenario and never resubmits a client-computed price", async () => {
  show(
    [],
    [
      {
        revision: "case1",
        schema: "thesis-case/v1",
        created_at: "2025-01-01",
        document: {
          input: { instrument: "AAPL.US", as_of: "2024-11-01", claim: "Renewals" },
          valuation: { scenarios: [{ id: "Base", per_share: 130 }] },
        },
      },
    ],
  );
  click("Set up test");
  expect(screen.getByText("Renewals")).toBeInTheDocument();
  expect(screen.queryByLabelText(/Shares per lot/)).not.toBeInTheDocument();
  click("Run backtest and replay");
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
  expect(payload().input).toMatchObject({ case_ref: "case1", scenario: "Base" });
  expect(payload().input).not.toHaveProperty("eps");
});
it("requires a second click to start paper trading and links only the confirmed binding", async () => {
  show([trial]);
  preview.mockResolvedValue({ version: "p1" });
  write.mockResolvedValue({ id: "paper1", binding_id: "b1", versions: [{ binding_id: "b1", sha256: "p1" }] });
  click("Start paper trading today");
  expect(write).not.toHaveBeenCalled();
  click("Create paper account");
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
  expect(write).toHaveBeenCalledWith(
    expect.objectContaining({ automatic: false, report_sha256: "digest", strategy_ref: "run1" }),
  );
  expect(payload()).toEqual({
    id: "idea_2",
    runs: [{ paper_account_id: "paper1", version: "p1", binding_id: "b1" }],
  });
});
it("keeps pending closes out of performance and carries the revised thesis into a new test", async () => {
  show([
    {
      ...trial,
      schema: "strategy-feedback/v1",
      revision: "review1",
      input: { test: "test1", updated_claim: "Slower growth", decision: "revise", reason: "Margins fell" },
    },
    {
      ...trial,
      check: {
        flags: ["drawdown"],
        accounts: [
          {
            account: "a",
            binding: "b",
            paper_version: "paperHash",
            reason: "missing_closes",
            total_return: null,
            end: null,
          },
        ],
      },
    },
  ]);
  expect(screen.getByRole("link", { name: /Waiting for a new close/ })).toHaveAttribute(
    "href",
    expect.stringContaining("binding=b&version=paperHash"),
  );
  click("Adjust and retest");
  expect(screen.getByDisplayValue("Slower growth")).toBeInTheDocument();
  click("Run backtest and replay");
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
  expect(payload().input).toMatchObject({ prior_feedback: "review1", claim: "Slower growth" });
});
it("blocks opening an account or filing feedback when evidence changes", () => {
  show([{ ...trial, check: { error: "invalid_evidence", accounts: [], flags: [] } }]);
  expect(screen.getByRole("alert")).toHaveTextContent("A report could not be verified");
  expect(screen.queryByRole("button", { name: "Review original view" })).not.toBeInTheDocument();
});
