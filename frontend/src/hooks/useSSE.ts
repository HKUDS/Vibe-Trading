/**
 * SSE Hook — auto-reconnect + exponential backoff + LRU dedup + Last-Event-ID resume.
 */

import { useCallback, useEffect, useRef } from "react";
import { apiNetworkAvailable } from "@/lib/apiTransport";
import { getApiAuthKey, withAuthTicket } from "@/lib/apiAuth";

type EventHandler = (data: Record<string, unknown>) => void;
type Handlers = Record<string, EventHandler>;
/** A stream URL, or a function read on every (re)connect so it can carry a resume cursor. */
export type SSEUrl = string | (() => string);

export type SSEStatus = "disconnected" | "connected" | "reconnecting";

interface SSEConfig {
  initialRetryMs?: number;
  maxRetryMs?: number;
  backoffFactor?: number;
  dedupeCapacity?: number;
}

// The session EventBus sends a heartbeat after 30s without traffic.
// Allow another interval for timer jitter and mobile radio wake-up.
const STALE_STREAM_MS = 60_000;

const DEFAULTS: Required<SSEConfig> = {
  initialRetryMs: 1000,
  maxRetryMs: 30000,
  backoffFactor: 2,
  dedupeCapacity: 500,
};

export function useSSE(config?: SSEConfig) {
  const opts = { ...DEFAULTS, ...config };
  const sourceRef = useRef<EventSource | null>(null);
  const handlersRef = useRef<Handlers>({});
  const urlRef = useRef<SSEUrl>("");
  const closedRef = useRef(true);
  const retryCountRef = useRef(0);
  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastEventIdRef = useRef<string | null>(null);
  const statusRef = useRef<SSEStatus>("disconnected");
  const onStatusChangeRef = useRef<((s: SSEStatus) => void) | null>(null);
  const generationRef = useRef(0);
  const staleTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const suspended = useRef(false);
  const lastActivityRef = useRef(0);

  // LRU dedup set
  const seenIdsRef = useRef<Set<string>>(new Set());
  const seenOrderRef = useRef<string[]>([]);

  const trackEventId = useCallback((eventId: string): boolean => {
    if (!eventId) return false;
    const seen = seenIdsRef.current;
    const order = seenOrderRef.current;
    if (seen.has(eventId)) return true; // duplicate
    seen.add(eventId);
    order.push(eventId);
    if (order.length > opts.dedupeCapacity) {
      const oldest = order.shift()!;
      seen.delete(oldest);
    }
    return false;
  }, [opts.dedupeCapacity]);

  const setStatus = useCallback((s: SSEStatus) => {
    statusRef.current = s;
    onStatusChangeRef.current?.(s);
  }, []);

  const buildUrl = useCallback((baseUrl: string) => {
    const sep = baseUrl.includes("?") ? "&" : "?";
    if (lastEventIdRef.current) {
      return `${baseUrl}${sep}Last-Event-ID=${encodeURIComponent(lastEventIdRef.current)}`;
    }
    return baseUrl;
  }, []);

  const attach = useCallback((url: string, generation: number) => {
    if (closedRef.current || generation !== generationRef.current) return;

    const source = new EventSource(url);
    sourceRef.current = source;

    source.onopen = () => {
      if (generation !== generationRef.current || sourceRef.current !== source) {
        return;
      }
      lastActivityRef.current = Date.now();
      retryCountRef.current = 0;
      setStatus("connected");
    };

    // Only subscribe to event types the backend actually emits
    const knownTypes = [
      "item.started", "item.delta", "item.completed",
      "run.started", "run.completed", "run.failed", "run.cancelled",
      "run.usage", "run.waiting_user",
      "swarm.started", "swarm.event", "desk.started", "desk.finished",
      "background.started", "background.completed",
      "message.received", "sessions.changed", "session.created", "session.project", "project.attached",
      "goal.created", "goal.evidence", "goal.updated",
      "mandate.proposal", "mandate.committed", "scheduled_research.proposal", "live.halted", "live.resumed", "live.action",
      "heartbeat", "done",
    ];

    const handleRaw = (eventType: string, raw: MessageEvent) => {
      if (generation !== generationRef.current || sourceRef.current !== source) {
        return;
      }
      lastActivityRef.current = Date.now();
      if (raw.lastEventId) {
        lastEventIdRef.current = raw.lastEventId;
      }
      if (raw.lastEventId && trackEventId(raw.lastEventId)) return;

      let parsed: Record<string, unknown>;
      try {
        parsed = JSON.parse(raw.data);
      } catch {
        parsed = { raw: raw.data };
      }

      if (raw.lastEventId && eventType === "item.delta" && parsed?.kind === "run.usage") {
        parsed = { ...parsed, _sseEventId: raw.lastEventId };
      }
      const handler = handlersRef.current[eventType] ?? handlersRef.current["message"];
      handler?.(parsed);
    };

    for (const eventType of knownTypes) {
      source.addEventListener(eventType, (e) => handleRaw(eventType, e as MessageEvent));
    }

    source.onerror = () => {
      if (
        closedRef.current ||
        generation !== generationRef.current ||
        sourceRef.current !== source
      ) {
        return;
      }
      source.close();
      sourceRef.current = null;
      scheduleReconnect(generation);
    };
  }, [trackEventId, setStatus]);

  const cancelTimers = useCallback(() => {
    if (retryTimerRef.current !== null) clearTimeout(retryTimerRef.current);
    if (staleTimer.current !== null) clearTimeout(staleTimer.current);
    retryTimerRef.current = null;
    staleTimer.current = null;
  }, []);

  // Keep one deadline, even during high-frequency token streams. Recheck
  // the last observed heartbeat before replacing a silent connection.
  const watch = useCallback((generation: number) => {
    if (staleTimer.current !== null) clearTimeout(staleTimer.current);
    function check() {
      if (closedRef.current || generation !== generationRef.current) return;
      staleTimer.current = null;
      if (document.hidden || !apiNetworkAvailable()) return;
      const remaining = STALE_STREAM_MS - (Date.now() - lastActivityRef.current);
      if (remaining > 0 && remaining <= STALE_STREAM_MS) {
        staleTimer.current = setTimeout(check, remaining);
        return;
      }
      sourceRef.current?.close();
      sourceRef.current = null;
      setStatus("reconnecting");
      doConnect(++generationRef.current);
    }
    check();
  }, [setStatus]);

  const doConnect = useCallback((generation: number) => {
    if (closedRef.current || generation !== generationRef.current) return;

    suspended.current = !apiNetworkAvailable();
    if (suspended.current) {
      setStatus("reconnecting");
      return;
    }
    lastActivityRef.current = Date.now();
    watch(generation);
    const url = urlRef.current;
    const baseUrl = buildUrl(typeof url === "function" ? url() : url);

    // When an API key is stored we must first mint a single-use SSE ticket —
    // EventSource can't send an Authorization header. In loopback dev mode (no
    // key) the backend bypasses auth, so we connect synchronously and preserve
    // the original zero-round-trip behavior (and the synchronous test path).
    if (!getApiAuthKey()) {
      attach(baseUrl, generation);
      return;
    }
    withAuthTicket(baseUrl)
      .then((url) => attach(url, generation))
      .catch(() => {
        if (!closedRef.current && generation === generationRef.current) {
          scheduleReconnect(generation);
        }
      });
  }, [buildUrl, attach, watch, setStatus]);

  const scheduleReconnect = useCallback((generation: number) => {
    if (closedRef.current || generation !== generationRef.current) return;
    cancelTimers();
    suspended.current = document.hidden || !apiNetworkAvailable();
    if (suspended.current) {
      setStatus("reconnecting");
      return;
    }
    retryCountRef.current += 1;
    const delay = Math.min(
      opts.initialRetryMs * Math.pow(opts.backoffFactor, retryCountRef.current - 1),
      opts.maxRetryMs,
    );
    setStatus("reconnecting");
    handlersRef.current["reconnect"]?.({ attempt: retryCountRef.current, delayMs: delay });

    retryTimerRef.current = setTimeout(() => {
      retryTimerRef.current = null;
      if (generation === generationRef.current) {
        doConnect(generation);
      }
    }, delay);
  }, [opts.initialRetryMs, opts.backoffFactor, opts.maxRetryMs, setStatus, doConnect, cancelTimers]);

  const connect = useCallback((url: SSEUrl, handlers: Handlers) => {
    const generation = ++generationRef.current;
    closedRef.current = true;
    sourceRef.current?.close();
    cancelTimers();

    urlRef.current = url;
    handlersRef.current = handlers;
    closedRef.current = false;
    retryCountRef.current = 0;
    lastEventIdRef.current = null;
    seenIdsRef.current.clear();
    seenOrderRef.current.length = 0;

    doConnect(generation);
  }, [doConnect, cancelTimers]);

  const stop = useCallback(() => {
    generationRef.current += 1;
    closedRef.current = true;
    cancelTimers();
    sourceRef.current?.close();
    sourceRef.current = null;
  }, [cancelTimers]);

  const disconnect = useCallback(() => {
    stop();
    setStatus("disconnected");
  }, [stop, setStatus]);

  useEffect(() => {
    const park = () => {
      if (closedRef.current || suspended.current) return;
      suspended.current = true;
      generationRef.current += 1;
      cancelTimers();
      sourceRef.current?.close();
      sourceRef.current = null;
      setStatus("reconnecting");
    };
    const offline = () => { if (!apiNetworkAvailable()) park(); };
    const resume = () => {
      if (closedRef.current) return;
      if (!apiNetworkAvailable()) return park();
      if (document.hidden) {
        // Keep a working thread stream for completion events. Park retries
        // while hidden and pick up from the latest cursor on return.
        if (retryTimerRef.current !== null) park();
        else cancelTimers();
        return;
      }
      if (!suspended.current && retryTimerRef.current === null) {
        watch(generationRef.current);
        return;
      }
      cancelTimers();
      doConnect(++generationRef.current);
    };
    document.addEventListener("visibilitychange", resume);
    window.addEventListener("online", resume);
    window.addEventListener("offline", offline);
    window.addEventListener("pageshow", resume);
    return () => {
      document.removeEventListener("visibilitychange", resume);
      window.removeEventListener("online", resume);
      window.removeEventListener("offline", offline);
      window.removeEventListener("pageshow", resume);
      stop();
    };
  }, [doConnect, setStatus, cancelTimers, stop, watch]);

  const getStatus = useCallback(() => statusRef.current, []);

  const onStatusChange = useCallback((cb: (s: SSEStatus) => void) => {
    onStatusChangeRef.current = cb;
  }, []);

  return { connect, disconnect, getStatus, onStatusChange };
}
