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
