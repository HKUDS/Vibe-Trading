import { useSyncExternalStore } from "react";
import { safeGet, safeSet } from "./storage";

// Bar timestamps arrive from the backend as ISO-8601 strings. Daily bars are
// bare session dates ("2026-01-05") and are never converted: a session date
// is the exchange's day, not an instant. Intraday bars carry their UTC
// offset ("2026-01-05T09:30:00+08:00"), so the exact instant is known and can
// be shown on the viewer's own clock (the default) or on the exchange clock
// the backend wrote. A time without an offset (data saved before offsets
// were written) is shown as written, because its zone is unknown.

export type BarTimeMode = "local" | "exchange";

const STORAGE_KEY = "vibe-trading.barTimeMode";
const listeners = new Set<() => void>();

const OFFSET_TIME = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$/;

function readBarTimeMode(): BarTimeMode {
  return safeGet(STORAGE_KEY) === "exchange" ? "exchange" : "local";
}

// Keep the selected clock usable when a private WebView cannot persist it.
let mode = readBarTimeMode();

export function getBarTimeMode(): BarTimeMode {
  return mode;
}

function applyBarTimeMode(next: BarTimeMode) {
  mode = next;
  listeners.forEach((listener) => listener());
}

if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEY || event.key === null) applyBarTimeMode(readBarTimeMode());
  });
}

export function setBarTimeMode(mode: BarTimeMode): void {
  safeSet(STORAGE_KEY, mode);
  applyBarTimeMode(mode);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Current display mode; components re-render when it changes. */
export function useBarTimeMode(): BarTimeMode {
  return useSyncExternalStore(subscribe, getBarTimeMode, getBarTimeMode);
}

/** Epoch milliseconds of a timestamp carrying an offset, else null. */
export function barInstant(value: string): number | null {
  const match = OFFSET_TIME.exec(value.trim());
  if (!match) return null;
  const ms = Date.parse(value.trim().replace(" ", "T"));
  return Number.isNaN(ms) ? null : ms;
}

function offsetLabel(offset: string): string {
  if (offset === "Z" || /^[+-]00:?00$/.test(offset)) return "UTC";
  const sign = offset[0];
  const [hours, minutes] = offset.slice(1).replace(":", "").match(/.{2}/g) ?? ["00", "00"];
  const h = String(Number(hours));
  return minutes === "00" ? `UTC${sign}${h}` : `UTC${sign}${h}:${minutes}`;
}

/**
 * Text for a bar timestamp.
 *
 * In `local` mode an intraday time is shown in `timeZone` (the browser's own
 * zone when omitted) as "YYYY-MM-DD HH:mm". In `exchange` mode it keeps the
 * wall clock the backend wrote and names its offset ("09:30 UTC+8").
 * Session dates and times without an offset are returned unchanged.
 */
export function formatBarTime(value: string, mode: BarTimeMode, timeZone?: string): string {
  const text = (value ?? "").trim();
  const match = OFFSET_TIME.exec(text);
  if (!match) return text;
  const [, date, clock, offset] = match;
  if (mode === "exchange") return `${date} ${clock} ${offsetLabel(offset)}`;
  const ms = barInstant(text);
  if (ms === null) return text;
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(ms));
  const part = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${part("year")}-${part("month")}-${part("day")} ${part("hour")}:${part("minute")}`;
}

/**
 * Order two bar timestamps. Times with offsets compare as instants, so bars
 * written on different exchange clocks sort by when they happened; anything
 * else keeps the string order the engine's ISO-shaped labels already have.
 */
export function compareBarTimes(a: string, b: string): number {
  const left = barInstant(a);
  const right = barInstant(b);
  if (left !== null && right !== null) return left - right;
  return a.localeCompare(b);
}

/** Daily reports label sessions, even when a CSV serializes midnight with an offset. */
export function formatReportTime(value: string, mode: BarTimeMode, daily: boolean): string {
  const text = value.trim();
  return daily && /^\d{4}-\d{2}-\d{2}(?:[T ]|$)/.test(text) ? text.slice(0, 10) : formatBarTime(text, mode);
}
