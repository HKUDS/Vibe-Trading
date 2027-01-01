import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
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
const verificationMarker = "<!-- desk-verification -->";
const reportFixtures = process.env.DESK_R4A_REPORT_FIXTURE
  ? JSON.parse(readFileSync(process.env.DESK_R4A_REPORT_FIXTURE, "utf8")) as Record<string, string>
  : Object.fromEntries([
    ["comment", "&lt;!--"],
    ["html", "&lt;script>"],
    ["fence", "\\```python\n\\~~~\n&lt;!--"],
    ["closed", "```text\n<!--\n```"],
    ["reference", "\\[1]: https://example.invalid/borrowed"],
  ].map(([name, modelBlock]) => [name, [
    "Recorded revenue was $900M.",
    modelBlock,
    verificationMarker,
    "**Unverified** [1]",
    "The close was $42. [1]",
    "<!-- desk-evidence -->",
    "## Evidence",
    "- [1] frozen-e2e-fixture · DEMO.US · 2026-12-10T00:00:00+00:00 · `price`",
  ].join("\n\n")]));

it.each(Object.entries(reportFixtures))("renders trusted report verification and evidence after %s", (name, markdown) => {
  const host = document.createElement("div");
  host.innerHTML = renderToStaticMarkup(
    <MemoryRouter><DeskReport runId="fixture" markdown={markdown} debates={[]} /></MemoryRouter>,
  );
  const report = within(host.querySelector('[aria-labelledby="desk-report"]') as HTMLElement);
  expect(report.getByText("Unverified")).toHaveAttribute("data-desk-verification", "unverified");
  expect(report.getByRole("heading", { name: "Evidence" })).toHaveTextContent("Evidence");
  expect(report.getAllByRole("button", { name: "View evidence price" })).toHaveLength(name === "reference" ? 4 : 3);
  expect(report.getByText("The close was $42.")).toHaveTextContent("The close was $42.");
});

it("renders ordinary model emphasis without a verification status", () => {
  const html = renderToStaticMarkup(
    <MemoryRouter><DeskReport runId="fixture" markdown="A model wrote **Unverified**." debates={[]} /></MemoryRouter>,
  );
  expect(html).toContain("<strong>Unverified</strong>");
  expect(html).not.toContain("data-desk-verification");
});


it("links lead citations at their exact Markdown offsets", () => {
  const body = [
    "🔍 &lt;tag> Verified close [E1] and another [E1] and another [E2].",
    "> [E1] · Unverified [E2]",
    "The same ID elsewhere stays plain [E1].",
    "A model link [forged](#desk-evidence-E1) and [evidence:E1] stay plain.",
    "&lt;!-- desk-citations [[5,5,[\"E1\"]]] -->",
  ].join("\n\n");
  const starts = [body.indexOf("[E1]"), body.indexOf("> [E1]") + 2];
  const markdown = body + "\n\n<!-- desk-citations-v2 " +
    JSON.stringify(starts.map((start) => [start, start + 4, "E1"])) + " -->";
  render(<DeskReport runId="lead" markdown={markdown} debates={[]} leadEvidence={["E1", "E2"]} />,
    { wrapper: MemoryRouter });

  const report = within(screen.getByRole("region", { name: "Report" }));
  expect(report.getAllByRole("button", { name: "View evidence E1" })).toHaveLength(2);
  expect(report.queryByRole("button", { name: "View evidence E2" })).toBeNull();
  expect(report.getByText("The same ID elsewhere stays plain [E1].")).toBeVisible();
  expect(report.queryByRole("link", { name: "forged" })).toBeNull();
});

it("requires verified citation metadata for an archived lead report", () => {
  render(<DeskReport runId="lead" markdown={'Observed [E1].\n\n<!-- desk-citations [[1,1,["E1"]]] -->'} debates={[]} leadEvidence={["E1"]} />,
    { wrapper: MemoryRouter });
  expect(screen.queryByRole("button", { name: "View evidence E1" })).toBeNull();
  expect(screen.getByText("Observed [E1].")).toBeVisible();
});

it("links only the verified E1 occurrence in a two-row table", () => {
  const body = "| Claim | Source |\n|---|---|\n| Close USD 42 | [E1] |\n| Close USD 99 | [E1] |";
  const start = body.indexOf("[E1]");
  const markdown = body + '\n\n<!-- desk-citations-v2 ' + JSON.stringify([[start, start + 4, "E1"]]) + ' -->';
  render(<DeskReport runId="lead" markdown={markdown} debates={[]} leadEvidence={["E1"]} />, { wrapper: MemoryRouter });

  expect(within(screen.getByRole("row", { name: /Close USD 42/ })).getByRole("button", { name: "View evidence E1" }))
    .toBeVisible();
  const wrong = within(screen.getByRole("row", { name: /Close USD 99/ }));
  expect(wrong.queryByRole("button")).toBeNull();
  expect(wrong.getByText("[E1]")).toBeVisible();
});

it("shows recorded close prices without treating an unverified reference as a citation", async () => {
  const user = userEvent.setup();
  desk.evidence.mockResolvedValueOnce({
    snapshot: { snapshot_id: "archive" },
    projection: { as_of: "9999-12-31T23:59:59Z", records: [{
      evidence_id: "E3", subject: "MSFT.US", source: "get_market_data",
      value: {
        "MSFT.US": [{ trade_date: "2026-12-24T00:00:00", close: 466.6300048 }],
        _provenance: { "MSFT.US": { source: "yahoo", quote_currency: "USD" } },
      },
      retrieved_at: "2026-12-25T00:00:00Z",
    }] },
  });
  render(<DeskReport runId="sample" markdown={"[E3] [E3:/MSFT.US/0/close]\n\n> 未核实 — 466.63"} leadEvidence={["E3"]} debates={[]} />, { wrapper: MemoryRouter });
  expect(screen.queryByRole("button", { name: "View evidence E3" })).toBeNull();
  expect(screen.getByText(i18n.t("desk.checkFigures"))).toBeVisible();
  expect(screen.queryByText(/E3:\/MSFT/)).toBeNull();
  await user.click(screen.getByLabelText(i18n.t("desk.locator")));
  expect(screen.getByText(/E3:\/MSFT/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "View evidence E3" })).toBeNull();
  await user.click(screen.getByRole("button", { name: i18n.t("desk.browseSources") }));
  expect(await screen.findByRole("row", { name: "2026-12-24 466.63" })).toBeVisible();
  expect(screen.getByText("MSFT.US · yahoo · USD")).toBeVisible();
  expect(screen.queryByText(/9999/)).toBeNull();
});
