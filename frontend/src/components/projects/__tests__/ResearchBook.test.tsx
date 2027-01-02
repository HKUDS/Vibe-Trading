import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import type { ProjectIdea } from "@/lib/api";
import { PanelResult } from "../PanelTools";
import { ResearchBook } from "../ResearchBook";
import { draft, revise, schemas } from "../researchInputs";

const request = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ request, api: {}, paperApi: { list: async () => [] } }));
beforeAll(async () => {
  await i18n.changeLanguage("en");
});
beforeEach(() => request.mockReset());
const idea = {
  idea_id: "idea_1",
  project_id: "prj_1",
  kind: "hypothesis",
  instruments: ["DEMO"],
} as ProjectIdea;
const mount = (item = idea) =>
  render(
    <MemoryRouter>
      <ResearchBook idea={item} />
    </MemoryRouter>,
  );

it("separates eligible forward records from catch-up returns", async () => {
  request.mockResolvedValue({
    stages: [
      { stage: "shadow", source: "qualifies", total_return: 0.12 },
      { stage: "shadow", reason: "late_decision", source: "replayed", total_return: 9 },
    ],
  });
  mount({ ...idea, kind: "strategy" });
  expect((await screen.findAllByText("12%"))[0]).toBeInTheDocument();
  expect(screen.getByText(/replayed/)).toHaveTextContent(i18n.t("casebook.late_decision"));
  expect(screen.queryByText("900%")).toBeNull();
});
it("preserves source, opening and revision in the review draft", () => {
  const a = {
    schema: schemas.thesis,
    revision: "a",
    created_at: "",
    document: { input: { ...draft("thesis", idea, []), facts: ["f1"] } },
  };
  const b = {
    schema: schemas.review,
    revision: "b",
    created_at: "",
    document: { input: { case_ref: "a", observations: ["f2"] }, alignment: { opening: { revenue: 7 } } },
  };
  expect(revise(b, [a, b])).toMatchObject({
    facts: ["f1", "f2"],
    review_ref: "b",
    reason: "",
    opening: { revenue: 7 },
  });
});
it("requires explicit watch confirmation and preserves a refused draft", async () => {
  request
    .mockResolvedValueOnce({ documents: [] })
    .mockResolvedValueOnce({ rule: "Review", added: ["DEMO"], members: ["DEMO"], removed: [] })
    .mockRejectedValueOnce(new Error("Changed"));
  mount();
  await waitFor(() => expect(screen.getByRole("button", { name: i18n.t("casebook.add") })).toBeEnabled());
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "watch" } });
  fireEvent.change(await screen.findByLabelText(i18n.t("casebook.rule")), { target: { value: "Review" } });
  fireEvent.click(screen.getByRole("button", { name: i18n.t("casebook.preview") }));
  const button = await screen.findByRole("button", { name: i18n.t("projects.save") });
  expect(JSON.parse(request.mock.calls[1][1].body).confirm).toBe(false);
  fireEvent.click(button);
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(JSON.parse(request.mock.calls[2][1].body)).toMatchObject({
    confirm: true,
    input: { members: ["DEMO"] },
  });
});

it("opens an archived case and links a quote to its exact evidence revision", async () => {
  const { NoteResearch } = await import("../ResearchResults");
  render(
    <NoteResearch
      idea="idea_1"
      schema={schemas.thesis}
      text={JSON.stringify({
        input: {
          claim: "Pricing power",
          evidence_refs: [{ revision: "note_1_r2", locator: "A", quote: "Discounts" }],
        },
        valuation: { bridge: { A: 10, B: 12, C: 11, facts: 2, assumptions: -1, total: 1 } },
      })}
    />,
  );
  expect(screen.getByRole("link", { name: "A" })).toHaveAttribute("href", "?idea=idea_1&revision=note_1_r2");
  expect(screen.getByText("10 → 11")).toBeVisible();
  expect(screen.getByText(/Impact of revised assumptions/)).toHaveTextContent("-1");
});

