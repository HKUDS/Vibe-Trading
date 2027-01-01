import { useLayoutEffect, useState, type RefObject } from "react";

/** Retain only the visual layer until its exit transitions finish. */
export function useOverlayPresence(open: boolean, layer: RefObject<HTMLElement | null>) {
  const [mounted, setMounted] = useState(open);
  useLayoutEffect(() => {
    if (open) {
      setMounted(true);
      return;
    }
    const transitions = layer.current?.getAnimations?.().filter(a => "transitionProperty" in a);
    if (!transitions?.length) {
      setMounted(false);
      return;
    }
    let cancelled = false;
    void Promise.allSettled(transitions.map(a => a.finished)).then(() => {
      if (!cancelled) setMounted(false);
    });
    return () => { cancelled = true; };
  }, [open, layer]);
  return open || mounted;
}
