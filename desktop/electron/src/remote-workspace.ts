import { createHash } from "node:crypto";
import { BrowserWindow } from "electron";

const recoveryPages = new Map<number, string>();

export interface RemoteWorkspaceMessages {
  offlineTitle: string;
  offlineBody: string;
  retryLabel: string;
}

export interface RemoteWorkspaceOptions {
  title: string;
  onClosed: () => void;
  show?: boolean;
  messages?: RemoteWorkspaceMessages;
}

/** Accept an HTTPS origin, with HTTP available only for loopback development. */
export function normalizeWorkspaceOrigin(input: string): string {
  const value = input.trim();
  if (!/^https?:\/\/[^/?#@\\\s]+\/?$/i.test(value)) {
    throw new Error("Enter the server origin without a path, credentials, query or fragment.");
  }
  const url = new URL(value);
  const loopback = url.hostname === "localhost" || url.hostname === "127.0.0.1" || url.hostname === "[::1]";
  if (url.username || url.password || (url.protocol !== "https:" && !(url.protocol === "http:" && loopback))) {
    throw new Error("Use HTTPS for a remote workspace.");
  }
  return url.origin;
}

/** Open an ordinary Web client, isolated from the local desktop renderer. */
export function createRemoteWorkspace(input: string, options: RemoteWorkspaceOptions): BrowserWindow {
  const origin = normalizeWorkspaceOrigin(input);
  const partition = "persist:vibe-remote-" + createHash("sha256").update(origin).digest("hex");
  const window = new BrowserWindow({
    width: 1280, height: 820, minWidth: 800, minHeight: 600,
    title: options.title, show: options.show !== false,
    backgroundColor: "#faf9f6", autoHideMenuBar: true,
    webPreferences: {
      partition, sandbox: true, contextIsolation: true, nodeIntegration: false,
      nodeIntegrationInWorker: false, nodeIntegrationInSubFrames: false,
      webviewTag: false, webSecurity: true, allowRunningInsecureContent: false,
      navigateOnDragDrop: false, devTools: false,
    },
  });
  const contents = window.webContents;
  // This hint selects desktop styling only. No preload is attached.
  contents.setUserAgent(contents.getUserAgent() + " VibeTradingDesktop/1");
  const contentsId = contents.id;
  const session = contents.session;
  contents.on("page-title-updated", event => event.preventDefault());
  // Never share the local renderer partition, its preload or its auth headers.
  session.setPermissionCheckHandler(() => false);
  session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  session.setDevicePermissionHandler(() => false);
  session.setDisplayMediaRequestHandler((_request, callback) => callback({}));

  const sameOrigin = (value: string) => {
    try {
      const url = new URL(value);
      return url.origin === origin && !url.username && !url.password &&
        (url.protocol === "http:" || url.protocol === "https:");
    } catch { return false; }
  };
  let lastPage = origin + "/";
  const isBlob = (value: string) => {
    try { return value.startsWith("blob:") && new URL(value).origin === origin; }
    catch { return false; }
  };
  session.webRequest.onBeforeRequest({ urls: ["<all_urls>"] }, (details, callback) => {
    const document = details.resourceType === "mainFrame" || details.resourceType === "subFrame";
    const allowed = sameOrigin(details.url) ||
      (details.resourceType === "mainFrame" && details.webContentsId !== undefined &&
        details.url === recoveryPages.get(details.webContentsId)) ||
      (!document && (isBlob(details.url) || details.url.startsWith("data:")));
    callback({ cancel: !allowed });
  });
  const navigation = (event: Electron.Event, url: string) => {
    if (!sameOrigin(url)) event.preventDefault();
  };
  contents.on("will-navigate", (event, url) => navigation(event, event.url || url));
  contents.on("will-frame-navigate", event => navigation(event, event.url));
  contents.on("will-redirect", (event, url) => navigation(event, event.url || url));
  contents.setWindowOpenHandler(() => ({ action: "deny" }));
  contents.on("will-attach-webview", event => event.preventDefault());
  contents.on("will-prevent-unload", event => event.preventDefault());

  const rememberPage = (_event: Electron.Event, url: string) => {
    if (sameOrigin(url)) lastPage = url;
  };
  contents.on("did-navigate", rememberPage);
  contents.on("did-navigate-in-page", rememberPage);

  const showRecovery = (url: string) => {
    if (window.isDestroyed()) return;
    if (sameOrigin(url)) lastPage = url;
    const messages = options.messages ?? {
      offlineTitle: "Cannot reach this workspace",
      offlineBody: "Check the server and your connection, then try again.",
      retryLabel: "Try again",
    };
    const recoveryUrl = "data:text/html;charset=utf-8," + encodeURIComponent(recoveryPage(origin, lastPage, messages));
    recoveryPages.set(contents.id, recoveryUrl);
    void window.loadURL(recoveryUrl).catch(() => {});
  };
  contents.on("did-fail-load", (_event, code, _description, url, mainFrame) => {
    // Cancelled redirects and subresource errors do not replace a healthy page.
    if (mainFrame && code !== -3 && sameOrigin(url)) showRecovery(url);
  });
  contents.on("render-process-gone", () => showRecovery(lastPage));
  window.once("closed", () => {
    recoveryPages.delete(contentsId);
    options.onClosed();
  });
  void window.loadURL(lastPage).catch(() => {});
  return window;
}

function recoveryPage(origin: string, retry: string, messages: RemoteWorkspaceMessages): string {
  const escape = (value: string) => value.replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]!);
  return `<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>${escape(messages.offlineTitle)}</title><style>
body{margin:0;display:grid;min-height:100vh;place-items:center;background:#faf9f6;color:#302a25;font:16px/1.6 system-ui,sans-serif}
main{max-width:34rem;padding:2rem}h1{font-size:1.5rem;font-weight:600}p{color:#70665c}a{display:inline-block;background:#8b5938;color:white;padding:.6rem 1rem;border-radius:.6rem;text-decoration:none}small{overflow-wrap:anywhere}
</style></head><body><main><small>${escape(origin)}</small><h1>${escape(messages.offlineTitle)}</h1>
<p>${escape(messages.offlineBody)}</p><a href="${escape(retry)}">${escape(messages.retryLabel)}</a></main></body></html>`;
}
