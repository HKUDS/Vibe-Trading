import { mountChart } from "../chart-lifecycle";

const chart = vi.hoisted(() => ({ init: vi.fn(), resize: vi.fn(), dispose: vi.fn() }));
vi.mock("@/lib/echarts", () => ({ echarts: { init: chart.init }, CHART_GROUP: "analysis", connectCharts: vi.fn() }));

it("coalesces container resize notifications and cancels pending work on disposal", () => {
  let resize = () => {};
  let draw: FrameRequestCallback | undefined;
  const observe = vi.fn();
  const disconnect = vi.fn();
  const cancel = vi.fn();
  vi.clearAllMocks();
  chart.init.mockReturnValue(chart);
  vi.stubGlobal("ResizeObserver", class {
    constructor(callback: ResizeObserverCallback) {
      resize = () => callback([], this as unknown as ResizeObserver);
    }
    observe = observe;
    disconnect = disconnect;
  });
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => { draw = callback; return 42; });
  vi.stubGlobal("cancelAnimationFrame", cancel);
  try {
    const node = document.createElement("div");
    const beforeResize = vi.fn(() => expect(chart.resize).not.toHaveBeenCalled());
    const mounted = mountChart(node, false, beforeResize);
    expect(observe).toHaveBeenCalledWith(node);
    resize();
    resize();
    expect(cancel).toHaveBeenCalledWith(42);
    expect(chart.resize).not.toHaveBeenCalled();
    expect(beforeResize).not.toHaveBeenCalled();
    draw?.(0);
    expect(chart.resize).toHaveBeenCalledTimes(1);
    expect(beforeResize).toHaveBeenCalledOnce();
    resize();
    mounted.dispose();
    expect(disconnect).toHaveBeenCalledOnce();
    expect(cancel).toHaveBeenCalledTimes(2);
    expect(chart.dispose).toHaveBeenCalledOnce();
  } finally {
    vi.unstubAllGlobals();
  }
});
