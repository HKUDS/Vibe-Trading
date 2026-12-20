import { useLayoutEffect, useRef } from "react";

/** Track the intrinsic child, never the animated viewport, so resizing can't feed back. */
export function useContentHeight(expanded: boolean) {
  const content = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const child = content.current;
    const viewport = child?.parentElement;
    if (!child || !viewport) return;
    if (!expanded || typeof ResizeObserver === "undefined") {
      viewport.style.height = expanded ? "auto" : "0px";
      return;
    }
    const measure = () => { viewport.style.height = child.offsetHeight + "px"; };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(child, { box: "border-box" });
    return () => observer.disconnect();
  }, [expanded]);
  return content;
}
