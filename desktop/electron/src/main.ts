// CommonJS entry point. Measure from before the first application require.
const entryAt = Date.now();
import { randomBytes } from "node:crypto";
import { existsSync, writeFileSync } from "node:fs";
import path from "node:path";
import { app, dialog, ipcMain, protocol, shell } from "electron";
import { desktopHandler, isAppUrl } from "./desktop-protocol";
import { BackendManager } from "./backend-manager";
import { inspectExit } from "./lifecycle";
import { getDesktopMessages, getRendererLocale, resolveDesktopLocale } from "./locales";
import type { SecureCredentialStore } from "./secure-credentials";
import { ServiceHost } from "./service-host";
import { createUpdater } from "./updater";
import { hasSharedStartup, startShared } from "./shared";
import { devices } from "./devices";
import { openWorkspace } from "./workspace";

const mainAt = Date.now();
const mainClock = performance.now();
const profile = process.env.VIBE_TRADING_DESKTOP_TEST_USER_DATA;
const smoke = process.env.VIBE_TRADING_DESKTOP_PARENT_DEATH_SMOKE_FILE;
if (process.platform === "linux") {
  app.commandLine.removeSwitch("no-sandbox");
  app.enableSandbox();
}
protocol.registerSchemesAsPrivileged([{ scheme: "vibe-app", privileges: {
  standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true,
} }]);
// Keep the single-instance lock and UI preferences across the product rename.
const oldProfile = path.join(app.getPath("appData"), "Vibe-Trading Desktop (Unofficial Community Build)");
if (profile) app.setPath("userData", path.resolve(profile));
else if (existsSync(oldProfile)) app.setPath("userData", oldProfile);
app.setName("Vibe-Trading");
// Apply development branding before choosing a shared or local workspace.
// Installed builds already have the signed bundle icon.
if (process.platform === "darwin" && !app.isPackaged) {
  app.dock?.setIcon(path.join(__dirname, "dock.png"));
}
const osVault = process.platform !== "darwin";
// No provider keys in Chromium. Keep optional native UI off for its cookie store.
if (!osVault) {
  try { require("./keychain-ui.node"); }
  catch { console.warn("Optional macOS cookie prompt control unavailable"); }
}
if (!app.requestSingleInstanceLock()) app.exit(0);
else if (process.platform === "darwin" && !hasSharedStartup()) void run(true).catch(fatal);
else void app.whenReady().then(() => run()).catch(fatal);

function fatal(error: unknown) {
  if (profile || smoke) console.error(error);
  else dialog.showErrorBox(app.name, String(error));
  app.exit(1);
}