it("shows the result before actions without exposing storage identifiers", async () => {
  request.mockResolvedValue({
    documents: [
      {
        schema: schemas.arms,
        revision: "note_internal_r1",
        created_at: "2025-01-05",
        document: {
          input: {},
          result: {
            summary: {
              single: { tasks: 12, correct: 12, answered: 12, seconds: 12, errors: 0, missed: 0, cny: 0.1 },
            },
            paired: Object.fromEntries(
              Array.from({ length: 12 }, (_, i) => [i, { single: { model: "sample", outcome: "pass" } }]),
            ),
          },
        },
      },
    ],
  });
  mount();
  expect(await screen.findByText(/answered all 12/)).toBeVisible();
  expect(screen.queryByText("note_internal_r1")).toBeNull();
});

it("shows entry limits, targets and unfilled orders without reading the raw ledger", async () => {
  request.mockResolvedValue({
    stages: [
      {
        stage: "shadow",
        source: "plan",
        trace: [
          {
            action: "unfilled",
            day: "2026-01-05",
            input_through: "2026-01-02",
            weights: { A: 0, B: 0.4 },
            conditions: { A: true, B: true },
            limits: { A: "entry_limit" },
            orders: [{ symbol: "B", side: "buy", qty: 10, filled: null }],
          },
        ],
      },
    ],
  });
  mount({ ...idea, kind: "strategy" });
  fireEvent.click(await screen.findByText(i18n.t("casebook.trail")));
  fireEvent.click(screen.getByText(/2026-01-05/, { selector: "summary" }));
  expect(screen.getByText(i18n.t("casebook.entry_limit"))).toBeVisible();
  expect(screen.getByText("40%")).toBeVisible();
  expect(screen.getByText("0 / 10")).toBeVisible();
});

it("does not select another idea's latest filing over the requested idea", async () => {
  request.mockResolvedValue({
    documents: [
      {
        idea_id: "other",
        revision: "note_unrelated",
        schema: schemas.facts,
        document: { subject: "Wrong issuer", facts: [] },
      },
      {
        idea_id: idea.idea_id,
        revision: "note_own",
        schema: schemas.facts,
        document: { subject: "Right issuer", facts: [] },
      },
    ],
  });
  mount();
  expect(await screen.findByText("Right issuer")).toBeVisible();
  expect(screen.queryByText(/Wrong issuer/)).toBeNull();
});

it("shows probabilities in percentage points and keeps decimal inputs for the API", async () => {
  const { default: Editor } = await import("../ResearchEditor");
  const change = vi.fn();
  render(<Editor name="" value={{ probability: 0.7, market: 0.55 }} history={[]} change={change} />);
  const input = screen.getByDisplayValue("70");
  expect(screen.getByDisplayValue("55")).toBeVisible();
  fireEvent.change(input, { target: { value: "68.5" } });
  expect(change).toHaveBeenCalledWith({ probability: 0.685, market: 0.55 });
});

it("edits the actual macro source column under the translated value label", async () => {
  const { default: Editor } = await import("../ResearchEditor");
  const change = vi.fn();
  render(
    <Editor
      name=""
      value={{ fields: { value: "level" }, rows: [{ level: 101 }] }}
      history={[]}
      change={change}
    />,
  );
  const input = screen.getByDisplayValue("101");
  expect(input).toHaveAccessibleName(i18n.t("casebook.value"));
  fireEvent.change(input, { target: { value: "103" } });
  expect(change).toHaveBeenCalledWith({ fields: { value: "level" }, rows: [{ level: 103 }] });
});

