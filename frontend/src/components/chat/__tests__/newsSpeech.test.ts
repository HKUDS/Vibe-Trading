import { request } from "@/lib/api";
import { microphone, pauseNews, refreshNews, startNews, stepNews, stopNews, useSpeech } from "../newsSpeech";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));
vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));

const voice = { lang: "en-US", localService: true };
const synth = {
  speak: vi.fn(), cancel: vi.fn(), resume: vi.fn(), pause: vi.fn(),
  getVoices: vi.fn(() => [voice]),
};
const story = (day: number) => ({
  title: "Story " + day, snippet: "Summary", source: "Wire",
  url: "https://example.org/" + day, published: "2026-12-0" + day,
});
const spoken = () => synth.speak.mock.calls.map(([line]) => line.text);

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("speechSynthesis", synth);
  vi.stubGlobal("SpeechSynthesisUtterance", class { constructor(public text: string) {} });
});
afterEach(() => {
  stopNews();
  vi.restoreAllMocks();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("starts off and preserves a pause while the first headlines load", async () => {
  expect(useSpeech.getState().live).toBe(false);
  await refreshNews();
  expect(request).not.toHaveBeenCalled();
  vi.mocked(request).mockResolvedValueOnce({ articles: [story(2)] });
  startNews("SPY", [], true);
  pauseNews();
  await vi.advanceTimersByTimeAsync(0);
  expect(spoken()).toEqual([]);
  pauseNews();
  expect(spoken()).toEqual(["Story 2"]);
});

it("reads three titles then queues only fresh items without interrupting or repeating", async () => {
  startNews("SPY", [4, 3, 2, 1].map(story), true);
  vi.mocked(request).mockResolvedValue({ articles: [6, 5, 4, 1].map(story) });
  await refreshNews();
  await refreshNews();
  expect(spoken()).toEqual(["Story 4"]);
  for (let i = 0; i < 5; i++) synth.speak.mock.calls[i][0].onend();
  expect(spoken()).toEqual(["Story 4", "Story 3", "Story 2", "Story 5", "Story 6"]);
  expect(useSpeech.getState().live).toBe(true);
});

it("holds narration for the microphone and respects a separate manual pause", () => {
  startNews("SPY", [story(1)], false);
  microphone(true);
  expect(synth.pause).toHaveBeenCalled();
  pauseNews();
  microphone(false);
  expect(synth.resume).not.toHaveBeenCalled();
  pauseNews();
  expect(synth.resume).toHaveBeenCalledOnce();
  synth.speak.mock.calls[0][0].onend();
  expect(useSpeech.getState().queue).toHaveLength(0);
});

it("ignores delayed completion after skipping or stopping", () => {
  startNews("SPY", [story(2), story(1)], true);
  stepNews(1);
  synth.speak.mock.calls[0][0].onend();
  expect(useSpeech.getState().index).toBe(1);
  stopNews();
  synth.speak.mock.calls[1][0].onend();
  expect(useSpeech.getState().live).toBe(false);
  expect(spoken()).toEqual(["Story 2", "Story 1"]);
});

it("waits for a local voice and never selects a remote one", () => {
  synth.getVoices.mockReturnValueOnce([{ ...voice, localService: false }]);
  startNews("SPY", [story(1)], false);
  expect(synth.speak).not.toHaveBeenCalled();
  vi.advanceTimersByTime(250);
  expect(synth.speak.mock.calls[0][0].voice).toBe(voice);
  stopNews();
  synth.getVoices.mockReturnValueOnce([]);
  startNews("SPY", [story(2)], false);
  stopNews();
  vi.advanceTimersByTime(5000);
  expect(spoken()).toEqual(["Story 1"]);
});

it("limits a broadcast started in settings to the latest three and stops on missing voices", async () => {
  vi.mocked(request).mockResolvedValue({ articles: [4, 3, 2, 1].map(story) });
  synth.getVoices.mockImplementation(() => []);
  try {
    startNews("SPY", [], true);
    await vi.advanceTimersByTimeAsync(0);
    expect(useSpeech.getState().queue.map(a => a.title)).toEqual(["Story 4", "Story 3", "Story 2"]);
    await vi.advanceTimersByTimeAsync(4000);
    expect(useSpeech.getState().live).toBe(false);
    expect(synth.speak).not.toHaveBeenCalled();
  } finally { synth.getVoices.mockImplementation(() => [voice]); }
});
