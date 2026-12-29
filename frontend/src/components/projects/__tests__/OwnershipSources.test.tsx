import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { Experiment } from "../Experiment";
import type { DocumentRow } from "../researchInputs";

it("links the filing once and keeps unverified sources as text", async () => {
  await i18n.changeLanguage("en");
  const source = "https://www.sec.gov/Archives/edgar/data/320193/000114036126049485/";
  const current = {
    revision: "note_form4_r1", schema: "ownership/v1", created_at: "2026-12-23",
    document: { input: { instrument: "AAPL.US" }, result: { rows: [
      { accession: "0001140361-26-049485", source, quantity: 2480 },
      { accession: "0001140361-26-049485", source, quantity: 200 },
      { accession: "foreign", source: "https://www.sec.gov.evil.test/Archives/edgar/data/320193/000114036126049485/" },
      { accession: "unsafe", source: "javascript:alert(1)" },
    ] } },
  } as DocumentRow;
  render(<MemoryRouter><Experiment current={current} idea="idea_1" begin={vi.fn()} select={vi.fn()} /></MemoryRouter>);
  const links = screen.getAllByRole("link").filter((link) => link.getAttribute("target") === "_blank");
  expect(links).toHaveLength(1);
  expect(links[0]).toHaveAttribute("href", source);
  expect(links[0]).toHaveAttribute("rel", "noopener noreferrer");
  expect(screen.getByText("2,480")).toBeInTheDocument();
});

it("keeps a date-only collected news draft and its original source available", async () => {
  await i18n.changeLanguage("en");
  const source = "https://www.apple.com/newsroom/2026/12/example/";
  const current = {revision:"note_news_r1",schema:"news-editions/v1",created_at:"2026-12-26",
    document:{input:{instrument:"AAPL.US",source:"Apple Newsroom 官方原文 " + source},result:{status:"incomplete",editions:[{version:"collected",status:"observed",published:null,published_date:"2026-12-17",received:"2026-12-26T19:12:00Z",excerpt:"Original collected draft."}],gaps:[{version:"collected",reason:"unknown_publication_time",published_date:"2026-12-17"}],rows:[]}}} as DocumentRow;
  render(<MemoryRouter><Experiment current={current} idea="idea_1" begin={vi.fn()} select={vi.fn()} /></MemoryRouter>);
  expect(screen.getByRole("link",{name:/Source/})).toHaveAttribute("href",source);
  expect(screen.getByText("Collected version")).toBeInTheDocument();
  expect(screen.getByText("Original collected draft.")).toBeInTheDocument();
  expect(screen.getAllByText("2026-12-17")).toHaveLength(2);
  expect(screen.queryByText(/2026-12-17T00:00/)).not.toBeInTheDocument();
});
