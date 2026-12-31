// Synthetic thread, real Electron layout and scroll. Only used in disposable profiles.
export async function rendererNavigation() {
  const created = await fetch("/sessions", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: "Navigation benchmark", config: {} }),
  });
  if (!created.ok) throw Error("Cannot create navigation session");
  const { session_id } = await created.json();
  const items = [];
  for (let i = 0; i <= 175; i++) {
    const add = data => items.push({ seq: items.length + 1, turn_id: "turn-" + i, ts: 1735689600 + i, ...data });
    const prompt = i === 0 ? "First prompt" : i === 175 ? "Last prompt" : "";
    add({ type: "turn_start", prompt });
    if (prompt) add({ type: "user", content: prompt });
    add({ type: "assistant", content: "Row " + i, phase: "final" });
    add({ type: "turn_end", status: "completed", summary: "Row " + i, display: {} });
  }
  const original = window.fetch;
  window.fetch = (url, options) => String(url).includes("/sessions/" + session_id + "/thread")
    ? Promise.resolve(Response.json({ items, cursor: items.length, has_more: false }))
    : original(url, options);
  const until = async check => {
    for (let i = 0; i < 250; i++) {
      const value = check();
      if (value) return value;
      await new Promise(resolve => setTimeout(resolve, 20));
    }
    throw Error("Navigation target not visible");
  };
  try {
    history.pushState({}, "", "/agent?session=" + session_id);
    dispatchEvent(new PopStateEvent("popstate"));
    const menu = await until(() => document.querySelector('[data-agent-page] button:has(svg.lucide-list-tree)'));
    menu.click();
    const button = await until(() => document.querySelector('button[aria-label="1 First prompt"]'));
    const target = () => document.querySelector('[data-msg-idx="0"]');
    if (target()) throw Error("Target must be unmounted initially");
    const start = performance.now();
    button.click();
    await until(() => {
      const row = target();
      if (!row?.textContent.includes("First prompt")) return false;
      const rect = row.getBoundingClientRect();
      return rect.top >= 0 && rect.bottom <= innerHeight && rect.height > 0;
    });
    return { turns: 176, clickToVisible: Math.round(performance.now() - start) };
  } finally { window.fetch = original; }
}
