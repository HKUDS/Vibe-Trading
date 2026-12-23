import i18n from "@/i18n";
import { useRef } from "react";
import { act, render } from "@testing-library/react";
import { useChartLifecycle } from "../useChartLifecycle";
import { connectCharts } from "@/lib/echarts";

const chart = vi.hoisted(() => ({ init: vi.fn(), setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn(), dark: false, group: "" }));
vi.mock("@/lib/echarts", () => ({ echarts: { init: chart.init }, CHART_GROUP: "analysis", connectCharts: vi.fn() }));
vi.mock("@/lib/theme-store", () => ({ useThemeDark: () => chart.dark }));
function Plot({ visible, value, linked }: { visible: boolean; value: number; linked?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  useChartLifecycle(ref, () => ({ series: [{ data: [value] }] }), [visible, value], linked);
  return visible ? <div ref={ref} /> : null;
}
beforeEach(() => { vi.clearAllMocks(); chart.dark = false; chart.group = ""; chart.init.mockImplementation(() => chart); });
it("reuses a chart for data and theme edits, replaces removed series, and disposes it", () => {
  const page = render(<Plot visible value={1} />);
  page.rerender(<Plot visible value={2} />); chart.dark = true;
  page.rerender(<Plot visible value={3} />);
  expect(chart.init).toHaveBeenCalledTimes(1);
  expect(chart.setOption).toHaveBeenLastCalledWith({ series: [{ data: [3] }] }, { notMerge: true });
  page.rerender(<Plot visible={false} value={3} />);
  expect(chart.dispose).toHaveBeenCalledTimes(1);
  page.rerender(<Plot visible value={4} />); page.unmount();
  expect(chart.init).toHaveBeenCalledTimes(2); expect(chart.dispose).toHaveBeenCalledTimes(2);
});

it("keeps standalone charts independent and joins the shared group only when requested", () => {
  const page = render(<Plot visible value={1} linked={false} />);
  expect(chart.group).toBe("");
  expect(connectCharts).not.toHaveBeenCalled();
  page.rerender(<Plot visible value={1} linked />);
  expect(chart.dispose).toHaveBeenCalledTimes(1);
  expect(chart.group).toBe("analysis");
  expect(connectCharts).toHaveBeenCalledTimes(1);
});

it("refreshes translated chart options in the same instance", async () => {
  await i18n.changeLanguage("en");
  render(<Plot visible value={7} />);
  const calls = chart.setOption.mock.calls.length;
  await act(async () => i18n.changeLanguage("de"));
  expect(chart.init).toHaveBeenCalledOnce();
  expect(chart.setOption.mock.calls.length).toBeGreaterThan(calls);
  expect(chart.setOption).toHaveBeenLastCalledWith({ series: [{ data: [7] }] }, { notMerge: true });
  await act(async () => i18n.changeLanguage("en"));
});

it("responds to reduced motion without changing chart data or remounting", () => {
  const listeners = new Set<() => void>();
  const query = { matches: false, addEventListener: vi.fn((_event: string, callback: () => void) => listeners.add(callback)),
    removeEventListener: vi.fn((_event: string, callback: () => void) => listeners.delete(callback)) };
  const matchMedia = window.matchMedia;
  window.matchMedia = () => query as unknown as MediaQueryList;
  try {
    const page = render(<Plot visible value={8} />);
    act(() => { query.matches = true; listeners.forEach(callback => callback()); });
    expect(chart.setOption).toHaveBeenLastCalledWith({ series: [{ data: [8] }], animation: false, animationDuration: 0, animationDurationUpdate: 0 }, { notMerge: true });
    expect(chart.init).toHaveBeenCalledOnce();
    page.unmount();
    expect(listeners.size).toBe(0);
  } finally { window.matchMedia = matchMedia; }
});
