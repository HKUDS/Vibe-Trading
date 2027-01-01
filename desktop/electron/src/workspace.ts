import { app, BrowserWindow, dialog, Menu, Tray, screen, nativeImage, nativeTheme, shell } from "electron";
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { closeAction, restoredBounds } from "./lifecycle";
import { appUrl, desktopHandler, isAppUrl } from "./desktop-protocol";
import { sharedMenu } from "./shared";
import type { DesktopLocale, DesktopMessages } from "./locales";

export function openWorkspace(
  desktopMessages: DesktopMessages,
  handler: ReturnType<typeof desktopHandler>,
  actions: {
    locale: DesktopLocale;
    devices(): Promise<void>;
    minimizePhone(): void;
    restart(): Promise<boolean>;
    quit(): Promise<void>;
    quitting(): boolean;
    mark(name: string): void;
    diagnostics(): Promise<void>;
    fatal(): void;
  },
) {
  const productName = app.name;
  const testUserData = process.env.VIBE_TRADING_DESKTOP_TEST_USER_DATA;
  const { restart, quit: shutdownAndQuit, mark, diagnostics } = actions;
  let keepRunning: boolean | undefined;
  let choosing = false;
  let tray: Tray | undefined;
  const parentDeathSmoke = Boolean(process.env.VIBE_TRADING_DESKTOP_PARENT_DEATH_SMOKE_FILE);
  let bounds;
  try {
    const state = JSON.parse(readFileSync(path.join(app.getPath("userData"), "window.json"), "utf8"));
    bounds = restoredBounds(
      state.bounds,
      screen.getAllDisplays().map((display) => display.workArea),
    );
    if (typeof state.keepRunning === "boolean") keepRunning = state.keepRunning;
  } catch {
    /* Fresh profile or invalid preferences. */
  }
  const mainWindow = new BrowserWindow({
    width: 1280,
    height: 820,
    ...bounds,
    minWidth: 960,
    minHeight: 640,
    show: !parentDeathSmoke && !testUserData,
    backgroundColor: nativeTheme.shouldUseDarkColors ? "#0a0c0f" : "#f9fafb",
    icon: process.platform === "darwin" ? undefined : path.join(__dirname, "icon.png"),
    title: productName,
    autoHideMenuBar: true,
    ...(process.platform === "darwin" ? {
      titleBarStyle: "hiddenInset" as const,
      trafficLightPosition: { x: 16, y: 19 },
    } : {}),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      devTools: !app.isPackaged,
      partition: "persist:vibe-trading-desktop",
    },
  });
  mark("window");
  const rendererSession = mainWindow.webContents.session;
  rendererSession.setPermissionCheckHandler(() => false);
  rendererSession.setPermissionRequestHandler((_webContents, _permission, callback) => callback(false));
  rendererSession.protocol.handle("vibe-app", handler);
  mainWindow.once("ready-to-show", () => {
    mark("paint");
    createTray();
  });
  mainWindow.on("close", async (event) => {
    if (actions.quitting()) return;
    event.preventDefault();
    if (choosing) return;
    if (keepRunning === undefined) {
      choosing = true;
      try {
        const result = await dialog.showMessageBox(mainWindow, {
          message: desktopMessages.menuBackground,
          detail: desktopMessages.backgroundDetail,
          buttons: [desktopMessages.menuBackground, desktopMessages.menuQuit, desktopMessages.cancel],
          defaultId: 2, cancelId: 2,
        });
        if (result.response === 2 || actions.quitting() || mainWindow.isDestroyed()) return;
        keepRunning = result.response === 0;
        createMenu();
      } catch { return; }
      finally { choosing = false; }
    }
    saveWindow();
    const action = closeAction(process.platform, keepRunning, !!tray);
    if (action !== "quit") {
      actions.minimizePhone();
      if (action === "minimize") mainWindow?.minimize();
      else if (process.platform === "darwin" && mainWindow?.isFullScreen()) {
        mainWindow.once("leave-full-screen", () => mainWindow?.hide());
        mainWindow.setFullScreen(false);
      } else mainWindow?.hide();
      return;
    }
    void shutdownAndQuit();
  });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isSafeExternalUrl(url)) void shell.openExternal(url);
    return { action: "deny" };
  });
  mainWindow.webContents.on("will-navigate", (event, url) => {
    if (isAppUrl(new URL(url))) return;
    event.preventDefault();
    if (isSafeExternalUrl(url)) void shell.openExternal(url);
  });

  let recovering = false;
  let timer: NodeJS.Timeout | undefined;
  async function rendererFailed() {
    if (recovering || actions.quitting() || mainWindow.isDestroyed()) return;
    recovering = true;
    clearTimeout(timer);
    mark("rendererFailure");
    if (testUserData) return actions.fatal();
    const result = await dialog.showMessageBox(mainWindow, {
      type: "error",
      message: desktopMessages.rendererFailed,
      buttons: [desktopMessages.menuQuit, desktopMessages.loadingRetry],
      cancelId: 0,
    });
    recovering = false;
    if (result.response === 1) navigate();
    else await shutdownAndQuit();
  }
  function navigate() {
    void mainWindow.loadURL(appUrl).catch(rendererFailed);
  }
  const page = mainWindow.webContents;
  page.on("render-process-gone", rendererFailed);
  page.on("preload-error", rendererFailed);
  page.on("did-fail-load", (_, code, _message, _url, main) => {
    if (main && code !== -3) void rendererFailed();
  });
  page.on("did-start-navigation", (details) => {
    if (!details.isMainFrame || details.isSameDocument) return;
    clearTimeout(timer);
    timer = setTimeout(rendererFailed, 30000);
  });
  page.on("did-finish-load", () => mark("document"));
  mainWindow.on("closed", () => {
    clearTimeout(timer);
    tray?.destroy();
  });
  createMenu();
  return { page, navigate, showWindow, saveWindow, painted: () => clearTimeout(timer) };

  function showWindow(): void {
    if (testUserData || !mainWindow || mainWindow.isDestroyed() || actions.quitting()) return;
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
  }

  function saveWindow(): void {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    try {
      writeFileSync(
        path.join(app.getPath("userData"), "window.json"),
        JSON.stringify({
          bounds: mainWindow.getNormalBounds(),
          keepRunning,
        }),
      );
    } catch {
      /* Window preferences are optional. */
    }
  }

  function createTray(): void {
    if (process.platform === "darwin" || tray || testUserData) return;
    try {
      const icon = nativeImage
        .createFromPath(path.join(__dirname, "icon.png"))
        .resize({ width: 24, height: 24 });
      if (icon.isEmpty()) return;
      tray = new Tray(icon);
      tray.setToolTip(productName);
      tray.on("click", showWindow);
      tray.setContextMenu(
        Menu.buildFromTemplate([
          { label: desktopMessages.openWindow, click: showWindow },
          { label: desktopMessages.menuQuit, click: () => void shutdownAndQuit() },
        ]),
      );
    } catch {
      tray?.destroy();
      tray = undefined;
    }
  }

  function createMenu(): void {
    Menu.setApplicationMenu(
      Menu.buildFromTemplate([
        {
          label: desktopMessages.menuApplication,
          submenu: [
            { label: desktopMessages.devices, click: () => void actions.devices() },
            ...sharedMenu(actions.locale, showWindow),
            { label: desktopMessages.menuRestartService, click: () => void restart() },
            { label: desktopMessages.diagnostics, click: () => void diagnostics() },
            { label: desktopMessages.menuOpenLogs, click: () => void shell.openPath(app.getPath("logs")) },
            { type: "separator" },
            {
              label: desktopMessages.menuBackground,
              type: "checkbox",
              checked: keepRunning ?? false,
              click: (item) => {
                keepRunning = item.checked;
                saveWindow();
              },
            },
            {
              label: desktopMessages.menuQuit,
              accelerator: "CmdOrCtrl+Q",
              click: () => void shutdownAndQuit(),
            },
          ],
        },
        { role: "editMenu" },
        {
          label: desktopMessages.menuView,
          submenu: [
            { role: "reload", label: desktopMessages.menuReload },
            ...(!app.isPackaged
              ? [{ role: "toggleDevTools" as const, label: desktopMessages.menuDeveloperTools }]
              : []),
            { type: "separator" },
            { role: "resetZoom", label: desktopMessages.menuActualSize },
            { role: "zoomIn", label: desktopMessages.menuZoomIn },
            { role: "zoomOut", label: desktopMessages.menuZoomOut },
            { role: "togglefullscreen", label: desktopMessages.menuFullscreen },
          ],
        },
      ]),
    );
  }
}
function isSafeExternalUrl(rawUrl: string): boolean {
  try {
    const protocol = new URL(rawUrl).protocol;
    return protocol === "https:" || protocol === "http:";
  } catch {
    return false;
  }
}
