import { echarts, CHART_GROUP, connectCharts } from "@/lib/echarts";

/** Mount a chart with container resize tracking and explicit linked-axis participation. */
export function mountChart(node: HTMLDivElement, linked = false, onResize?: () => void) {
  const chart = echarts.init(node);
  if (linked) {
    chart.group = CHART_GROUP;
    connectCharts();
  }
  let frame: number | null = null;
  const observer = new ResizeObserver(() => {
    if (frame !== null) cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      frame = null;
      onResize?.();
      chart.resize();
    });
  });
  observer.observe(node);
  return {
    chart,
    dispose() {
      observer.disconnect();
      if (frame !== null) cancelAnimationFrame(frame);
      chart.dispose();
    },
  };
}
