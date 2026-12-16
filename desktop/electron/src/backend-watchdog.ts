import { isProcessAlive } from "./process-alive";
import { ChildProcess, execFile, spawn } from "node:child_process";

type WatchdogCommand = {
  type: "terminate-backend";
};

const parentPid = parseRequiredPid(process.env.VIBE_TRADING_DESKTOP_PARENT_PID, "parent");
const executable = requireEnvironment("VIBE_TRADING_DESKTOP_BACKEND_EXECUTABLE");
const backendCwd = requireEnvironment("VIBE_TRADING_DESKTOP_BACKEND_CWD");
const backendArguments = parseArguments(
  requireEnvironment("VIBE_TRADING_DESKTOP_BACKEND_ARGUMENTS"),
);

if (!isProcessAlive(parentPid)) process.exit(0);

const backendEnvironment = { ...process.env };
for (const key of [
  "ELECTRON_RUN_AS_NODE",
  "VIBE_TRADING_DESKTOP_PARENT_PID",
  "VIBE_TRADING_DESKTOP_BACKEND_EXECUTABLE",
  "VIBE_TRADING_DESKTOP_BACKEND_ARGUMENTS",
  "VIBE_TRADING_DESKTOP_BACKEND_CWD",
  "VIBE_TRADING_DESKTOP_ELECTRON_EXECUTABLE",
  "VIBE_TRADING_DESKTOP_LOCALE",
  "VIBE_TRADING_DESKTOP_PARENT_DEATH_SMOKE_FILE",
  "VIBE_TRADING_DESKTOP_TEST_USER_DATA",
]) {
  delete backendEnvironment[key];
}

const backend = spawn(executable, backendArguments, {
  cwd: backendCwd,
  detached: process.platform !== "win32",
  windowsHide: true,
  env: backendEnvironment,
  stdio: ["ignore", "pipe", "pipe"],
});

backend.stdout?.pipe(process.stdout, { end: false });
backend.stderr?.pipe(process.stderr, { end: false });
process.stdout.on("error", () => undefined);
process.stderr.on("error", () => undefined);

let terminating = false;
let backendExited = false;
const parentMonitor = setInterval(() => {
  if (!isProcessAlive(parentPid)) void terminateBackend("parent-pid-exited");
}, 250);
parentMonitor.unref();

backend.once("spawn", () => {
  sendToParent({ type: "backend-started", pid: backend.pid });
  if (!process.connected || !isProcessAlive(parentPid)) {
    void terminateBackend("parent-unavailable-after-spawn");
  }
});

backend.once("error", (error) => {
  sendToParent({ type: "backend-error", message: error.message });
  clearInterval(parentMonitor);
  process.exit(1);
});

backend.once("exit", (code, signal) => {
  backendExited = true;
  clearInterval(parentMonitor);
  sendToParent({ type: "backend-exited", code, signal });
  if (!terminating) {
    if (process.platform === "win32") process.exit(code ?? 1);
    else void terminateBackend("backend-exited", code ?? 1);
  }
});

process.on("disconnect", () => {
  void terminateBackend("ipc-disconnected");
});

process.on("message", (message: WatchdogCommand) => {
  if (message?.type === "terminate-backend") {
    void terminateBackend("parent-requested");
  }
});

process.on("SIGTERM", () => {
  void terminateBackend("watchdog-sigterm");
});

process.on("SIGINT", () => {
  void terminateBackend("watchdog-sigint");
});

async function terminateBackend(reason: string, exitCode = 0): Promise<void> {
  if (terminating) return;
  terminating = true;
  clearInterval(parentMonitor);
  sendToParent({ type: "watchdog-terminating", reason });

  if (backend.pid && (process.platform !== "win32" || (!backendExited && backend.exitCode === null))) {
    await terminateProcessTree(backend);
  }
  if (!backendExited) {
    await Promise.race([waitForExit(backend), delay(5_000)]);
  }
  process.exit(exitCode);
}

