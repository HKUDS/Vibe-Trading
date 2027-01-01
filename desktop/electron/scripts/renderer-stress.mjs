// Executed only inside benchmark-startup's disposable Electron profile.
// Use a real session and renderer, substituting model events at EventSource.
export async function rendererStress() {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const session = await fetch("/sessions", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: "Stream benchmark", config: {} }),
  });
  if (!session.ok) throw Error("Cannot create benchmark session");
  const { session_id } = await session.json();
  let stream;
  const NativeSource = window.EventSource;
  window.EventSource = class extends EventTarget {
    constructor(url) {
      super();
      if (!url.includes("/sessions/" + session_id + "/events")) return new NativeSource(url);
      stream = this;
      setTimeout(() => this.onopen?.(), 0);
    }
    close() { if (stream === this) stream = undefined; }
  };
  history.pushState({}, "", "/agent?session=" + session_id);
  dispatchEvent(new PopStateEvent("popstate"));
  for (let i = 0; i < 300 && !stream; i++) await sleep(50);
  window.EventSource = NativeSource;
  if (!stream) throw Error("No session stream");
  const send = (type, event) => stream.dispatchEvent(new MessageEvent(type, {
    data: JSON.stringify({ turn_id: "sample", ...event }),
  }));
  send("run.started", {});
  send("item.started", { seq: 1, item: { seq: 1, turn_id: "sample", type: "user",
    ts: Date.now() / 1000, content: "Stream benchmark" } });
  send("item.started", { live_id: "answer", item: { type: "assistant" } });
  const delays = [];
  const started = performance.now();
  for (let i = 0; i < 100000; i += 500) {
    const start = performance.now();
    const tick = sleep(0);
    for (let j = i; j < i + 500; j++) {
      send("item.delta", { kind: "reasoning.delta", tail: String(j) });
    }
    await tick;
    delays.push(performance.now() - start);
  }
  send("item.delta", { kind: "text.delta", delta: "benchmarkComplete" });
  for (let i = 0; i < 150 && !document.body.innerText.includes("benchmarkComplete"); i++) await sleep(50);
  if (!document.body.innerText.includes("benchmarkComplete")) throw Error("Missing stream output");
  return { chunks: 100000, elapsed: Math.round(performance.now() - started),
    timerP95: delays.sort((a, b) => a - b)[189] };
}
