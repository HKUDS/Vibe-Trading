// Verify the signed app and legacy files in an isolated test profile.
// Keep the system Keychain and the user’s provider settings out of this test.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { execFileSync, spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

const app = path.resolve(process.argv[2]);
const fresh = process.env.VT_BENCH_FRESH_APP === "1";
execFileSync("/usr/bin/codesign", ["--verify", "--deep", "--strict", app]);
const home = await mkdtemp(path.join(os.tmpdir(), "vt-keychain-"));
const profile = path.join(home, "profile");
const config = path.join(home, ".vibe-trading", ".env");
const vault = path.join(profile, "credentials.v1.json");
const fixture = randomUUID();
const environment = { HOME: home, USERPROFILE: home, VIBE_TRADING_HOME: home, PATH: "/usr/bin:/bin:/usr/sbin:/sbin",
  TMPDIR: os.tmpdir(), VIBE_TRADING_DESKTOP_TEST_USER_DATA: profile };
const alive = pid => { try { process.kill(pid, 0); return true; } catch { return false; } };
async function launch(n) {
  // Include the entire Electron framework in each cold sample. Preserve
  // framework symlinks and keep the user's installed application untouched.
  const target = fresh ? path.join(home, "copy-" + n, path.basename(app)) : app;
  if (fresh) {
    await mkdir(path.dirname(target));
    execFileSync("/bin/cp", ["-cR", app, target]);
  }
  const executable = path.join(target, "Contents/MacOS", path.basename(app, ".app"));
  const readyFile = path.join(home, "ready-" + n);
  const start = Date.now();
  const child = spawn(executable, ["--use-mock-keychain", "--user-data-dir=" + profile], {
    env: { ...environment, VT_BENCH_COMPOSER: "1", VIBE_TRADING_DESKTOP_PARENT_DEATH_SMOKE_FILE: readyFile },
    stdio: ["ignore", "ignore", "pipe"],
  });
  const spawnReturnedMs = Date.now() - start;
  const closed = once(child, "exit");
  let error = "";
  child.stderr.on("data", chunk => { error = (error + chunk).slice(-1600); });
  let record;
  try {
    while (Date.now() - start < 180000) {
      if (child.exitCode !== null || child.signalCode) throw Error("Launch failed: " + error);
      try {
        record = JSON.parse(await readFile(readyFile, "utf8"));
        break;
      } catch (e) {
        if (e.code !== "ENOENT" && !(e instanceof SyntaxError)) throw e;
        await sleep(100);
      }
    }
    assert.equal(record?.mainPid, child.pid, "Renderer and session readiness timed out");
    const ms = Object.fromEntries(Object.entries(record.milestones ?? {}).map(([name, t]) => [name, t - start]));
    if (fresh) assert.ok(record.mainAt && ms.sessions >= ms.ready && ms.sessions >= ms.interactive);
    assert.ok(record.entryAt <= record.mainAt && ms.sendEnabled >= ms.input && ms.sendEnabled >= ms.ready,
      "Missing draft, enabled send button or backend readiness");
    const entryMs = record.entryAt - start;
    console.log(JSON.stringify({ launch: n, fresh, start, spawnReturnedMs, entryMs,
      backendMs: ms.ready - ms.backend, entryToSendMs: ms.sendEnabled - entryMs,
      mainMs: record.mainAt && record.mainAt - start,
      ms, pythonCpuMs: record.pythonCpuMs, readyMs: ms.sessions ?? Date.now() - start, authenticated: true }));
  } finally {
    if (child.pid && alive(child.pid)) child.kill("SIGKILL");
    await closed;
    if (record) {
      for (let i = 0; i < 200 && alive(record.backendPid); i++) await sleep(100);
      assert.equal(alive(record.backendPid), false);
      if (fresh) await rm(path.dirname(target), { recursive: true, force: true });
    }
  }
}
try {
  await mkdir(path.dirname(config), { recursive: true });
  await writeFile(config, "TUSHARE_TOKEN=" + fixture + "\n", { mode: 0o600 });
  await mkdir(profile, { recursive: true });
  // Any attempt to initialize the legacy vault would fail immediately.
  const legacy = JSON.stringify({ version: 1, values: { TUSHARE_TOKEN: "invalid-test-ciphertext" } });
  await writeFile(vault, legacy, { mode: 0o600 });
  for (const n of [1, 2, 3]) {
    await launch(n);
    assert.ok((await readFile(config, "utf8")) === "TUSHARE_TOKEN=" + fixture + "\n", "Unexpected dotenv migration");
    assert.ok((await readFile(vault, "utf8")) === legacy, "Legacy vault changed");
  }
  execFileSync("/usr/bin/codesign", ["--verify", "--deep", "--strict", app]);
  console.log("Three launches with unreadable legacy credentials, unchanged CLI configuration, valid signature");
} finally {
  await rm(home, { recursive: true, force: true });
}
