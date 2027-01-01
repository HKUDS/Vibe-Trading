import { ExtensionResult } from "../ResearchExtensions";
import { Ledger } from "../../portfolio/ReviewLedger";
import type { ProjectIdea } from "@/lib/api";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { Experiment } from "../Experiment";
import { HistoryAudit, ReviewResults } from "../ResearchResults";
import type { DocumentRow } from "../researchInputs";

it("makes prediction points editable without inventing feature values when training supplied none", async () => {
  await i18n.changeLanguage("en");
  const begin = vi.fn();
  const current = { revision: "note_x_r1", schema: "trained-model/v1", created_at: "2026-12-27",
    document: { input: { features: ["close", "volume"] }, result: { model: {}, rows: [] } } } as DocumentRow;
  render(<MemoryRouter><Experiment current={current} idea="i" begin={begin} select={vi.fn()} /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", { name: /Reload model/i }));
  expect(begin).toHaveBeenCalledWith("trainedModel", {
    revision: "note_x_r1", features: ["close", "volume"], predict: [{ at: "", values: [null, null] }],
  });
});

it("exposes both checks outside raw evidence", async () => {
  await i18n.changeLanguage("en");
  render(<HistoryAudit value={{ cutoff: { "target_positions.csv": { samples: 122, max_delta: 0 } },
    later_start: { "signal.csv": { samples: 202, first_change: { day: "2025-04-07", full: 1, changed: 0 } } } }} />);
  expect(screen.getByText(/n = 122/)).toBeVisible();
  expect(screen.getByText(/2025-04-07/, { selector: "strong" })).toBeVisible();
});

it("preserves a declared local excerpt on correction without a file link", async () => {
  await i18n.changeLanguage("en");
  const begin = vi.fn();
  const passage = { status: "final", revision: "s1", source_file: "/local/call.txt", reader_check: "provided_excerpt" };
  const current = { revision: "note_x_r1", schema: "call-stream/v1",
    document: { input: { event: "call" }, result: { history: [passage], rows: [passage] } } } as DocumentRow;
  render(<ExtensionResult current={current} history={[]} idea={{ instruments: ["MSFT.US"] } as ProjectIdea}
    begin={begin} select={vi.fn()} />);
  expect(screen.getByText("/local/call.txt").closest("a")).toBeNull();
  fireEvent.click(screen.getAllByRole("button")[0]);
  expect(begin).toHaveBeenCalledWith("stream", expect.objectContaining({
    passages: [expect.objectContaining({ source_file: "/local/call.txt", status: "correction", replaces: "s1" })],
  }));
});

it("distinguishes entry IDs from traded symbols and revoked allocations from active weights", async () => {
  await i18n.changeLanguage("en");
  render(<>
    <Ledger scope="flows" rows={[{entries:[{id:"wd"}],trades:[{id:"US:AAPL"}]}]} columns="entries trades" />
    <Ledger scope="sleeves" rows={[{unused:.5,reason:"revoked"}]} columns="unused reason" />
  </>);
  expect(screen.getByText("Cash flow ID wd")).toBeVisible();
  expect(screen.getByText(/US:AAPL/)).not.toHaveTextContent("Cash flow ID");
  expect(screen.getByText("50%")).toBeVisible();
  expect(screen.getByText("Target revoked")).toBeVisible();
});

it("keeps a mainland date distinct from a release instant and shows the normalized interval check", async () => {
  await i18n.changeLanguage("en");
  const comparison = { announcements: [{ identity: ["300750.SZ", "duration"], history: [{
    precision: "date", source: {available_date: "2025-03-15"}, stage: "final", value: 51, unit: "千元", currency: "CNY",
    comparison_range: {inside: true, minus_low: 1000, minus_high: -2000},
  }] }] };
  render(<ReviewResults value={{comparison}} />);
  expect(screen.getByText(/time unknown.*2025-03-15/)).toBeVisible();
  expect(screen.getByText(/Actual minus lower bound/)).toHaveTextContent(/1,000 CNY.*-2,000 CNY/);
});

it("reports missing roster inputs beside the daily selection even with truncated detail", async () => {
  await i18n.changeLanguage("en");
  const current = { revision: "note_x_r1", schema: "theme/v1", created_at: "2026-12-27",
    document: { input: {}, result: { history: [{ day: "2024-09-19", members: [] }],
      rows: [], count: 120, missing_by_day: { "2024-09-19": ["AAL.US", "BIO.US"] } } } } as DocumentRow;
  render(<MemoryRouter><Experiment current={current} idea="i" begin={vi.fn()} select={vi.fn()} /></MemoryRouter>);
  expect(screen.getByText("Securities with missing data")).toBeVisible();
  expect(screen.getByText("AAL.US · BIO.US")).toBeVisible();
});
