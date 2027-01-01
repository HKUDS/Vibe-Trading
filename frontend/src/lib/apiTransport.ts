/** Bound the full fetch and body read for both API calls and SSE ticket exchange. */
// Larger delays overflow the signed 32-bit timer range and can fire immediately.
const MAX_TIMER_DELAY_MS = 2_147_483_647;
const configuredTimeout = Number(import.meta.env.VITE_API_TIMEOUT_MS);
const validTimeout = Number.isFinite(configuredTimeout)
  && configuredTimeout > 0 && configuredTimeout <= MAX_TIMER_DELAY_MS
  ? configuredTimeout : undefined;
export const REQUEST_TIMEOUT_MS = validTimeout ?? 120_000;
// Historical Paper settlement runs the original strategy separately for each session.
// Keep a finite wait and honor the operator's explicit timeout. Never retry a POST.
export const REPLAY_TIMEOUT_MS = validTimeout ?? 30 * 60_000;

/** Network hints may suppress remote retries, never local Desktop or loopback reads. */
export function apiNetworkAvailable(): boolean {
  return navigator.onLine || !!window.vibeDesktop?.isDesktop
    || ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
}

export class RequestTimeoutError extends Error {}

export async function fetchWithTimeout<T>(
  path: string,
  options: RequestInit,
  read: (response: Response) => Promise<T>,
  timeoutMs = REQUEST_TIMEOUT_MS,
): Promise<T> {
  if (typeof window !== "undefined" && window.vibeDesktop?.whenReady && (!options.method || options.method === "GET")) {
    await window.vibeDesktop.whenReady();
  }
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  const abort = () => controller.abort(options.signal?.reason);
  if (options.signal?.aborted) abort();
  else options.signal?.addEventListener("abort", abort, { once: true });
  try {
    return await read(await fetch(path, { ...options, signal: controller.signal }));
  } catch (error) {
    if (timedOut) throw new RequestTimeoutError();
    throw error;
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", abort);
  }
}
