/** Bound the full fetch and body read for both API calls and SSE ticket exchange. */
// Larger delays overflow the signed 32-bit timer range and can fire immediately.
const MAX_TIMER_DELAY_MS = 2_147_483_647;
const configuredTimeout = Number(import.meta.env.VITE_API_TIMEOUT_MS);
export const REQUEST_TIMEOUT_MS = Number.isFinite(configuredTimeout)
  && configuredTimeout > 0 && configuredTimeout <= MAX_TIMER_DELAY_MS
  ? configuredTimeout : 120_000;

export class RequestTimeoutError extends Error {}

export async function fetchWithTimeout<T>(
  path: string,
  options: RequestInit,
  read: (response: Response) => Promise<T>,
  timeoutMs = REQUEST_TIMEOUT_MS,
): Promise<T> {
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
