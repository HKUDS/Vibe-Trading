import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { RefObject } from "react";
import type { EChartsCoreOption } from "echarts/core";
import { mountChart } from "@/lib/chart-lifecycle";
import { useThemeDark } from "@/lib/theme-store";

/** Observe the viewer's motion preference inside the mounted chart. */
export function useReducedChartMotion() {
  const [reduced, setReduced] = useState(() => typeof window !== "undefined" &&
    typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const query = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReduced(query.matches);
    sync();
    query.addEventListener?.("change", sync);
    return () => query.removeEventListener?.("change", sync);
  }, []);
  return reduced;
}

/**
 * Shared ECharts lifecycle: init on mount, rebuild the option whenever `deps`
 * (or the dark theme) change, keep the canvas sized with a ResizeObserver +
 * requestAnimationFrame, and dispose on teardown. Instances join CHART_GROUP
 * so axis pointers stay connected across the charts rendered together. Pass
 * linked=false for independent charts, such as simulation distributions.
 *
 * `deps` are the data props the built option depends on; `buildOption` itself
 * is re-evaluated from the current closure on every effect run, so callers pass
 * the same dependency list they would have given the inline effect (minus the
 * theme subscription this hook already provides).
 */
export function useChartLifecycle(
  ref: RefObject<HTMLDivElement | null>,
  buildOption: () => EChartsCoreOption,
  deps: readonly unknown[],
  linked = true,
): void {
  const { t: translate } = useTranslation();
  const reducedMotion = useReducedChartMotion();
  const dark = useThemeDark();
  const resource = useRef<(ReturnType<typeof mountChart> & { node: HTMLDivElement; linked: boolean }) | null>(null);
  const dispose = () => {
    const current = resource.current;
    if (!current) return;
    current.dispose();
    resource.current = null;
  };
  useEffect(() => dispose, []);
  useEffect(() => {
    if (resource.current && (resource.current.node !== ref.current || resource.current.linked !== linked)) dispose();
    if (!ref.current) return;
    if (!resource.current) {
      resource.current = { node: ref.current, linked, ...mountChart(ref.current, linked) };
    }
    // Replace options so removed legs/series cannot survive a parameter edit.
    const option = buildOption();
    resource.current.chart.setOption(reducedMotion ? {
      ...option, animation: false, animationDuration: 0, animationDurationUpdate: 0,
    } : option, { notMerge: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, dark, linked, translate, reducedMotion]);
}
