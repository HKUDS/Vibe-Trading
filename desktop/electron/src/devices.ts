import { BrowserWindow, dialog } from "electron";
import path from "node:path";
import type { DesktopLocale, DesktopMessages } from "./locales";
import { chooseWorkspace } from "./shared";
import type { desktopHandler } from "./desktop-protocol";

export function devices(locale: DesktopLocale, m: DesktopMessages, handler: ReturnType<typeof desktopHandler>, ready: () => Promise<boolean>) {
  let panel: BrowserWindow | undefined;
  let paired = false;
  let busy = false;
  let revision = 0;
  function stop() {
    ++revision;
    panel?.destroy();
  }
  async function open() {
    if (panel) { if (panel.isMinimized()) panel.restore(); panel.show(); panel.focus(); return; }
    if (busy) return;
    const current = revision;
    busy = true;
    try {
      const choice = await dialog.showMessageBox({
        message: m.devices, detail: m.phoneWarning,
        buttons: [m.phone, m.workspaceTitle, m.cancel], cancelId: 2, defaultId: 2,
      });
      if (choice.response === 1) return chooseWorkspace(locale);
      if (choice.response !== 0 || current !== revision) return;
      if (!await ready()) return void dialog.showErrorBox(m.phone, m.backendNotStarted);
      const { share, privateAddress } = await import("./phone-share");
      const address = privateAddress();
      if (!address) return void dialog.showErrorBox(m.phone, m.phoneNetwork);
      const qr = await import("qrcode");
      if (current !== revision) return;
      const win = panel = new BrowserWindow({
        title: m.phone, width: 464, height: 690, show: false, autoHideMenuBar: true,
        webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false,
          preload: path.join(__dirname, "phone-preload.js") },
      });
      // A reload would clear the one-time details while leaving the listener active.
      win.webContents.on("before-input-event", (event, input) => {
        if ((input.control || input.meta) && input.key.toLowerCase() === "r") event.preventDefault();
      });
      win.on("closed", () => { paired = false; panel = undefined; });
      win.webContents.on("will-navigate", event => event.preventDefault());
      win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
      await win.loadFile(path.join(__dirname, "phone.html"));
      if (win.isDestroyed()) return;
      const session = await share(address, handler, m.phone, () => {
        if (!win.isDestroyed()) win.destroy();
      }, () => {
        paired = true;
        win.webContents.send("paired", m.phoneConnected);
      });
      if (win.isDestroyed()) return session.stop();
      win.once("closed", session.stop);
      const image = await qr.toDataURL(session.origin, { width: 400 });
      if (win.isDestroyed()) return;
      win.webContents.send("details", { h2: m.phone, qr: image, div: session.origin,
        strong: session.code, p: m.phoneHint, samp: "SHA-256 · " + session.fingerprint, button: m.phoneStop });
      win.show();
    } catch {
      stop();
      dialog.showErrorBox(m.phone, m.phoneNetwork);
    } finally { busy = false; }
  }
  // Minimize only after pairing. Closing the panel always revokes access.
  function minimizePhone() {
    if (paired && panel && !panel.isMinimized()) panel.minimize();
  }
  return { open, stop, minimizePhone };
}
