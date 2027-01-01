import { request } from "@/lib/api";
import { useEffect, useRef } from "react";
import { getApiAuthKey } from "@/lib/apiAuth";

// Share an in-flight read, never a subscriber's abort signal. Only the public
// index overview gets a TTL. No holdings, queries or articles go to storage.
const reads = new Map<string, { controller: AbortController; users: number; task: Promise<unknown> }>();
let overview: { key: string; expires: number; value: unknown } | undefined;
let owner = "";
export function marketRead<T>(key: string, signal: AbortSignal, fetcher: (signal: AbortSignal) => Promise<T>,
  cache?: "overview" | "refresh", complete?: (value: T) => boolean): Promise<T> {
  if (signal.aborted) return Promise.reject(signal.reason);
  const auth = getApiAuthKey();
  if (owner !== auth) {
    owner = auth;
    overview = undefined;
    for (const read of reads.values()) read.controller.abort();
    reads.clear();
  }
  if (cache === "overview" && overview?.key === key && overview.expires > Date.now())
    return Promise.resolve(overview.value as T);
  if (cache) overview = undefined;
  let read = reads.get(key);
  if (!read) {
    const controller = new AbortController();
    const task = fetcher(controller.signal).then(value => {
      if (cache && !controller.signal.aborted && complete?.(value)) overview = { key, expires: Date.now() + 30000, value };
      return value;
    }).finally(() => { if (reads.get(key)?.controller === controller) reads.delete(key); });
    read = { controller, users: 0, task };
    reads.set(key, read);
  }
  const active = read;
  active.users++;
  const leave = () => {
    if (--active.users === 0 && reads.get(key) === active) {
      reads.delete(key);
      active.controller.abort();
    }
  };
  signal.addEventListener("abort", leave, { once: true });
  return active.task.then(value => {
    if (signal.aborted || active.controller.signal.aborted) throw new DOMException("Cancelled", "AbortError");
    return value as T;
  }).finally(() => signal.removeEventListener("abort", leave));
}

export function marketData<T>(path: string, signal: AbortSignal) {
  return marketRead(path, signal, shared => request<T>(path, { signal: shared }, 30000));
}

export type Article = { title: string; snippet?: string | null; source: string; published: string | null; url: string };
export function newsSymbol(language: string) {
  return language.startsWith("zh") ? "" : "SPY";
}

export async function readNews(symbol: string, signal: AbortSignal) {
  const path = "/api/market/news?symbol=" + encodeURIComponent(symbol);
  const data = await marketData<{ articles: Article[] }>(path, signal);
  return data.articles.filter(a => a.title && /^https?:\/\//i.test(a.url));
}

export function useMarketRefresh(enabled: boolean, update: () => void) {
  const latest = useRef(update);
  useEffect(() => { latest.current = update; });
  useEffect(() => {
    if (!enabled) return;
    let last = Date.now();
    let timer: number | undefined;
    const schedule = () => {
      window.clearTimeout(timer);
      if (document.hidden || !navigator.onLine) return;
      const now = Date.now();
      if (now - last >= 60000) {
        last = now;
        latest.current();
      }
      timer = window.setTimeout(schedule, Math.min(60000, 60000 - (now - last)));
    };
    schedule();
    document.addEventListener("visibilitychange", schedule);
    window.addEventListener("online", schedule);
    window.addEventListener("offline", schedule);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", schedule);
      window.removeEventListener("online", schedule);
      window.removeEventListener("offline", schedule);
    };
  }, [enabled]);
}
