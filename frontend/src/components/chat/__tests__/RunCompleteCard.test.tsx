import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { RunCompleteCard } from "../RunCompleteCard";
import { makeMessage } from "@/tests/helpers/factories";

const apiMock = vi.hoisted(() => ({
  getRunPreview: vi.fn(),
  getRunPine: vi.fn(),
}));

vi.mock("@/lib/api", () => ({ api: apiMock }));

describe("RunCompleteCard", () => {
  beforeEach(() => {
    apiMock.getRunPreview.mockResolvedValue({ metrics: null, equity_curve: [], report_worthy: true });
    apiMock.getRunPine.mockResolvedValue({ exists: false, content: null });
  });

  it("defers twenty curves and shares the request for visible duplicates", async () => {
    const observers: IntersectionObserverCallback[] = [];
    vi.stubGlobal("IntersectionObserver", class {
      constructor(cb: IntersectionObserverCallback) { observers.push(cb); }
      observe() {}
      disconnect() {}
    });
    try {
      apiMock.getRunPreview.mockClear();
      render(<MemoryRouter>{Array.from({ length: 20 }, (_, index) => (
        <RunCompleteCard key={index} msg={makeMessage({ type: "run_complete", runId: "run-" + Math.floor(index / 2) })} />
      ))}</MemoryRouter>);
      expect(apiMock.getRunPreview).not.toHaveBeenCalled();
      await act(async () => {
        for (const callback of observers.slice(0, 2)) {
          callback([{ isIntersecting: true } as IntersectionObserverEntry], {} as IntersectionObserver);
        }
      });
      expect(apiMock.getRunPreview).toHaveBeenCalledExactlyOnceWith("run-0");
    } finally { vi.unstubAllGlobals(); }
  });

  it("opens every completed backtest in the research dashboard view", () => {
    render(
      <MemoryRouter>
        <RunCompleteCard msg={makeMessage({ type: "run_complete", runId: "strategy-run" })} />
      </MemoryRouter>,
    );

    expect(screen.getByRole("link", { name: /Full Report/i }))
      .toHaveAttribute("href", "/runs/strategy-run?view=dashboard");
  });

  it("resets the preview and Pine script when the run changes", async () => {
    apiMock.getRunPreview.mockResolvedValueOnce({ equity_curve: [], pine_exists: true });
    const card = (runId: string) => (
      <MemoryRouter><RunCompleteCard msg={makeMessage({ type: "run_complete", runId })} /></MemoryRouter>
    );
    const { rerender } = render(card("first"));
    expect(await screen.findByRole("button", { name: "Pine Script" })).toBeVisible();
    rerender(card("second"));
    expect(screen.queryByRole("button", { name: "Pine Script" })).toBeNull();
    expect(apiMock.getRunPreview).toHaveBeenLastCalledWith("second");
  });

  it("does not render a dashboard link without a run id", () => {
    render(
      <MemoryRouter>
        <RunCompleteCard msg={makeMessage({ type: "run_complete" })} />
      </MemoryRouter>,
    );

    expect(screen.queryByRole("link", { name: /Full Report/i })).not.toBeInTheDocument();
  });
});