it("preserves user signals when pasting a sheet and rejects truncated rows", async () => {
  const { parseRows } = await import("../PriceRows");
  const keys = ["day", "symbol", "open", "high", "low", "close", "volume", "local:quality"];
  const row = ["2026-01-05", "MSFT", 10, 12, 9, 11, 1001, 0.35];
  expect(parseRows(keys.join("\t") + "\n" + row.join("\t"), keys)).toEqual([
    expect.objectContaining({ symbol: "MSFT", "local:quality": 0.35, volume: 1001 }),
  ]);
  expect(() => parseRows(row.slice(0, -1).join(","), keys)).toThrow();
  expect(() => parseRows([...row.slice(0, -1), "NaN"].join(","), keys)).toThrow();
});

it("opens the exact management sentence and previews evidence before committing", async () => {
  const doc = draft("guidance", idea, []);
  request.mockResolvedValue({
    documents: [
      {
        revision: "r1",
        schema: schemas.guidance,
        document: {
          input: doc,
          result: { rows: [{ index: 0, event: "Q1", revision: "v1", speaker: "CFO", quote: "EPS 4 to 5." }] },
        },
      },
    ],
  });
  mount();
  fireEvent.click(await screen.findByText(/Paragraph 1/, { selector: "summary" }));
  fireEvent.click(screen.getByText(i18n.t("casebook.askSelection"), { selector: "summary" }));
  expect(screen.getByText(/"reader_check": "provided_excerpt"/, { selector: "pre" })).toHaveTextContent(
    '"revision": "r1"',
  );
  expect(screen.getByText("EPS 4 to 5.").tagName).toBe("MARK");
  expect(screen.getByRole("link", { name: "Portfolio review" })).toHaveAttribute(
    "href",
    "/portfolio?idea=idea_1&revision=r1#review",
  );
  fireEvent.click(screen.getByRole("button", { name: "Evidence review" }));
  request.mockResolvedValueOnce({
    preview: { key: "p1", status: "pending_review", checks: [{ metric: "low", matched: true }] },
  });
  fireEvent.click(screen.getByRole("button", { name: i18n.t("casebook.preview") }));
  expect(await screen.findByText(/pending_review/)).toBeVisible();
  expect(JSON.parse(request.mock.calls.slice(-1)[0][1].body)).toMatchObject({
    schema: schemas.impact,
    confirm: false,
  });
});
it("allows reopening a sealed model and resuming the current search", async () => {
  request.mockResolvedValue({
    documents: [
      {
        revision: "r2",
        schema: schemas.factorSearch,
        document: {
          input: {},
          result: {
            status: "budget_exhausted",
            attempts: [{ round: 1, status: "measured" }],
            selected: { candidate: "alpha" },
          },
        },
      },
    ],
  });
  mount({ ...idea, kind: "strategy" });
  fireEvent.click(await screen.findByText("Continue search"));
  expect(screen.getByDisplayValue("r2")).toBeVisible();
  expect(screen.getByDisplayValue("2")).toBeVisible();
});

it("opens a Paper cooldown draft from the selected portfolio simulation without saving it", async () => {
  request.mockResolvedValue({ documents: [] });
  const state = {
    idea: idea.idea_id,
    simulation: { symbol: "DEMO.US", source: "Selected bars", quantity: 17 },
  };
  render(
    <MemoryRouter initialEntries={[{ pathname: "/projects/prj_1", state }]}>
      <ResearchBook idea={{ ...idea, kind: "strategy" }} />
    </MemoryRouter>,
  );
  expect(await screen.findByDisplayValue("Selected bars")).toBeVisible();
  expect(screen.getByDisplayValue("17")).toBeVisible();
  expect(request.mock.calls.every((c) => !c[1]?.method)).toBe(true);
});

it("transfers only the chosen evidence cell into an unsent draft", async () => {
  const rows = ["alpha", "beta"].map((question) => ({
    key: question,
    question,
    symbol: "DEMO.US",
    revision: "source_" + question,
    idea: "idea_1",
    answer: [question],
    evidence: [],
    status: "verified",
  }));
  request.mockResolvedValue({
    documents: [
      {
        schema: schemas.grid,
        idea_id: "idea_1",
        revision: "grid_r1",
        document: { input: {}, result: { rows } },
      },
    ],
  });
  mount();
  const box = (await screen.findAllByLabelText("Ask Agent about selection"))[0];
  fireEvent.change(box, { target: { value: "Why?" } });
  expect(box.parentElement?.querySelector("pre")?.textContent).toContain("source_alpha");
  expect(box.parentElement?.querySelector("pre")?.textContent).not.toContain("source_beta");
  expect(screen.getByText("Preview in Agent")).toHaveAttribute("href", "/agent");
  expect(request).toHaveBeenCalledTimes(1);
});

