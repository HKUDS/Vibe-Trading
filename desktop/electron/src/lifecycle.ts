import type { Rectangle } from "electron";

export function restoredBounds(value: unknown, displays: Rectangle[]): Rectangle | undefined {
  if (!value || typeof value !== "object") return;
  const { x, y, width, height } = value as Rectangle;
  if (![x, y, width, height].every(Number.isSafeInteger) || width < 960 || height < 640) return;
  const screen = displays.find(d => x >= d.x && y >= d.y &&
    x + 960 <= d.x + d.width && y + 640 <= d.y + d.height);
  if (screen) return { x, y, width: Math.min(width, screen.x + screen.width - x),
    height: Math.min(height, screen.y + screen.height - y) };
}

export function closeAction(platform: NodeJS.Platform, background: boolean, tray: boolean) {
  if (!background) return "quit";
  // Linux shells may accept a Tray without actually displaying the icon.
  return platform === "darwin" || (platform === "win32" && tray) ? "hide" : "minimize";
}

export async function inspectExit(url: string, key: string) {
  try {
    const response = await fetch(new URL("system/exit-status", url), {
      redirect: "error", headers: { Authorization: "Bearer " + key },
      signal: AbortSignal.timeout(2000),
    });
    if (response.ok) {
      const { live, busy } = await response.json();
      if (live === true) return "live";
      if (busy === true) return "busy";
      if (busy === false && live === false) return "idle";
    }
  } catch { /* An unreachable service cannot establish that it is idle. */ }
  return "unknown";
}
