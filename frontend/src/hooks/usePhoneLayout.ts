import { desktopLayout } from "@/lib/desktopLayout";
import { useSyncExternalStore } from "react";

const PHONE_QUERY = "(max-width: 767px), (pointer: coarse) and (max-height: 500px) and (max-width: 960px)";

function subscribe(onChange: () => void) {
  const media = window.matchMedia?.(PHONE_QUERY);
  if (!media) return () => {};
  media.addEventListener("change", onChange);
  return () => media.removeEventListener("change", onChange);
}

function getSnapshot() {
  return !desktopLayout() && !!window.matchMedia?.(PHONE_QUERY).matches;
}

export function usePhoneLayout() {
  return useSyncExternalStore(subscribe, getSnapshot, () => false);
}