async function run(forceLocal = false) {
  const locale = resolveDesktopLocale(process.env.VIBE_TRADING_DESKTOP_LOCALE
    ?? (app.isReady() ? app.getLocale() : app.getPreferredSystemLanguages()[0]));
  const messages = getDesktopMessages(locale);
  if (!forceLocal && !smoke && startShared(locale, () => void run(true).catch(fatal))) return;
  if (process.platform === "win32") app.setAppUserModelId("io.github.vibetrading.community.desktop");
  app.setAppLogsPath();
  const apiAuthKey = randomBytes(32).toString("base64url");
  const frontend = app.isPackaged ? path.join(process.resourcesPath, "frontend")
    : path.resolve(app.getAppPath(), "../../frontend/dist");
  const timings: Record<string, number> = {};
  const pythonCpuMs: Record<string, number> = {};
  const mark = (name: string) => { timings[name] = Math.round(performance.now()); };
  let firstFailure: string | undefined;
  let stage = "startup";
  let retries = 0;
  let quitting = false;
  let exclusive = false;
  let store: SecureCredentialStore | undefined;
  let painted!: () => void;
  const interactive = new Promise<void>(resolve => { painted = resolve; });
  const updater = createUpdater();
  const handler = desktopHandler(frontend, request => host.route(request), apiAuthKey);
  const phone = devices(locale, messages, handler, () => host.waitUntilReady());
  let deliverHistory!: (rows?: unknown[]) => void;
  let initialHistory: Promise<unknown[] | undefined> | undefined = new Promise(resolve => { deliverHistory = resolve; });
  let ui!: ReturnType<typeof openWorkspace>;
  const host: ServiceHost = new ServiceHost({
    recover: updater.recover,
    healthy: updater.healthy,
    async prepare() {
      if (osVault && !store) {
        const { SecureCredentialStore } = await import("./secure-credentials");
        const candidate = new SecureCredentialStore({ messages, homeDirectory: profile });
        await candidate.initialize(() => interactive);
        store = candidate;
      }
      const credentialEnvironment = await store?.backendEnvironment();
      return onUnexpectedExit => new BackendManager({
        appPath: app.getAppPath(), resourcesPath: process.resourcesPath,
        allowSourceDiscovery: !app.isPackaged, logDirectory: app.getPath("logs"),
        apiAuthKey, messages, credentialEnvironment, onUnexpectedExit,
        onHistory: rows => {
          if (host.state.phase === "backend") deliverHistory(rows);
        },
        onStartup: smoke && process.env.VT_BENCH_COMPOSER === "1" ? (name, at, cpu) => {
          if (at === undefined) mark(name);
          else timings[name] = mainClock + (at - mainAt);
          if (cpu !== undefined) pythonCpuMs[name] = cpu;
        } : undefined,
        onStatus: () => mark("healthCheck"),
      });
    },
    publish(state) {
      if (state.phase === "failed") firstFailure ??= stage;
      else stage = state.phase;
      if (["stopping", "failed", "idle"].includes(state.phase)) phone.stop();
      if (initialHistory && ["ready", "failed", "stopping"].includes(state.phase)) {
        deliverHistory();
        initialHistory = undefined;
      }
      mark(state.phase);
      if (ui && !ui.page.isDestroyed()) ui.page.send("desktop:service", snapshot());
      if (smoke && state.phase === "failed") fatal(state.error);
    },
  });

  function snapshot() {
    const { phase, revision } = host.state;
    // Backend tails may contain private data. Only send localized categories to the page.
    const reason = stage === "credentials" && osVault ? messages.credentialStoreUnavailable
      : stage === "backend" ? messages.backendNotStarted
      : stage === "ready" ? messages.backendUnexpectedExit.replace("{code}", "—") : messages.startupFailureTitle;
    return { phase, revision, reason, ...getRendererLocale(locale), diagnostics: messages.diagnostics };
  }

  async function diagnostics() {
    const { filePath } = await dialog.showSaveDialog({ defaultPath: "vibe-diagnostics.json" });
    if (!filePath) return;
    try {
      writeFileSync(filePath, JSON.stringify({ version: app.getVersion(), platform: process.platform,
        arch: process.arch, firstFailure, stage, retries, milliseconds: timings }, null, 2));
    } catch (error) { dialog.showErrorBox(app.name, String(error)); }
  }

  async function confirm() {
    if (!host.online) return true;
    const reason = await inspectExit(host.online, apiAuthKey);
    if (reason === "idle") return true;
    ui.showWindow();
    return (await dialog.showMessageBox({
      type: "warning", title: app.name, message: messages[reason],
      buttons: [messages.cancel, messages.proceed], cancelId: 0, defaultId: 0,
    })).response === 1;
  }

  function exit() {
    quitting = true;
    phone.stop();
    ui.saveWindow();
    app.quit();
  }
  async function quit() {
    if (exclusive || quitting) return;
    exclusive = true;
    try {
      if (!await confirm()) return;
      painted();
      await host.stop();
      exit();
    } catch (error) { dialog.showErrorBox(app.name, String(error)); }
    finally { exclusive = false; }
  }
  async function restart() {
    if (exclusive || quitting || host.busy) return false;
    exclusive = true;
    try {
      if (!await confirm()) return false;
      if (host.state.phase === "failed") retries++;
      return host.start(true);
    } finally { exclusive = false; }
  }

  // After the single-instance and remote checks, overlap update recovery and
  // supervised local launch with Chromium initialization. Only UI needs ready.
  const early = process.platform === "darwin" ? host.start() : undefined;
  await app.whenReady();
  if (process.platform === "darwin" && (smoke || profile)) app.setActivationPolicy("prohibited");
  ui = openWorkspace(messages, handler, {
    devices: phone.open, minimizePhone: phone.minimizePhone,
    locale, restart, quit, quitting: () => quitting, mark, diagnostics, fatal: () => fatal(messages.rendererFailed),
  });
  app.on("activate", ui.showWindow);
  app.on("second-instance", ui.showWindow);
  app.on("before-quit", event => {
    if (!quitting) { event.preventDefault(); void quit(); }
  });
  app.on("window-all-closed", () => void quit());

  function handle(name: string, action: (...args: unknown[]) => unknown) {
    ipcMain.handle("desktop:" + name, (event, ...args) => {
      if (event.sender !== ui.page || event.senderFrame !== ui.page.mainFrame ||
          !isAppUrl(new URL(event.senderFrame.url))) throw Error("Desktop request rejected");
      return action(...args);
    });
  }
  handle("devices", phone.open);
  handle("state", snapshot);
  handle("initial-history", () => initialHistory);
  handle("painted", () => { ui.painted(); painted(); mark("interactive"); });
  handle("retry", () => host.state.phase === "failed" && restart());
  handle("restart-backend", () => restart());
  handle("open-logs", () => shell.openPath(app.getPath("logs")));
  handle("diagnostics", diagnostics);
  if (osVault) {
    handle("get-credential-status", () => {
      if (!store) throw Error(messages.credentialStoreUnavailable);
      return store.status();
    });
    handle("set-credential", async (name, value) => {
      if (!store || !host.online || typeof name !== "string" || (typeof value !== "string" && value !== null))
        throw Error(messages.credentialRequestInvalid);
      await store.set(name, value);
      return store.status();
    });
  }
  handle("check-update", () => {
    if (exclusive) throw Error("Desktop is busy");
    return updater.check();
  });
  handle("install-update", async () => {
    if (exclusive || host.busy || !host.online) throw Error(messages.backendNotStarted);
    exclusive = true;
    try {
      await updater.install({ confirm, stop: () => host.stop(false), resume: () => host.start(),
        quit: exit, cancel: messages.cancel });
    } finally { exclusive = false; }
  });
  ui.navigate();
  const started = early ?? host.start();
  const probeComposer = smoke && profile && process.platform === "darwin"
    && process.argv.includes("--use-mock-keychain") && process.env.VT_BENCH_COMPOSER === "1";
  const composer = probeComposer ? interactive.then(async () => {
    const page = ui.page;
    const waitFor = (selector: string) => page.executeJavaScript(`
      new Promise(resolve => {
        function check() {
          const element = document.querySelector(${JSON.stringify(selector)});
          if (!element) return;
          observer.disconnect();
          element.focus();
          resolve(true);
        }
        const observer = new MutationObserver(check);
        observer.observe(document, { subtree: true, childList: true, attributes: true, attributeFilter: ["disabled"] });
        check();
      })
    `);
    await waitFor("form textarea:enabled");
    if (await page.executeJavaScript('document.activeElement.value !== ""')) throw Error("Expected an empty test composer");
    await page.insertText("benchmark");
    mark("input");
    await waitFor("form .composer-send:enabled");
    if (!host.online || !await page.executeJavaScript('document.querySelector("form textarea").value === "benchmark"')) {
      throw Error("Composer probe lost the draft or service");
    }
    mark("sendEnabled");
  }) : undefined;
  if (smoke) void Promise.all([Promise.all([started, interactive]).then(async () => {
    const ok = await ui.page.executeJavaScript('fetch("/sessions").then(async r => r.ok && Array.isArray(await r.json()))');
    if (!ok) throw Error("Authenticated session probe failed");
    mark("sessions");
  }), composer]).then(() => {
    if (!host.pid || !host.online) throw Error("Service stopped during the launch probe");
    // The external launcher owns time zero. Chromium's internal clock misses
    // the first load of the macOS executable and its embedded framework.
    const milestones = Object.fromEntries(Object.entries(timings).map(([name, value]) =>
      [name, mainAt + Math.round(value - mainClock)]));
    writeFileSync(smoke, JSON.stringify({ mainPid: process.pid, backendPid: host.pid, entryAt, mainAt, milestones, pythonCpuMs,
      backendOrigin: new URL(host.online).origin }), { flag: "wx" });
  }).catch(fatal);
}
