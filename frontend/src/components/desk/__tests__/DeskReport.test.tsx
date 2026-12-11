import { MemoryRouter } from "react-router";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18n from "@/i18n";
import { DeskReport } from "../DeskReport";
import type { DeskDebate } from "../types";

const desk = vi.hoisted(() => ({ evidence: vi.fn(), download: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: { desk } }));

beforeEach(async () => {
  await i18n.changeLanguage("en");
  desk.evidence.mockReset().mockResolvedValue({
    snapshot: { snapshot_id: "snapshot-1", version: 1, evidence_ids: ["price"] },
    projection: { as_of: "2026-01-01T00:00:00Z", records: [{
      evidence_id: "price", field: "close", subject: "DEMO", source: "Frozen data",
      locator: "fixture", value: 42, retrieved_at: "2026-01-01T00:00:00Z",
    }] },
  });
  desk.download.mockReset().mockResolvedValue(undefined);
});

it("opens report evidence, pins debate citations to their round, and downloads the Markdown", async () => {
  const user = userEvent.setup();
  const debate: DeskDebate = { node_id: "debate", unresolved: [], rounds: [{
    number: 1, snapshot_id: "snapshot-1",
    claims: [{ claim_id: "claim", side: "bull", text: "Demand improved", evidence_ids: ["price"], reversal_condition: "Demand weakens" }],
    rebuttals: [{ target_claim_id: "claim", side: "bear", stance: "challenge", text: "Volume fell", evidence_ids: [] }],
  }] };
  render(<DeskReport runId="demo" markdown={"**Closing price was 42.** [evidence:price]"} debates={[debate]} />, { wrapper: MemoryRouter });

  await user.click(within(screen.getByRole("region", { name: "Report" })).getByRole("button", { name: "View evidence price" }));
  expect(await screen.findByText("Frozen data")).toBeInTheDocument();
  expect(desk.evidence).toHaveBeenLastCalledWith("demo", undefined, undefined);
  await user.click(screen.getByRole("button", { name: "View debate responses citing this evidence" }));
  expect(screen.getByText("Volume fell")).toBeVisible();
  await user.click(within(screen.getByRole("region", { name: "Debate rounds" })).getByRole("button", { name: "View evidence price" }));
  expect(desk.evidence).toHaveBeenLastCalledWith("demo", "debate", "snapshot-1");
  await user.click(screen.getByRole("button", { name: "Download Markdown" }));
  expect(desk.download).toHaveBeenCalledWith("demo");
});

it.each(["## 证据", "<!-- desk-evidence -->\n\n## Evidence", "<!-- desk-evidence -->\n\n## 证据"])(
  "opens numbered citations using the report's evidence list (%s)", async (footerHeading) => {
    const user = userEvent.setup();
    const markdown = [
      "Closing price was 42. [2]",
      "Second claim from the same source. [2]",
      "Unmapped brackets stay in the prose. [99]",
      footerHeading + "\n\n- [1] fundamentals · DEMO · 2026-01-01 · `fundamentals`\n" +
        "- [2] get_market_data · DEMO · 2026-01-01 · `price`",
    ].join("\n\n");
    render(<DeskReport runId="demo" markdown={markdown} debates={[]} />, { wrapper: MemoryRouter });

    const report = within(screen.getByRole("region", { name: "Report" }));
    const numbers = report.getAllByRole("button", { name: "View evidence price" });
    expect(numbers.map((button) => button.textContent)).toEqual(["[2]", "[2]", "[2]"]);
    expect(report.getByText("Unmapped brackets stay in the prose. [99]")).toBeInTheDocument();
    await user.click(numbers[0]);
    expect(await screen.findByText("Frozen data")).toBeInTheDocument();
    expect(desk.evidence).toHaveBeenLastCalledWith("demo", undefined, undefined);
  },
);
