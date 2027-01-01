// One isolated, hidden launch. No credential migration from the user's profile.
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdir, mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import electron from "electron";
import { rendererNavigation } from "./renderer-navigation.mjs";
import { rendererStress } from "./renderer-stress.mjs";

const root = fileURLToPath(new URL("../", import.meta.url));
const home = await mkdtemp(path.join(os.tmpdir(), "vibe-startup-"));
// A sibling keeps the frontend path and the marked source checkout identical.
const entry = await mkdtemp(path.join(root, "../.startup-"));
try {
  if (process.env.VT_BENCH_HISTORY) {
    const directory = path.join(home, "sessions", "aabbccddeeff");
    await mkdir(directory, { recursive: true });
    const now = new Date().toISOString();
    await writeFile(path.join(directory, "session.json"), JSON.stringify({
      session_id: "aabbccddeeff", title: "Startup history", status: "active",
      created_at: now, updated_at: now,
    }));
  }
  if (process.env.VT_BENCH_BUNDLED) {
    await symlink(path.join(root, "runtime"), path.join(entry, "runtime"), process.platform === "win32" ? "junction" : "dir");
  }
  await writeFile(path.join(entry, "package.json"), JSON.stringify({
    ...JSON.parse(await readFile(path.join(root, "package.json"), "utf8")),
    main: "index.cjs",
  }));
  await writeFile(path.join(entry, "index.cjs"), `
    const { app, dialog } = require("electron");
    // No human can interact with this hidden disposable profile. A warning
    // invalidates the sample instead of leaving an invisible modal open.
    dialog.showMessageBox = async options => {
      console.error("Unexpected benchmark dialog", options.message);
      app.exit(1);
    };
    const elapsed = () => Date.now() - Number(process.env.VT_BENCH_START);
    const times = { main: elapsed() };
    const { BackendManager } = require(${JSON.stringify(path.join(root, "dist/backend-manager.js"))});
    const start = BackendManager.prototype.start;
    BackendManager.prototype.start = async function (...args) {
      times.backendStart = elapsed();
      const result = await start.apply(this, args);
      times.healthy = elapsed();
      return result;
    };
    const delay = Number(process.env.VT_BENCH_CREDENTIAL_MS || 0);
    if (delay && process.platform !== "darwin") {
      const { SecureCredentialStore } = require(${JSON.stringify(path.join(root,"dist/secure-credentials.js"))});
      const initialize = SecureCredentialStore.prototype.initialize;
      SecureCredentialStore.prototype.initialize = async function (...args) {
        await new Promise(resolve => setTimeout(resolve, delay));
        return initialize.apply(this, args);
      };
    }
    app.on("browser-window-created", (_, window) => {
      times.window = elapsed();
      const page = window.webContents;
      // Resource Timing can omit scripts served over Electron's custom scheme.
      const scripts = new Set();
      const completed = [];
      page.session.webRequest.onCompleted(({ url, resourceType }) => {
        if (!url.startsWith("vibe-app://app/")) return;
        const pathname = new URL(url).pathname;
        completed.push(pathname);
        if (resourceType === "script") scripts.add(pathname);
      });
      page.setBackgroundThrottling(false);
      page.on("did-finish-load", async () => {
        if (!page.getURL().startsWith("vibe-app://app/")) return;
        times.document = elapsed();
        // Hidden-window timers can be clamped for a second. Observe the
        // controls themselves and verify the draft survives service startup.
        const waitFor = selector => page.executeJavaScript(
          'new Promise(resolve => {' +
          '  const observer = new MutationObserver(check);' +
          '  function check() { if (document.querySelector(' + JSON.stringify(selector) + ')) {' +
          '    observer.disconnect(); resolve(true);' +
          '  }}' +
          '  observer.observe(document, { childList:true, subtree:true, attributes:true, attributeFilter:["disabled"] });' +
          '  check();' +
          '})'
        );
        const history = process.env.VT_BENCH_HISTORY && waitFor('#sidebar-sessions [title="Startup history"]').then(async () => {
          times.historyVisible = elapsed();
          times.historyPhase = await page.executeJavaScript('document.querySelector("#sidebar-sessions").dataset.phase');
        });
        const composer = waitFor("form textarea:enabled").then(async () => {
          times.composer = elapsed();
          await page.executeJavaScript('document.querySelector("form textarea:enabled").focus()');
          await page.insertText("benchmark");
          if (await page.executeJavaScript("document.activeElement.value") !== "benchmark") throw Error("Input failed");
          times.input = elapsed();
          await waitFor("form .composer-send:enabled");
          times.sendEnabled = elapsed();
          if (await page.executeJavaScript('document.querySelector("form textarea").value') !== "benchmark") {
            throw Error("Startup lost the draft");
          }
        });
        const sessions = page.executeJavaScript(
          'fetch("/sessions").then(async r => r.ok && Array.isArray(await r.json()))'
        ).then(ok => { if (!ok) throw Error("Session request failed"); times.sessions = elapsed(); });
        await Promise.all([composer, sessions, history]);
        const ticket = await page.executeJavaScript(
          'fetch("/auth/sse-ticket", { method: "POST" }).then(r => r.status)'
        );
        if (ticket !== 200) throw Error("Authenticated POST failed: " + ticket);
        const paths = await page.executeJavaScript(
          'performance.getEntriesByType("resource").map(entry => new URL(entry.name).pathname)'
        );
        // Two explicit session probes (benchmark and parent-death smoke), one UI read.
        for (const [path, limit] of [["/sessions", 3], ["/settings/llm", 1], ["/live/status", 1]]) {
          const count = Math.max(...[paths, completed].map(list => list.filter(p => p === path).length));
          if (count > limit) throw Error("Startup request budget " + path + ": " + count);
        }
        if (!completed.includes("/sessions")) throw Error("Session probe was not observed");
        if (!scripts.size) throw Error("No startup scripts observed");
        const frontend = require("node:path").resolve(app.getAppPath(), "../../frontend/dist");
        times.startupScripts = {
          count: scripts.size,
          bytes: [...scripts].reduce((total, name) => total +
            require("node:fs").statSync(require("node:path").join(frontend, name)).size, 0),
        };
        if (process.env.VT_BENCH_STREAM) {
          times.stream = await page.executeJavaScript(${JSON.stringify("(" + rendererStress.toString() + ")()")});
        }
        if (process.env.VT_BENCH_NAV) {
          times.navigation = await page.executeJavaScript(${JSON.stringify("(" + rendererNavigation.toString() + ")()")});
        }
        console.log(JSON.stringify(times));
        app.quit();
      });
    });
    process.on("unhandledRejection", error => {
      console.error(error);
      app.quit();
    });
    setTimeout(() => app.quit(), 185000).unref();
    require(${JSON.stringify(path.join(root, "dist/main.js"))});
  `);
  const args = process.platform === "darwin" ? ["--use-mock-keychain", "--user-data-dir=" + path.join(home, "profile"), entry] : [entry];
  const child = spawn(electron, args, {
    cwd: root,
    env: {
      ...process.env, HOME: home, USERPROFILE: home, VIBE_TRADING_HOME: home,
      VIBE_TRADING_DESKTOP_TEST_USER_DATA: path.join(home, "profile"),
      VIBE_TRADING_DESKTOP_PARENT_DEATH_SMOKE_FILE: path.join(home, "ready.json"),
      VT_BENCH_START: String(Date.now()),
    },
    stdio: ["ignore", "pipe", "inherit"],
  });
  let output = "";
  child.stdout.on("data", data => { output += data; });
  const deadline = setTimeout(() => child.kill("SIGKILL"), 210000);
  child.once("exit", () => clearTimeout(deadline));
  const [status] = await once(child, "exit");
  const result = output.split("\n").find(line => line.startsWith('{"main":'));
  if (status !== 0 || !result) throw Error("Startup benchmark did not finish");
  const { startupScripts, ...times } = JSON.parse(result);
  console.log("Milliseconds since launch", times);
  console.log("Unique startup scripts on disk", startupScripts);
} finally {
  await rm(entry, { recursive: true, force: true });
  await rm(home, { recursive: true, force: true });
}
