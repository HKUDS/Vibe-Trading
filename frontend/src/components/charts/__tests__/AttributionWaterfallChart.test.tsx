import { beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";
import * as realEcharts from "echarts/core";
import { BarChart } from "echarts/charts";
import { GridComponent, TooltipComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
import type { AttributionBrinson } from "@/lib/api";
import { AttributionWaterfallChart, buildWaterfallBars } from "../AttributionWaterfallChart";

vi.mock("@/lib/echarts", () => ({
  echarts: { init: vi.fn() },
  CHART_GROUP: "quant-charts",
  connectCharts: vi.fn(),
}));

import { echarts } from "@/lib/echarts";

realEcharts.use([BarChart, GridComponent, TooltipComponent, SVGRenderer]);

const HEIGHT = 300;
// Value labels are 10px text set 5px off the end of their bar.
const LABEL_ROOM_PX = 15;

interface BarLayout {
  y: number;
  height: number;
}

function brinson(benchmark: number, allocation: number, selection: number, interaction: number): AttributionBrinson {
  return {
    mode: "symbol",
    benchmark_return: benchmark,
    allocation,
    selection,
    interaction,
    portfolio_return: benchmark + allocation + selection + interaction,
    active_return: allocation + selection + interaction,
    sectors: [],
  };
}

/** Lay the component's option out with ECharts itself and read back what it draws. */
function drawWaterfall(input: AttributionBrinson) {
  const setOption = vi.fn();
  vi.mocked(echarts.init).mockReturnValue(
    { setOption, resize: vi.fn(), dispose: vi.fn(), group: "" } as unknown as ReturnType<typeof echarts.init>,
  );
  render(<AttributionWaterfallChart brinson={input} height={HEIGHT} />);
  const option = setOption.mock.calls[setOption.mock.calls.length - 1][0];

  const chart = realEcharts.init(null, null, { renderer: "svg", ssr: true, width: 600, height: HEIGHT });
  chart.setOption({ ...option, animation: false });
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const model = (chart as any).getModel();
  const data = model.getSeriesByIndex(1).getData();
  const toPercent = (pixel: number) => chart.convertFromPixel({ yAxisIndex: 0 }, pixel) as unknown as number;
  const drawn = buildWaterfallBars(input).map((_, index) => {
    const { y, height } = data.getItemLayout(index) as BarLayout;
    const ends = [toPercent(y), toPercent(y + height)];
    return { low: Math.min(...ends), high: Math.max(...ends), bottomPx: Math.max(y, y + height) };
  });
  const grid = model.getComponent("grid").coordinateSystem.getRect() as BarLayout;
  chart.dispose();
  return { drawn, gridBottomPx: grid.y + grid.height };
}

function expectBarsSpanTheirLevels(input: AttributionBrinson) {
  const { drawn } = drawWaterfall(input);
  buildWaterfallBars(input).forEach((bar, index) => {
    const from = bar.base * 100;
    const to = (bar.base + bar.value) * 100;
    expect(drawn[index].low).toBeCloseTo(Math.min(from, to), 6);
    expect(drawn[index].high).toBeCloseTo(Math.max(from, to), 6);
  });
}

describe("AttributionWaterfallChart", () => {
  beforeEach(() => {
    vi.mocked(echarts.init).mockReset();
    // jsdom has no canvas, so ECharts estimates text widths; bar heights do not depend on them.
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  });

  it("draws each bar between the running level it starts from and the one it ends at", () => {
    expectBarsSpanTheirLevels(brinson(0.08, 0.02, -0.01, 0.005));
  });

  it("draws a negative benchmark and portfolio below zero", () => {
    // Benchmark -18% must hang from 0 down to -18, not stand from 0 up to +18.
    expectBarsSpanTheirLevels(brinson(-0.18, 0.04, 0.06, -0.01));
  });

  it("keeps an effect that crosses zero on its running level", () => {
    // Allocation takes the level from +2% to -3%; selection brings it back to +4%.
    expectBarsSpanTheirLevels(brinson(0.02, -0.05, 0.07, -0.01));
  });

  it("leaves room under the lowest bar for its value label", () => {
    const { drawn, gridBottomPx } = drawWaterfall(brinson(-0.18, 0.04, 0.06, -0.01));
    const lowestBarPx = Math.max(...drawn.map((bar) => bar.bottomPx));
    expect(gridBottomPx - lowestBarPx).toBeGreaterThanOrEqual(LABEL_ROOM_PX);
  });
});
