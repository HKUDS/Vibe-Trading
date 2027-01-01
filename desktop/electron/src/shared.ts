import { app, BrowserWindow, Menu } from "electron";
import { existsSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { createRemoteWorkspace, normalizeWorkspaceOrigin } from "./remote-workspace";
import { DesktopLocale, getDesktopMessages, getRendererLocale } from "./locales";

const workspaces = new Map<string, BrowserWindow>();
let addressWindow: BrowserWindow | undefined;
const config = () => path.join(app.getPath("userData"), "shared-origin.txt");

function open(origin: string, locale: DesktopLocale) {
  const existing = workspaces.get(origin);
  if (existing) {
    if (existing.isMinimized()) existing.restore();
    existing.show();
    existing.focus();
    return;
  }
  const messages = getDesktopMessages(locale);
  workspaces.set(origin, createRemoteWorkspace(origin, {
    title: app.name + " · " + origin,
    messages: {
      offlineTitle: messages.workspaceOffline, offlineBody: messages.workspaceRetry,
      retryLabel: messages.loadingRetry,
    },
    onClosed: () => workspaces.delete(origin),
  }));
}

export function sharedMenu(locale: DesktopLocale, local: () => void): Electron.MenuItemConstructorOptions[] {
  const messages = getDesktopMessages(locale);
  return [
    { label: messages.workspaceTitle + "…", accelerator: "CmdOrCtrl+Shift+O", click: () => chooseWorkspace(locale) },
    { label: messages.localWorkspace, click: () => {
      rmSync(config(), { force: true });
      local();
    } },
  ];
}

// Even a malformed preference takes the regular startup path. Only start
// a service before Electron is ready when no remote selection is possible.
export function hasSharedStartup() {
  return process.argv.includes("--choose-workspace") || existsSync(config());
}

/** A saved remote starts without constructing a local backend, vault or updater. */
export function startShared(locale: DesktopLocale, startLocal: () => void): boolean {
  let saved: string | undefined;
  try { saved = normalizeWorkspaceOrigin(readFileSync(config(), "utf8")); }
  catch { /* No valid saved address. */ }
  const choose = process.argv.includes("--choose-workspace");
  if (!saved && !choose) return false;
  const focus = () => (addressWindow ?? [...workspaces.values()].at(-1))?.show();
  const closed = () => app.quit();
  app.on("second-instance", focus);
  app.on("activate", focus);
  app.on("window-all-closed", closed);
  const local = () => {
    app.off("second-instance", focus);
    app.off("activate", focus);
    app.off("window-all-closed", closed);
    startLocal();
  };
  const messages = getDesktopMessages(locale);
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { label: messages.menuApplication, submenu: [
      ...sharedMenu(locale, local), { label: messages.menuQuit, role: "quit" },
    ] },
    { role: "editMenu" },
    { label: messages.menuView, submenu: [{ role: "reload" }, { role: "zoomIn" }, { role: "zoomOut" }] },
  ]));
  if (choose || !saved) chooseWorkspace(locale);
  else open(saved, locale);
  return true;
}

export function chooseWorkspace(locale: DesktopLocale): void {
  if (addressWindow) return addressWindow.focus();
  const desktopMessages = getDesktopMessages(locale);
  const prompt = new BrowserWindow({
    width: 520, height: 366, resizable: false, autoHideMenuBar: true,
    title: desktopMessages.workspaceTitle,
    webPreferences: {
      preload: path.join(__dirname, "workspace-preload.js"),
      sandbox: true, contextIsolation: true, nodeIntegration: false, partition: "workspace-prompt",
    },
  });
  addressWindow = prompt;
  prompt.once("closed", () => { addressWindow = undefined; });
  prompt.webContents.on("will-navigate", event => event.preventDefault());
  prompt.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  prompt.webContents.ipc.on("workspace:open", (event, value: unknown) => {
    if (event.senderFrame !== prompt.webContents.mainFrame || typeof value !== "string") return;
    try {
      const origin = normalizeWorkspaceOrigin(value);
      writeFileSync(config(), origin, { mode: 0o600 });
      open(origin, locale);
      prompt.close();
    } catch { prompt.webContents.send("workspace:invalid"); }
  });
  void prompt.loadFile(path.join(__dirname, "workspace.html"), { query: {
    lang: locale, dir: getRendererLocale(locale).direction,
    title: desktopMessages.workspaceTitle, hint: desktopMessages.workspaceHint,
    connect: desktopMessages.workspaceConnect, invalid: desktopMessages.workspaceInvalid,
  } });
}