async function terminateProcessTree(child: ChildProcess): Promise<void> {
  if (!child.pid) return;
  if (process.platform === "win32") {
    await new Promise<void>((resolve) => {
      const killer = spawn("taskkill.exe", ["/PID", String(child.pid), "/T", "/F"], {
        windowsHide: true,
        stdio: "ignore",
      });
      killer.once("exit", () => resolve());
      killer.once("error", () => resolve());
    });
    return;
  }
  // The backend owns its process group. Freeze it before inspecting PPIDs so
  // ordinary workers cannot fork while detached workers are being discovered.
  const rootPid = child.pid;
  if (rootPid <= 1) return;
  const frozen = new Map<number, ProcessIdentity>();
  let groupStopped = !backendExited && child.exitCode === null && signalPid(-rootPid, "SIGSTOP");
  try {
    let snapshot = await processSnapshot();
    // Any process now occupying an exited backend's PID is unrelated. Its new
    // process group may have the same number, so leave the entire group alone.
    if (backendExited && snapshot.has(rootPid)) {
      groupStopped = false;
      return;
    }
    if (snapshot.get(rootPid) && snapshot.get(rootPid)?.group !== rootPid) {
      groupStopped = false;
      return;
    }
    const deadline = Date.now() + 2_000;
    while (true) {
      const descendants = new Set<number>([rootPid]);
      let expanded = true;
      while (expanded) {
        expanded = false;
        for (const row of snapshot.values()) {
          const previous = frozen.get(row.pid);
          if (row.pid <= 1 || (previous && previous.started !== row.started)) continue;
          if ((row.group === rootPid || descendants.has(row.parent)) && !descendants.has(row.pid)) {
            descendants.add(row.pid);
            expanded = true;
          }
        }
      }
      let discovered = false;
      for (const pid of descendants) {
        const row = snapshot.get(pid);
        if (!row || frozen.has(pid)) continue;
        if (signalPid(pid, "SIGSTOP")) {
          frozen.set(pid, row);
          discovered = true;
        }
      }
      if (!discovered || Date.now() >= deadline) break;
      snapshot = await processSnapshot();
    }
  } catch (error) {
    console.error("Could not inspect the desktop backend process tree", error);
  } finally {
    // Check birth times before sending another signal to each captured PID.
    const current = await processSnapshot().catch(() => undefined);
    for (const row of [...frozen.values()].reverse()) {
      if (current?.get(row.pid)?.started === row.started) {
        if (!signalPid(row.pid, "SIGKILL")) signalPid(row.pid, "SIGCONT");
      } else if (!current) {
        // A failed second snapshot must not leave a captured worker suspended.
        signalPid(row.pid, "SIGCONT");
      }
    }
    // Also clean the private group when ps fails. A stopped group cannot create
    // a new unrelated owner, and this fallback never targets a shared group.
    const rootIdentity = frozen.get(rootPid);
    const currentRoot = current?.get(rootPid);
    if (currentRoot && rootIdentity && currentRoot.started !== rootIdentity.started) groupStopped = false;
    if (groupStopped) signalPid(-rootPid, "SIGKILL");
    else if (!backendExited && child.exitCode === null) child.kill("SIGKILL");
  }
}

type ProcessIdentity = { pid: number; parent: number; group: number; started: string };

function processSnapshot(): Promise<Map<number, ProcessIdentity>> {
  return new Promise((resolve, reject) => {
    execFile("ps", ["-axo", "pid=,ppid=,pgid=,lstart="], {
      timeout: 1_000, maxBuffer: 8 * 1024 * 1024, env: { ...process.env, LC_ALL: "C" },
    }, (error, output) => {
      if (error) return reject(error);
      const rows = new Map<number, ProcessIdentity>();
      for (const line of output.split("\n")) {
        const match = line.trim().match(/^(\d+)\s+(\d+)\s+(\d+)\s+(.+)$/u);
        if (match) {
          const [, pid, parent, group, started] = match;
          rows.set(Number(pid), { pid: Number(pid), parent: Number(parent), group: Number(group), started });
        }
      }
      resolve(rows);
    });
  });
}

function signalPid(pid: number, signal: NodeJS.Signals): boolean {
  try {
    process.kill(pid, signal);
    return true;
  } catch (error) {
    if ((error as NodeJS.ErrnoException)?.code !== "ESRCH") console.error(error);
    return false;
  }
}

function sendToParent(message: unknown): void {
  if (!process.connected) return;
  try {
    process.send?.(message);
  } catch {
    // The Electron main process can disappear between the connected check and send.
  }
}

function parseRequiredPid(rawValue: string | undefined, label: string): number {
  const value = Number(rawValue);
  if (!Number.isSafeInteger(value) || value <= 0) {
    throw new Error(`Invalid ${label} PID supplied to desktop backend watchdog`);
  }
  return value;
}

function parseArguments(encoded: string): string[] {
  const value: unknown = JSON.parse(Buffer.from(encoded, "base64url").toString("utf8"));
  if (!Array.isArray(value) || !value.every((item) => typeof item === "string")) {
    throw new Error("Invalid backend argument payload supplied to desktop backend watchdog");
  }
  return value;
}

function requireEnvironment(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`Missing ${name} for desktop backend watchdog`);
  return value;
}

function waitForExit(child: ChildProcess): Promise<void> {
  if (child.exitCode !== null) return Promise.resolve();
  return new Promise((resolve) => child.once("exit", () => resolve()));
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}
