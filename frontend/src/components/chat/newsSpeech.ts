import { create } from "zustand";
import { toast } from "sonner";
import i18n from "@/i18n";
import { safeGet, safeSet } from "@/lib/storage";
import { readNews, type Article } from "./marketReads";

export const rates = [0.75, 1, 1.25, 1.5, 2];
const savedRate = Number(safeGet("news-rate"));
const idle = { queue: [] as Article[], index: 0, live: false, paused: false, symbol: "", feed: undefined as Article[] | undefined, failed: false };
export const useSpeech = create(() => ({
  ...idle, mic: false, rate: rates.includes(savedRate) ? savedRate : 1,
  summary: safeGet("news-summary") === "true", background: safeGet("news-background") !== "false",
}));
const { getState: get, setState: set } = useSpeech;

export function preference<K extends "rate" | "summary" | "background">(key: K, value: ReturnType<typeof get>[K]) {
  safeSet("news-" + key, String(value));
  set({ [key]: value });
}

let utterance: SpeechSynthesisUtterance | undefined;
let read: AbortController | undefined;
let waiting: ReturnType<typeof setTimeout> | undefined;
let latest = 0;
const seen = new Set<string>();

function cancel() {
  clearTimeout(waiting);
  waiting = undefined;
  if (!utterance) return;
  utterance = undefined;
  window.speechSynthesis.cancel();
  if (window.speechSynthesis.paused) window.speechSynthesis.resume();
}

export function stopNews() {
  read?.abort();
  read = undefined;
  cancel();
  seen.clear();
  latest = 0;
  set(idle);
}

function unavailable() {
  stopNews();
  toast.error(i18n.t("home.noLocalVoice"));
}

function play(retries = 12) {
  const { queue, index, live, paused, mic, rate, summary, symbol } = get();
  if (paused || mic || utterance || waiting) return;
  const story = queue[index];
  if (!story) {
    if (!live) stopNews();
    return;
  }
  const lang = symbol ? "en-US" : "zh-CN";
  const voices = window.speechSynthesis?.getVoices().filter(v => v.localService && v.lang.split(/[-_]/)[0] === lang.slice(0, 2));
  const voice = voices?.find(v => v.default) ?? voices?.find(v => v.lang === lang && /Samantha|Tingting|婷婷|Microsoft/i.test(v.name))
    ?? voices?.find(v => v.lang === lang) ?? voices?.[0];
  // Some browsers expose system voices only after the first user gesture.
  if (!voice && window.speechSynthesis && retries > 0) {
    waiting = setTimeout(() => {
      waiting = undefined;
      play(retries - 1);
    }, 250);
    return;
  }
  if (!voice || !window.SpeechSynthesisUtterance) return unavailable();
  const text = summary && story.snippet ? story.title + (symbol ? ". " : "。") + story.snippet : story.title;
  const line = new SpeechSynthesisUtterance(text);
  line.voice = voice;
  line.lang = voice.lang;
  line.rate = rate;
  line.onend = () => {
    if (utterance !== line) return;
    utterance = undefined;
    set({ index: get().index + 1 });
    play();
  };
  line.onerror = () => { if (utterance === line) unavailable(); };
  utterance = line;
  try { window.speechSynthesis.speak(line); } catch { unavailable(); }
}

function queueLatest(rows: Article[]) {
  for (const row of rows) seen.add(row.url);
  latest = Date.parse(rows[0].published ?? "") || 0;
  set({ feed: rows, queue: rows.slice(0, 3), failed: false });
  play();
}

export function startNews(symbol: string, rows: Article[], live: boolean) {
  stopNews();
  set({ symbol, live });
  if (!live) {
    set({ queue: rows.slice(0, 1) });
    play();
  } else if (rows.length) queueLatest(rows);
  else void refreshNews();
}

export async function refreshNews() {
  const { symbol, live } = get();
  if (!live || read) return;
  const controller = read = new AbortController();
  try {
    const feed = await readNews(symbol, controller.signal);
    if (controller.signal.aborted) return;
    if (!get().feed) {
      if (!feed.length) {
        stopNews();
        toast.info(i18n.t("home.noNews"));
      } else queueLatest(feed);
      return;
    }
    const fresh = feed.filter(a => !seen.has(a.url) && Date.parse(a.published ?? "") >= latest);
    const newest = Date.parse(feed[0]?.published ?? "") || 0;
    if (newest > latest) seen.clear();
    latest = Math.max(latest, newest);
    for (const row of feed) seen.add(row.url);
    const { queue, index } = get();
    const trim = Math.max(0, index - 10);
    set({ feed, failed: false, queue: queue.slice(trim).concat(fresh.reverse()), index: index - trim });
    play();
  } catch {
    if (!controller.signal.aborted) set({ failed: true });
  } finally {
    if (read === controller) read = undefined;
  }
}

export function stepNews(delta: number) {
  cancel();
  const { queue, index } = get();
  set({ index: Math.max(0, Math.min(queue.length, index + delta)), paused: false });
  play();
}

function syncPause() {
  if (get().paused || get().mic) {
    if (utterance) window.speechSynthesis.pause();
  } else if (utterance) window.speechSynthesis.resume();
  else if (get().queue.length) play();
}

export function pauseNews() {
  set({ paused: !get().paused });
  syncPause();
}

export function microphone(mic: boolean) {
  set({ mic });
  syncPause();
}