it.each([{ rule: "ruleA" }, { rule: ["ruleA", "ruleB"] }])(
  "links each saved rule from the portfolio review",
  ({ rule }) => {
    const select = vi.fn();
    const current = {
      schema: schemas.wrapup,
      revision: "wrapup",
      created_at: "2026-12-24",
      document: { input: {}, result: { rule, panel: "panel", paper: "paperPin" } },
    };
    render(<PanelResult current={current} history={[]} begin={vi.fn()} idea={idea} select={select} />);
    const refs = ["panel", "paperPin", ...[rule].flat()];
    for (const name of refs) fireEvent.click(screen.getByRole("button", { name }));
    expect(select.mock.calls.flat()).toEqual(refs);
  },
);

it("previews removal of the last idea member without requiring a Paper account", async () => {
  request.mockResolvedValueOnce({ documents: [] }).mockResolvedValueOnce({
    rule: "Review", account: "", added: [], members: [], removed: ["MSFT.US"],
  });
  mount({ ...idea, instruments: [] });
  await waitFor(() => expect(screen.getByRole("button", { name: i18n.t("casebook.add") })).toBeEnabled());
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "watch" } });
  fireEvent.change(await screen.findByLabelText(i18n.t("casebook.rule")), { target: { value: "Review" } });
  fireEvent.click(screen.getByRole("button", { name: i18n.t("casebook.preview") }));
  expect(await screen.findByText(/MSFT.US/)).toBeVisible();
  expect(JSON.parse(request.mock.calls[1][1].body).confirm).toBe(false);
  expect(screen.getByRole("button", {name: i18n.t("projects.save")})).toBeEnabled();
});

it("keeps documented trading halts separate from calendar closures", async () => {
  request.mockResolvedValue({
    documents: [
      {
        schema: schemas.coverage, revision: "note_halt_r1", created_at: "2024-10-11",
        document: {
          input: { symbol: "601211.SH", start: "2024-09-06", end: "2024-09-07" },
          result: {
            expected: ["2024-09-06"], closed: ["2024-09-07"], comparable: false,
            gaps: [{ day: "2024-09-06", reason: "halt", source: "2024-055" }],
          },
        },
      },
    ],
  });
  mount();
  expect(await screen.findByText(/2024-09-06 · Trading halt · 2024-055/)).toBeVisible();
  expect(screen.getByText(/Expected sessions · 1 · Incomplete window/)).toHaveTextContent("2024-09-07");
});

it("lets a factor reuse only its own saved market and member parts", async () => {
  const part = { schema: "panel-part/v1", revision: "note_prices_r1", idea_id: idea.idea_id,
    count: 60, start: "2024-09-16", end: "2024-09-27", kinds: ["bar"], symbols: ["AAL.US", "PLTR.US"] };
  request.mockResolvedValueOnce({ documents: [] })
    .mockResolvedValue({ documents: [part, { ...part, idea_id: "other", revision: "note_forbidden_r1" }] });
  mount({ ...idea, kind: "factor" });
  const choose = await screen.findByLabelText(i18n.t("projects.kind"));
  await waitFor(() => expect(choose).toBeEnabled());
  fireEvent.change(choose, { target: { value: "panel" } });
  const prices = await screen.findByRole("checkbox", { name: /AAL.US, PLTR.US/ });
  expect(screen.queryByText("note_forbidden_r1")).toBeNull();
  fireEvent.click(prices);
  expect(prices).toBeChecked();
});
