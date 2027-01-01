// Isolated real Electron launch. Fail backend startup once and hammer retry.
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import electron from "electron";

const root = fileURLToPath(new URL("../", import.meta.url));
const home = await mkdtemp(path.join(os.tmpdir(), "vibe-recovery-"));
const entry = await mkdtemp(path.join(root, "../.recovery-"));
try {
  if (process.env.VT_BENCH_BUNDLED) {
    await symlink(path.join(root, "runtime"), path.join(entry, "runtime"), process.platform === "win32" ? "junction" : "dir");
  }
  await writeFile(path.join(entry, "package.json"), JSON.stringify({
    ...JSON.parse(await readFile(path.join(root, "package.json"), "utf8")), main: "index.cjs",
  }));
  await writeFile(path.join(entry, "index.cjs"), `
    const assert = require("node:assert/strict");
    const { app, BrowserWindow } = require("electron");
    const { BackendManager } = require(${JSON.stringify(path.join(root, "dist/backend-manager.js"))});
    let attempts = 0, launches = 0, failures = 0;
    const start = BackendManager.prototype.start;
    BackendManager.prototype.start = async function (...args) {
      if (++attempts === 1) throw Error("Synthetic startup failure");
      launches++;
      return start.apply(this, args);
    };
    app.on("browser-window-created", (_, window) => {
      window.show = window.focus = () => {};
      const page = window.webContents;
      page.on("did-finish-load", async () => {
        {
          assert.equal(++failures, 1);
          await page.executeJavaScript('new Promise(resolve => {const poll = () => document.querySelector("aside[data-service=failed]") && document.querySelector("textarea") ? resolve() : setTimeout(poll, 20); poll()})');
          assert.equal(launches, 0);
          assert.equal(await page.executeJavaScript('fetch("/sessions", {method:"POST"}).then(r => r.status)'), 503);
          await page.executeJavaScript('document.querySelector("textarea").focus()');
          await page.insertText("unsent draft");
          await page.executeJavaScript('for (let n=0;n<8;n++) window.vibeDesktop.retry()');
          assert.equal(await page.executeJavaScript('window.vibeDesktop.whenReady()'), true);
          assert.equal(await page.executeJavaScript('fetch("/sessions").then(r => r.status)'), 200);
          assert.equal(await page.executeJavaScript('document.querySelector("textarea").value'), "unsent draft");
          assert.equal(await page.executeJavaScript('!!document.querySelector("aside[data-service]")'), false);
          app.emit("second-instance");
          assert.equal(BrowserWindow.getAllWindows().length, 1);
          assert.equal(attempts, 2);
          assert.equal(launches, 1);
          console.log("recovery-ok");
          app.quit();
        }
      });
    });
    process.on("unhandledRejection", err => { console.error(err); app.quit(); });
    setTimeout(() => app.quit(), 190000).unref();
    require(${JSON.stringify(path.join(root, "dist/main.js"))});
  `);
  const child = spawn(electron, process.platform === "darwin" ? ["--use-mock-keychain", "--user-data-dir=" + path.join(home, "profile"), entry] : [entry], {
    cwd: root,
    env: { ...process.env, HOME: home, USERPROFILE: home, VIBE_TRADING_HOME: home,
      VIBE_TRADING_DESKTOP_TEST_USER_DATA: path.join(home, "profile") },
    stdio: ["ignore", "pipe", "inherit"],
  });
  let output = "";
  child.stdout.on("data", chunk => { output += chunk; });
  const [status] = await once(child, "exit");
  if (status !== 0 || !output.includes("recovery-ok")) throw Error("Recovery check failed");
  console.log("1 failure, 8 retries, 1 backend launch, 1 window, draft retained and premature write refused");
} finally {
  await rm(entry, { recursive: true, force: true });
  await rm(home, { recursive: true, force: true });
}
