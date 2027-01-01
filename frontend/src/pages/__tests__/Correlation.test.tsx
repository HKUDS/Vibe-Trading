import "@/tests/isolateAnalysisState";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { shannon } from "@/lib/shannon";
import type { CorrelationAnalysisResponse } from "@/lib/api";

vi.mock("@/lib/shannon", () => ({ shannon: { status: vi.fn() } }));
import { Correlation } from "../Correlation";

const apiMock = vi.hoisted(() => ({ getCorrelationAnalysis: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiMock }));
vi.mock("@/components/charts/CorrelationMatrix", () => ({
  CorrelationMatrix: ({ labels }: { labels: string[] }) => <div data-testid="correlation-result">{labels.join(",")}</div>,
}));
vi.mock("@/components/charts/ShannonPortfolio", () => ({ ShannonPortfolio: () => <div>Shannon diagnosis panel</div> }));
vi.mock("@/components/charts/RegimeTimeline", () => ({ RegimeTimeline: () => <div>timeline</div> }));

function response(label: string): CorrelationAnalysisResponse {
  return { correlation: { labels: [label], matrix: [[1]] }, regime: null, errors: {},
    coverage: { requested: [label], missing: [], observations: 30, first_date: "2026-01-01", last_date: "2026-02-12", diagnostics: {} } };
}
beforeEach(() => { vi.mocked(shannon.status).mockResolvedValue({configured: false}); apiMock.getCorrelationAnalysis.mockReset(); });

it("marks old results and rejects a late response after editing the query", async () => {
  apiMock.getCorrelationAnalysis.mockResolvedValueOnce(response("OLD"));
  let resolve!: (r: CorrelationAnalysisResponse) => void;
  apiMock.getCorrelationAnalysis.mockReturnValueOnce(new Promise((r) => { resolve = r; }));
  render(<Correlation />);
  fireEvent.click(screen.getByRole("button", { name: "Compute" }));
  expect(await screen.findByTestId("correlation-result")).toHaveTextContent("OLD");
  fireEvent.click(screen.getByRole("button", { name: "Compute" }));
  const signal = apiMock.getCorrelationAnalysis.mock.calls[1][4] as AbortSignal;
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "AAPL,SPY" } });
  expect(signal.aborted).toBe(true);
  expect(screen.getByText("Showing the previous parameters’ result", { exact: false })).toBeInTheDocument();
  await act(async () => resolve(response("STALE")));
  expect(screen.getByTestId("correlation-result")).toHaveTextContent("OLD");
});
it("retains a matrix when the regime cannot be calculated and restores it on return", async () => {
  apiMock.getCorrelationAnalysis.mockResolvedValue({ ...response("VALID"), errors: { regime: "Not enough overlapping observations" } });
  const page = render(<Correlation />);
  fireEvent.click(screen.getByRole("button", { name: "Compute" }));
  expect(await screen.findByTestId("correlation-result")).toHaveTextContent("VALID");
  expect(screen.getByRole("alert")).toHaveTextContent("Not enough overlapping observations");
  page.unmount(); render(<Correlation />);
  expect(screen.getByTestId("correlation-result")).toHaveTextContent("VALID");
  expect(apiMock.getCorrelationAnalysis).toHaveBeenCalledTimes(1);
});
it("rejects duplicate assets and accepts Chinese delimiters", () => {
  apiMock.getCorrelationAnalysis.mockResolvedValue(response("OK"));
  render(<Correlation />);
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "aapl，AAPL.US" } });
  expect(screen.getByRole("button", { name: "Compute" })).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "AAPL；SPY MSFT" } });
  fireEvent.click(screen.getByRole("button", { name: "Compute" }));
  expect(apiMock.getCorrelationAnalysis).toHaveBeenCalledWith("AAPL,SPY,MSFT", 90, "pearson", false, expect.any(AbortSignal));
});

it("keeps correlation as default and retains its result across diagnosis tab switches", async () => {
  vi.mocked(shannon.status).mockResolvedValue({configured: true});
  apiMock.getCorrelationAnalysis.mockResolvedValue(response("RETAINED"));
  render(<Correlation />);
  expect(screen.queryByText("Shannon diagnosis panel")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Compute" }));
  expect(await screen.findByTestId("correlation-result")).toHaveTextContent("RETAINED");
  fireEvent.click(screen.getByRole("tab", { name: "Portfolio diagnosis (Shannon)" }));
  expect(screen.getByText("Shannon diagnosis panel")).toBeVisible();
  expect(screen.getByTestId("correlation-result")).not.toBeVisible();
  fireEvent.click(screen.getByRole("tab", { name: "Correlation Matrix" }));
  expect(screen.getByTestId("correlation-result")).toBeVisible();
  expect(apiMock.getCorrelationAnalysis).toHaveBeenCalledTimes(1);
});

it("hides the diagnosis tab while the capability is unavailable", async () => {
  apiMock.getCorrelationAnalysis.mockResolvedValue(response("FREE"));
  render(<Correlation />);
  fireEvent.click(screen.getByRole("button", { name: "Compute" }));
  expect(await screen.findByTestId("correlation-result")).toHaveTextContent("FREE");
  expect(screen.queryByRole("tab", { name: /Shannon/ })).not.toBeInTheDocument();
});

it("ranks peers by absolute correlation, preserves signs and distinguishes zero from missing", async () => {
  apiMock.getCorrelationAnalysis.mockResolvedValueOnce({
    ...response("A"),
    correlation: { labels: ["A", "B", "C"], matrix: [[1, null, 0], [null, 1, -0.91], [0, -0.91, 1]] },
  });
  render(<Correlation />);
  fireEvent.click(screen.getByRole("button", { name: "Compute" }));
  expect(await screen.findByText("-0.9100", { selector: "strong" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Swap" }));
  fireEvent.click(screen.getByRole("button", { name: /A 0.0000/ }));
  expect(screen.getByText("0.0000", { selector: "strong" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "A" }));
  fireEvent.click(screen.getByRole("button", { name: /B —/ }));
  expect(screen.getByText("—", { selector: "strong" })).toBeVisible();
});

it("keeps request diagnostics private and allows recomputing", async () => {
  apiMock.getCorrelationAnalysis.mockRejectedValueOnce(new Error("/private/config"))
    .mockResolvedValueOnce(response("VALID"));
  render(<Correlation />);
  const compute = screen.getByRole("button", { name: "Compute" });
  fireEvent.click(compute);
  expect(await screen.findByRole("alert")).not.toHaveTextContent("/private/config");
  fireEvent.click(compute);
  expect(await screen.findByTestId("correlation-result")).toHaveTextContent("VALID");
  expect(screen.queryByRole("alert")).toBeNull();
});
