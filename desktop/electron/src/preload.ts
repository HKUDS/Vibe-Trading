import { contextBridge, ipcRenderer } from "electron";
import type { DesktopRendererLocale } from "./locales";
import type { ServiceState } from "./service-host";

type Snapshot = ServiceState & DesktopRendererLocale & { diagnostics: string; reason: string };
let current: Snapshot | undefined;
let notice: HTMLElement | undefined;
let timer: number | undefined;
let resolveReady: (ok: boolean) => void;
const pending = () => new Promise<boolean>(resolve => { resolveReady = resolve; });
let ready = pending();
const listeners = new Set<(online: boolean) => void>();

function update(state: Snapshot) {
  if (current && current.revision >= state.revision) return;
  const online = state.phase === "ready";
  if (!online && current?.phase === "ready") ready = pending();
  if (online) resolveReady(true);
  current = state;
  for (const callback of listeners) callback(online);
  window.clearTimeout(timer);
  notice?.remove();
  if (online || state.phase === "idle" || state.phase === "stopping") return;
  if (state.phase === "failed") showNotice(state);
  else timer = window.setTimeout(() => showNotice(state), 3000);
}

// Owned by the isolated preload. A failed service must never replace the workspace.
function showNotice(state: Snapshot) {
  const failed = state.phase === "failed";
  const panel = document.createElement("aside");
  panel.dir = state.direction;
  panel.lang = state.locale;
  panel.role = failed ? "alert" : "status";
  panel.dataset.service = state.phase;
  panel.style.cssText = "position:fixed;top:42px;left:50%;transform:translateX(-50%);z-index:2147483647;max-width:85vw;width:max-content";
  const shadow = panel.attachShadow({mode: "closed"});
  const row = document.createElement("div");
  row.style.cssText = "display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:10px 16px;border:1px solid #988b7438;border-radius:12px;box-shadow:0 4px 22px #0001;background:Canvas;color:CanvasText;color-scheme:light dark;font:13px/1.5 system-ui";
  row.textContent = failed ? state.reason : state.messages.loadingMessage;
  function action(label: string, command: string) {
    const button = document.createElement("button");
    button.style.cssText = "font:inherit;color:inherit;cursor:pointer;background:none;border:0;text-decoration:underline;text-underline-offset:3px";
    button.textContent = label;
    button.onclick = () => { void ipcRenderer.invoke("desktop:" + command); };
    row.append(button);
  }
  if (failed) action(state.messages.loadingRetry, "retry");
  action(state.messages.loadingOpenLogs, "open-logs");
  if (failed) action(state.diagnostics, "diagnostics");
  shadow.append(row);
  document.body.append(panel);
  notice = panel;
}

contextBridge.exposeInMainWorld("vibeDesktop", {
  isDesktop: true,
  devices: () => ipcRenderer.invoke("desktop:devices"),
  insetWindowControls: process.platform === "darwin",
  whenReady: () => ready,
  initialHistory: () => ipcRenderer.invoke("desktop:initial-history"),
  onAvailability(callback: (online: boolean) => void) {
    listeners.add(callback);
    callback(current?.phase === "ready");
    return () => { listeners.delete(callback); };
  },
  checkForUpdates: () => ipcRenderer.invoke("desktop:check-update"),
  installUpdate: () => ipcRenderer.invoke("desktop:install-update"),
  retry: () => ipcRenderer.invoke("desktop:retry"),
  restartBackend: () => ipcRenderer.invoke("desktop:restart-backend"),
  ...(process.platform === "darwin" ? {} : {
    getCredentialStatus: () => ipcRenderer.invoke("desktop:get-credential-status"),
    setCredential: (name: string, value: string | null) =>
      ipcRenderer.invoke("desktop:set-credential", name, value),
  }),
});

window.addEventListener("DOMContentLoaded", () => {
  ipcRenderer.on("desktop:service", (_, state: Snapshot) => update(state));
  void ipcRenderer.invoke("desktop:state").then(update);
  // Leave history-only windows light. No draft contents leave the renderer.
  function firstEdit(event: Event) {
    const field = event.target;
    if (!(field instanceof HTMLTextAreaElement) || !field.value.trim() ||
        !field.form?.querySelector(".composer-send")) return;
    document.removeEventListener("input", firstEdit);
    void ready.then(() => fetch("/_desktop/prepare-chat", { method: "POST" })).catch(() => {});
  }
  document.addEventListener("input", firstEdit);
  const observer = new MutationObserver(check);
  function check() {
    if (!document.querySelector("#root textarea, #root [contenteditable=true], #root main button")) return;
    observer.disconnect();
    void ipcRenderer.invoke("desktop:painted");
  }
  observer.observe(document.body, { childList: true, subtree: true });
  check();
});
