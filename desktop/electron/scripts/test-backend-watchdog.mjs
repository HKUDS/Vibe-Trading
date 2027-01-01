import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

if (process.platform === "win32") {
  console.log("POSIX backend tree tests skipped on Windows; use smoke:parent-death.");
  process.exit(0);
}

const desktopRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const directory = await mkdtemp(path.join(os.tmpdir(), "vibe-watchdog-tree-"));
const fixture = path.join(directory, "backend.cjs");
await writeFile(fixture, `
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const directory = process.argv[2];
const role = process.argv[3];
if (role === 'backend') {
  for (const name of ['worker', ...(process.argv[4] === 'detached' ? ['detached'] : [])]) {
    const child = spawn(process.execPath, [__filename, directory, name], {
      detached: name === 'detached', stdio: 'ignore',
    });
    child.unref();
  }
  setInterval(() => { if (fs.existsSync(path.join(directory, 'exit'))) process.exit(0); }, 20);
} else if (role === 'detached') {
  const child = spawn(process.execPath, [__filename, directory, 'grandchild'], {
    detached: true, stdio: 'ignore',
  });
  child.unref();
}
fs.writeFileSync(path.join(directory, role + '.tmp'), JSON.stringify({ pid: process.pid }));
fs.renameSync(path.join(directory, role + '.tmp'), path.join(directory, role + '.json'));
setInterval(() => {}, 1000);
`);
const unrelated = spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { stdio: "ignore" });
await new Promise((resolve, reject) => {
  unrelated.once("spawn", resolve);
  unrelated.once("error", reject);
});

try {
  if (process.platform === "darwin") {
    const helper = path.join(desktopRoot, "dist/backend-watchdog-mac");
    const marker = path.join(directory, "unexpected-start");
    for (const [owner, command, args] of [
      [unrelated.pid, "/usr/bin/touch", [marker]],
      [process.pid, path.join(directory, "missing"), []],
    ]) {
      const run = spawnSync(helper, [String(owner), command, ...args], {
        stdio: ["pipe", "ignore", "pipe", "pipe", "pipe"], timeout: 5000,
      });
      assert.ifError(run.error);
      assert.equal(run.status, 1, "Wrong parent and missing executable must fail closed");
      assert.equal(run.output[4].length, 0, "No service PID should be published");
    }
    await assert.rejects(readFile(marker), { code: "ENOENT" });
  }
  const variants = process.platform === "darwin" ? ["node", "mac"] : ["node"];
  for (const variant of variants) {
    for (const mode of ["disconnect", "terminate", "backend-exit", "missing-ps"]) {
      await exercise(variant, mode);
    }
  }
  async function exercise(variant, mode) {
    const caseDirectory = path.join(directory, variant + "-" + mode);
    await mkdir(caseDirectory);
    const roles = mode === "backend-exit" || mode === "missing-ps"
      ? ["backend", "worker"] : ["backend", "worker", "detached", "grandchild"];
    const captured = [];
    const watchdog = variant === "mac" ? spawn(path.join(desktopRoot, "dist/backend-watchdog-mac"), [
      String(process.pid), process.execPath, fixture, caseDirectory, "backend", roles.length > 2 ? "detached" : "ordinary",
    ], {
      cwd: caseDirectory,
      env: mode === "missing-ps" ? { ...process.env, PATH: caseDirectory } : process.env,
      stdio: ["pipe", "ignore", "pipe", "pipe", "pipe"],
    }) : spawn(process.execPath, [path.join(desktopRoot, "dist/backend-watchdog.js")], {
      cwd: desktopRoot,
      env: {
        ...process.env,
        ...(mode === "missing-ps" ? { PATH: caseDirectory } : {}),
        VIBE_TRADING_DESKTOP_PARENT_PID: String(process.pid),
        VIBE_TRADING_DESKTOP_BACKEND_EXECUTABLE: process.execPath,
        VIBE_TRADING_DESKTOP_BACKEND_CWD: caseDirectory,
        VIBE_TRADING_DESKTOP_BACKEND_ARGUMENTS: Buffer.from(JSON.stringify([
          fixture, caseDirectory, "backend", roles.length > 2 ? "detached" : "ordinary",
        ])).toString("base64url"),
      },
      stdio: ["ignore", "ignore", "pipe", "ipc"],
    });
    watchdog.stderr.on("data", (data) => captured.push(data.toString()));
    const known = [];
    let treeExited = false;
    try {
      for (const role of roles) {
        await waitFor(async () => {
          try {
            const entry = JSON.parse(await readFile(path.join(caseDirectory, role + ".json"), "utf8"));
            known.push(entry.pid);
            return true;
          } catch (error) {
            if (error.code === "ENOENT") return false;
            throw error;
          }
        }, 15_000, "backend fixture did not become ready");
      }
      assert.equal(new Set(known).size, roles.length);
      if (mode === "backend-exit") await writeFile(path.join(caseDirectory, "exit"), "");
      else if (variant === "mac") {
        if (mode === "disconnect") watchdog.stdin.end();
        else watchdog.kill("SIGTERM");
      } else if (mode === "disconnect") watchdog.disconnect();
      else watchdog.send({ type: "terminate-backend" });
      await waitFor(() => watchdog.exitCode !== null, 15_000, "watchdog stayed alive");
      assert.equal(watchdog.exitCode, 0, captured.join(""));
      await waitFor(() => known.every((pid) => !alive(pid)), 10_000,
        `backend descendants survived ${mode}: ${known.filter(alive)}`);
      treeExited = true;
      known.length = 0;
      assert.equal(alive(unrelated.pid), true, "unrelated process was terminated");
      console.log(`${variant} ${mode}: backend tree exited, unrelated process survived`);
    } finally {
      // If readiness failed partway through, still collect this fixture's own
      // remaining children before removing its records.
      if (!treeExited) {
        for (const role of roles) {
          try {
            const { pid } = JSON.parse(await readFile(path.join(caseDirectory, role + ".json"), "utf8"));
            if (!known.includes(pid)) known.push(pid);
          } catch (error) {
            if (error.code !== "ENOENT") throw error;
          }
        }
      }
      for (const pid of known.reverse()) stop(pid);
      if (watchdog.exitCode === null) watchdog.kill("SIGKILL");
      await waitFor(() => watchdog.exitCode !== null || watchdog.signalCode !== null, 5_000,
        "test watchdog could not be cleaned up");
    }
  }
} finally {
  unrelated.kill("SIGKILL");
  await waitFor(() => unrelated.exitCode !== null || unrelated.signalCode !== null, 5_000,
    "test sentinel could not be cleaned up");
  await rm(directory, { recursive: true, force: true });
}

function alive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    if (error.code === "ESRCH") return false;
    throw error;
  }
}

function stop(pid) {
  try { process.kill(pid, "SIGKILL"); } catch (error) {
    if (error.code !== "ESRCH") throw error;
  }
}

async function waitFor(predicate, milliseconds, errorMessage) {
  const deadline = Date.now() + milliseconds;
  while (Date.now() < deadline) {
    if (await predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  throw new Error(errorMessage);
}
