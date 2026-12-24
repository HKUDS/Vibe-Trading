import { microphone } from "./newsSpeech";
import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api } from "@/lib/api";

// Decode in the browser so the server only sees bounded, mono PCM.
async function capture(signal: AbortSignal, ready: (stop: () => void) => void) {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  const chunks: Blob[] = [];
  try {
    signal.throwIfAborted();
    microphone(true);
    const recorder = new MediaRecorder(stream);
    await new Promise<void>((resolve, reject) => {
      const stop = () => { if (recorder.state === "recording") recorder.stop(); };
      recorder.ondataavailable = e => chunks.push(e.data);
      recorder.onerror = reject;
      recorder.start();
      const timer = window.setTimeout(stop, 10000);
      recorder.onstop = () => {
        clearTimeout(timer);
        signal.removeEventListener("abort", stop);
        resolve();
      };
      signal.addEventListener("abort", stop, { once: true });
      ready(stop);
    });
  } finally {
    stream.getTracks().forEach(track => track.stop());
    microphone(false);
  }
  signal.throwIfAborted();
  const context = new OfflineAudioContext(1, 1, 16000);
  const buffer = await context.decodeAudioData(await new Blob(chunks).arrayBuffer());
  return Int16Array.from(buffer.getChannelData(0), v => Math.round(Math.min(1, Math.max(-1, v)) * 32767)).buffer;
}

// Only one surface should have a live microphone in this tab.
let owner: AbortController | undefined;

export function useVoiceInput(onText: (text: string) => void, session = "", draft = "", locked = false) {
  const { i18n } = useTranslation();
  const [phase, setPhase] = useState<"idle" | "waiting" | "recording" | "failed">("idle");
  const pending = useRef<AbortController | undefined>(undefined);
  const stop = useRef<(() => void) | undefined>(undefined);
  const receive = useRef(onText);
  useLayoutEffect(() => { receive.current = onText; });
  useLayoutEffect(() => {
    setPhase("idle");
    return () => pending.current?.abort();
  }, [session, draft, locked]);

  function cancel() {
    pending.current?.abort();
    setPhase("idle");
  }

  async function toggle() {
    if (locked) return;
    if (stop.current) return stop.current();
    if (pending.current && !pending.current.signal.aborted) return;
    if (owner && !owner.signal.aborted) return setPhase("failed");
    const controller = new AbortController();
    const { signal } = controller;
    owner = pending.current = controller;
    signal.addEventListener("abort", () => { stop.current = undefined; }, { once: true });
    setPhase("waiting");
    try {
      const audio = await capture(signal, finish => {
        stop.current = finish;
        setPhase("recording");
      });
      signal.throwIfAborted();
      stop.current = undefined;
      setPhase("waiting");
      const { text } = await api.transcribeVoice(audio, i18n.language.split("-")[0], signal);
      if (signal.aborted) return;
      if (!text.trim()) throw Error();
      receive.current(text.trim());
      setPhase("idle");
    } catch {
      if (!signal.aborted) setPhase("failed");
    } finally {
      if (owner === controller) owner = undefined;
      if (pending.current === controller) {
        pending.current = undefined;
        stop.current = undefined;
      }
    }
  }
  return { toggle, cancel, recording: phase === "recording", busy: phase === "recording" || phase === "waiting", failed: phase === "failed" };
}
