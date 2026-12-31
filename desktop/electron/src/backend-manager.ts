import { serviceEnvironment } from "./backend-environment";
import { isProcessAlive } from "./process-alive";
import { errorText } from "./errors";
import { ChildProcess, spawn } from "node:child_process";
import {
  createWriteStream,
  existsSync,
  mkdirSync,
  readFileSync,
  WriteStream,
} from "node:fs";
import { get } from "node:http";
import { connect, createServer } from "node:net";
import path from "node:path";
import {
  DesktopMessages,
  formatDesktopMessage,
} from "./locales";

type BackendManagerOptions = {
  appPath: string;
  resourcesPath: string;
  allowSourceDiscovery: boolean;
  logDirectory: string;
  apiAuthKey: string;
  messages: DesktopMessages;
  credentialEnvironment?: NodeJS.ProcessEnv;
  shutdownEvidenceTimeoutMilliseconds?: number;
  onStatus: (message: string) => void;
  onUnexpectedExit: (message: string) => void;
  onStartup?: (stage: string, at?: number, cpu?: number) => void;
  onHistory?: (rows: unknown[]) => void;
};

export type ResolvedBackend = {
  executable: string;
  prefixArguments: string[];
  includeServeCommand: boolean;
  bundledMac?: boolean;
};

export type BackendShutdownEvidence = {
  backendPid?: number;
  watchdogPid?: number;
  backendExited: boolean;
  watchdogExited: boolean;
  listenerClosed: boolean;
};

type BackendShutdownTarget = Pick<
  BackendShutdownEvidence,
  "backendPid" | "watchdogPid"
> & { baseUrl?: string };

export type BackendResolutionOptions = {
  appPath: string;
  resourcesPath: string;
  moduleDirectory?: string;
  allowSourceDiscovery: boolean;
  executableOverride?: string;
  pathEnvironment?: string;
};

type WatchdogMessage = {
  type: string;
  pid?: number;
  code?: number | null;
  signal?: NodeJS.Signals | null;
  message?: string;
  reason?: string;
};

export class BackendManager {
  private watchdog: ChildProcess | undefined;
  private bindSeen = false;
  private wakeProbe?: () => void;
  private watchdogError: Error | undefined;
  private backendPid: number | undefined;
  private baseUrl: string | undefined;
  private shutdownTarget: BackendShutdownTarget | undefined;
  private stopping = false;
  private logStream: WriteStream | undefined;
  private readonly recentOutput: string[] = [];

  constructor(private readonly options: BackendManagerOptions) {}

  async start(signal?: AbortSignal): Promise<string> {
    if (this.watchdog) throw new Error(this.options.messages.backendAlreadyRunning);
    this.stopping = false;
    this.bindSeen = false;
    this.watchdogError = undefined;
    const resolved = resolveBackend({
      appPath: this.options.appPath,
      resourcesPath: this.options.resourcesPath,
      moduleDirectory: __dirname,
      allowSourceDiscovery: this.options.allowSourceDiscovery,
      executableOverride: process.env.VIBE_TRADING_EXECUTABLE,
      pathEnvironment: process.env.PATH,
    });
    if (!resolved) throw new Error(this.options.messages.backendNotFound);
    const executable = resolved.executable;
    const port = await findFreePort(this.options.messages.portUnavailable);
    signal?.throwIfAborted();
    this.baseUrl = `http://127.0.0.1:${port}/`;
    mkdirSync(this.options.logDirectory, { recursive: true });
    const day = new Date().toISOString().slice(0, 10).replaceAll("-", "");
    this.logStream = createWriteStream(path.join(this.options.logDirectory, `desktop-${day}.log`), {
      flags: "a",
      encoding: "utf8",
    });
    this.writeLog(`\n[${new Date().toISOString()}] Starting ${executable} on 127.0.0.1:${port}`);

    const trace = resolved.bundledMac && this.options.onStartup;
    const backendArguments = [
      ...(trace ? pythonArguments(true, true) : resolved.prefixArguments),
      ...(resolved.includeServeCommand ? ["serve"] : []),
      "--host", "127.0.0.1", "--port", String(port),
    ];
    const gtkBin = path.join(path.dirname(executable), "gtk", "bin");
    const childEnvironment: NodeJS.ProcessEnv = {
      ...process.env,
      ...this.options.credentialEnvironment,
      API_AUTH_KEY: this.options.apiAuthKey,
      VIBE_TRADING_DESKTOP: "1",
      VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS: process.platform === "darwin" ? "0" : "1",
      // Bytecode writes under Contents/Resources would invalidate the bundle seal.
      PYTHONDONTWRITEBYTECODE: "1",
      PYTHONUTF8: "1",
      PYTHONUNBUFFERED: "1",
    };
    // Only the packaged macOS interpreter has a build-time plugin inventory.
    // Respect explicit overrides and external Python search paths.
    if (resolved.bundledMac && !childEnvironment.PYTHONPATH &&
        existsSync(path.resolve(executable, "../../no-pydantic-plugins"))) {
      childEnvironment.PYDANTIC_DISABLE_PLUGINS ??= "__all__";
    }
    if (existsSync(gtkBin)) {
      childEnvironment.PATH = `${gtkBin}${path.delimiter}${process.env.PATH ?? ""}`;
      childEnvironment.WEASYPRINT_DLL_DIRECTORIES = gtkBin;
    }

    this.options.onStartup?.("watchdogLaunch");
    const watchdog = resolved.bundledMac
      ? this.startMacWatchdog(executable, backendArguments, childEnvironment)
      : spawn(process.execPath, [path.join(__dirname, "backend-watchdog.js")], {
        // Windows cannot use a directory inside app.asar as cwd.
        cwd: this.options.resourcesPath,
        windowsHide: true,
        env: {
          ...childEnvironment,
          ELECTRON_RUN_AS_NODE: "1",
          VIBE_TRADING_DESKTOP_PARENT_PID: String(process.pid),
          VIBE_TRADING_DESKTOP_BACKEND_EXECUTABLE: executable,
          VIBE_TRADING_DESKTOP_BACKEND_ARGUMENTS: Buffer.from(
            JSON.stringify(backendArguments),
            "utf8",
          ).toString("base64url"),
          VIBE_TRADING_DESKTOP_BACKEND_CWD: path.dirname(executable),
        },
        stdio: ["ignore", "pipe", "pipe", "ipc"],
      });
    this.watchdog = watchdog;
    watchdog.stdout?.on("data", (chunk: Buffer) => this.capture("OUT", chunk));
    watchdog.stderr?.on("data", (chunk: Buffer) => this.capture("ERR", chunk));
    watchdog.on("message", (message: WatchdogMessage) => this.handleWatchdogMessage(message));
    watchdog.once("error", (error) => {
      this.watchdogError = error;
      this.wakeProbe?.();
      this.writeLog(`[WATCHDOG] ${error.stack ?? error.message}`);
    });
    watchdog.once("exit", (code, signal) => {
      this.wakeProbe?.();
      this.writeLog(`[WATCHDOG] exited code=${String(code)} signal=${String(signal)}`);
      if (!this.stopping) {
        this.options.onUnexpectedExit(formatDesktopMessage(
          this.options.messages.backendUnexpectedExit,
          { code: code ?? signal ?? "unknown" },
        ));
      }
    });

    this.options.onStatus(formatDesktopMessage(this.options.messages.backendStarting, { port }));
    await this.waitUntilHealthy(signal, resolved.bundledMac);
    this.options.onStatus(formatDesktopMessage(this.options.messages.backendReady, { port }));
    return this.baseUrl;
  }

  private startMacWatchdog(executable: string, args: string[], env: NodeJS.ProcessEnv) {
    const root = path.dirname(__dirname);
    const helper = path.join(path.basename(root) === "app.asar" ? root + ".unpacked" : root,
      "dist", "backend-watchdog-mac");
    const child = spawn(helper, [String(process.pid), executable, ...args], {
      cwd: path.dirname(executable), env: serviceEnvironment(env), stdio: ["pipe", "pipe", "pipe", "pipe", "pipe"],
    });
    // EOF on stdin is the owner-death signal. The preview never enters logs.
    child.stdin?.on("error", () => undefined);
    const collect = (index: 3 | 4, limit: number, accept: (data: string) => void) => {
      const pipe = child.stdio[index];
      if (!pipe || !("readable" in pipe)) return;
      let data = "";
      pipe.setEncoding("utf8");
      pipe.on("error", () => { data = ""; });
      pipe.on("data", chunk => {
        data += chunk;
        if (data.length > limit) { data = ""; pipe.destroy(); }
      });
      pipe.on("end", () => { if (data) accept(data); });
    };
    collect(4, 16, data => {
      const pid = Number(data);
      if (Number.isSafeInteger(pid) && pid > 1) this.handleWatchdogMessage({ type: "backend-started", pid });
    });
    collect(3, 256 * 1024, data => {
      try {
        const rows = JSON.parse(data);
        if (Array.isArray(rows) && !this.stopping) this.options.onHistory?.(rows);
      }
      catch { /* A partial preview falls back to HTTP. */ }
    });
    return child;
  }

  async stop(): Promise<BackendShutdownEvidence> {
    const watchdog = this.watchdog;
    const target = this.shutdownTarget ?? {
      backendPid: this.backendPid,
      watchdogPid: watchdog?.pid,
      baseUrl: this.baseUrl,
    };
    this.shutdownTarget = target;
    this.stopping = true;
    if (watchdog && isRunning(watchdog) && target.baseUrl) {
      try {
        await fetch(new URL("system/shutdown", target.baseUrl), {
          method: "POST",
          headers: { Authorization: `Bearer ${this.options.apiAuthKey}` },
          signal: AbortSignal.timeout(2_000),
        });
      } catch (error) {
        this.writeLog(`[SHUTDOWN] graceful request failed: ${errorText(error)}`);
      }
    }

    if (watchdog && isRunning(watchdog)) {
      await Promise.race([waitForExit(watchdog), delay(3_000)]);
    }
    if (watchdog && isRunning(watchdog)) {
      this.writeLog(`[SHUTDOWN] asking watchdog to terminate backend pid=${String(target.backendPid)}`);
      try {
        if (watchdog.stdin) watchdog.stdin.end();
        else watchdog.send({ type: "terminate-backend" });
      } catch (error) {
        this.writeLog(`[SHUTDOWN] watchdog IPC failed: ${errorText(error)}`);
      }
      await Promise.race([waitForExit(watchdog), delay(5_000)]);
    }
    if (watchdog && isRunning(watchdog) && target.watchdogPid) {
      this.writeLog(`[SHUTDOWN] terminating watchdog tree pid=${target.watchdogPid}`);
      await runTaskkill(target.watchdogPid);
    }

    const evidence = await waitForShutdownEvidence(
      target.backendPid,
      target.watchdogPid,
      target.baseUrl,
      this.options.shutdownEvidenceTimeoutMilliseconds ?? 5_000,
    );
    if (!isCompleteShutdownEvidence(evidence)) {
      this.writeLog(`[SHUTDOWN] incomplete evidence ${JSON.stringify(evidence)}`);
      return evidence;
    }

    this.shutdownTarget = undefined;
    this.watchdog = undefined;
    this.watchdogError = undefined;
    this.backendPid = undefined;
    this.baseUrl = undefined;
    await new Promise<void>((resolve) => this.logStream?.end(resolve) ?? resolve());
    this.logStream = undefined;
    return evidence;
  }

  async stopForUpdate(): Promise<BackendShutdownEvidence> {
    const evidence = await this.stop();
    if (!isCompleteShutdownEvidence(evidence)) {
      throw new Error(`Owned backend shutdown could not be verified: ${JSON.stringify(evidence)}`);
    }
    return evidence;
  }

  get running(): boolean {
    return !this.stopping && !!this.watchdog && isRunning(this.watchdog);
  }

  get url(): string | undefined {
    return this.baseUrl;
  }

  get processId(): number | undefined {
    return this.backendPid;
  }

  private handleWatchdogMessage(message: WatchdogMessage): void {
    switch (message?.type) {
      case "backend-started":
        if (typeof message.pid === "number") {
          this.options.onStartup?.("pythonSpawned");
          this.backendPid = message.pid;
          this.writeLog(`[WATCHDOG] backend started pid=${message.pid}`);
        }
        break;
      case "backend-error":
        this.writeLog(`[WATCHDOG] backend error: ${message.message ?? "unknown"}`);
        break;
      case "backend-exited":
        this.writeLog(
          `[WATCHDOG] backend exited code=${String(message.code)} signal=${String(message.signal)}`,
        );
        break;
      case "watchdog-terminating":
        this.writeLog(`[WATCHDOG] terminating backend reason=${message.reason ?? "unknown"}`);
        break;
      default:
        break;
    }
  }

  private async waitForProbe(ms: number, signal?: AbortSignal): Promise<void> {
    signal?.throwIfAborted();
    await new Promise<void>(resolve => {
      const wake = () => {
        clearTimeout(timer);
        signal?.removeEventListener("abort", wake);
        this.wakeProbe = undefined;
        resolve();
      };
      const timer = setTimeout(wake, ms);
      this.wakeProbe = wake;
      signal?.addEventListener("abort", wake, { once: true });
    });
  }

  private probe(url: URL, signal?: AbortSignal): Promise<boolean> {
    // A loopback probe never needs redirects, proxy discovery or a connection pool.
    const timeout = AbortSignal.timeout(2_000);
    return new Promise(resolve => {
      get(url, {
        agent: false,
        headers: { Authorization: `Bearer ${this.options.apiAuthKey}` },
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      }, response => {
        response.resume();
        const status = response.statusCode ?? 0;
        response.on("error", () => resolve(false));
        response.on("end", () => resolve(response.complete && (url.pathname === "/_desktop/ready" ? status === 204 : status >= 200 && status < 300)));
      }).on("error", () => resolve(false));
    });
  }

  private async waitUntilHealthy(signal?: AbortSignal, expectBind = false): Promise<void> {
    if (!this.watchdog || !this.baseUrl) throw new Error(this.options.messages.backendNotStarted);
    const deadline = Date.now() + 180_000;
    // Packaged Uvicorn announces bind. Avoid competing with Python and the
    // renderer on every retry. Missing or split stderr still gets a timed probe.
    if (expectBind && !this.bindSeen && !this.watchdogError && isRunning(this.watchdog)) {
      await this.waitForProbe(1_000, signal);
    }
    while (Date.now() < deadline) {
      signal?.throwIfAborted();
      if (this.watchdogError) throw this.watchdogError;
      if (!isRunning(this.watchdog)) {
        throw new Error(formatDesktopMessage(this.options.messages.backendExitedEarly, {
          code: this.watchdog.exitCode ?? this.watchdog.signalCode ?? "unknown",
          details: this.tail(),
        }));
      }
      const alreadyBound = this.bindSeen;
      try {
        if (await this.probe(new URL(expectBind ? "_desktop/ready" : "live", this.baseUrl), signal)) return;
      } catch {
        // The loopback socket is not accepting connections yet.
      }
      // Handle the bind racing an in-flight connection refusal as well as
      // one arriving during the backoff. Only the first bind can skip a wait.
      if (!alreadyBound && this.bindSeen) continue;
      // A bind notification can arrive just after a failed connection. It
      // only wakes the next authenticated probe, never authorizes a request.
      await this.waitForProbe(100, signal);
    }
    throw new Error(formatDesktopMessage(this.options.messages.backendHealthTimeout, {
      details: this.tail(),
    }));
  }

  private capture(stream: "OUT" | "ERR", chunk: Buffer): void {
    for (const line of chunk.toString("utf8").split(/\r?\n/u)) {
      if (!line.trim()) continue;
      if (stream === "ERR" && !this.bindSeen && line.includes("Uvicorn running on ")) {
        this.bindSeen = true;
        this.options.onStartup?.("listening");
        this.wakeProbe?.();
      }
      if (this.options.onStartup && stream === "ERR") {
        const event = /^VT_BOOT (python|historyStarted|httpStack|apiImported) (\d{13}) (\d{1,9})$/u.exec(line);
        if (event) this.options.onStartup(event[1], Number(event[2]), Number(event[3]));
      }
      const formatted = `[${new Date().toISOString()}] [${stream}] ${line}`;
      this.recentOutput.push(formatted);
      if (this.recentOutput.length > 80) this.recentOutput.shift();
      this.writeLog(formatted);
    }
  }

  private tail(): string {
    return this.recentOutput.slice(-20).join("\n");
  }

  private writeLog(message: string): void {
    this.logStream?.write(`${message}\n`);
  }

}

const sourceProjectName = "vibe-trading-ai";

export function resolveBackend(options: BackendResolutionOptions): ResolvedBackend | undefined {
  const configured = options.executableOverride;
  if (configured && existsSync(configured)) return commandBackend(configured);

  for (const root of trustedPackagedRoots(options.appPath, options.resourcesPath)) {
    const resolved = resolvePackagedBackend(root);
    if (resolved) return resolved;
  }

  if (options.allowSourceDiscovery) {
    const sourceRoots = new Set<string>();
    for (const start of [options.appPath, options.moduleDirectory]) {
      if (!start) continue;
      const sourceRoot = findMarkedSourceRoot(start);
      if (sourceRoot) sourceRoots.add(sourceRoot);
    }
    for (const sourceRoot of sourceRoots) {
      const python = path.join(sourceRoot, ".venv", "bin", "python");
      if (process.platform !== "win32" && existsSync(python)) return pythonBackend(python);
      const candidate = path.join(sourceRoot, ".venv", "Scripts", "vibe-trading.exe");
      if (existsSync(candidate)) return commandBackend(candidate);
    }
  }

  for (const rawEntry of (options.pathEnvironment ?? "").split(path.delimiter)) {
    const entry = rawEntry.replaceAll('"', "").trim();
    if (!entry) continue;
    const unix = path.join(entry, "vibe-trading");
    if (process.platform !== "win32" && existsSync(unix)) return commandBackend(unix);
    const candidate = path.join(entry, "vibe-trading.exe");
    if (existsSync(candidate)) return commandBackend(candidate);
  }
  return undefined;
}

function trustedPackagedRoots(appPath: string, resourcesPath: string): string[] {
  return [...new Set([
    path.resolve(appPath),
    path.resolve(resourcesPath),
    path.resolve(resourcesPath, "app"),
    path.resolve(resourcesPath, "resources"),
  ])];
}

function pythonBackend(executable: string, preview = false): ResolvedBackend {
  return {
    executable: path.resolve(executable),
    bundledMac: preview,
    prefixArguments: pythonArguments(preview, false),
    includeServeCommand: false,
  };
}

function pythonArguments(preview: boolean, trace: boolean): string[] {
  // Stamp the work in Python. A busy BrowserWindow can delay stderr delivery.
  const mark = (stage: string) => trace ? [
    `sys.stderr.write(f"VT_BOOT ${stage} {time.time_ns() // 1000000} {time.process_time_ns() // 1000000}\\n")`,
  ] : [];
  return ["-c", [
    ...(preview ? [
      ...(trace ? ["import sys, time"] : []),
      ...mark("python"),
      "try:",
      "    from src.api.desktop_history import start_preview",
      "    start_preview(3)",
      "except (ImportError, OSError, RuntimeError):",
      "    pass", // A previous runtime or a closed pipe still supports HTTP.
      ...mark("historyStarted"),
      "try:",
      "    from src.api.desktop_boot import prepare_server",
      "except ModuleNotFoundError as exc:",
      "    if exc.name != 'src.api.desktop_boot': raise",
      "else:",
      "    prepare_server()",
      ...mark("httpStack"),
    ] : []),
    "import api_server",
    ...mark("apiImported"),
    "raise SystemExit(api_server.serve_main())",
  ].join("\n")];
}

function resolvePackagedBackend(root: string): ResolvedBackend | undefined {
  for (const parent of [root, path.join(root, "runtime")]) {
    const bin = path.join(parent, "backend");
    const unix = path.join(bin, "bin", "python3.12");
    if (process.platform !== "win32" && existsSync(unix)) return pythonBackend(unix, process.platform === "darwin");
    const windows = path.join(bin, "python.exe");
    if (existsSync(windows)) return pythonBackend(windows);
  }
  for (const candidate of [
    path.join(root, "backend", "Scripts", "vibe-trading.exe"),
    path.join(root, "runtime", "Scripts", "vibe-trading.exe"),
  ]) {
    if (existsSync(candidate)) return commandBackend(candidate);
  }
  return undefined;
}

function findMarkedSourceRoot(start: string): string | undefined {
  let current = path.resolve(start);
  while (true) {
    const parent = path.dirname(current);
    if (parent === current) return undefined;
    if (isVibeTradingProject(path.join(current, "pyproject.toml"))) return current;
    current = parent;
  }
}

function isVibeTradingProject(markerPath: string): boolean {
  if (!existsSync(markerPath)) return false;
  try {
    let inProjectSection = false;
    for (const rawLine of readFileSync(markerPath, "utf8").split(/\r?\n/u)) {
      const line = rawLine.trim();
      if (/^\[[^\]]+\]$/u.test(line)) {
        inProjectSection = line === "[project]";
        continue;
      }
      if (!inProjectSection) continue;
      const name = /^name\s*=\s*(["'])([^"']+)\1(?:\s*#.*)?$/u.exec(line)?.[2];
      if (name) return name === sourceProjectName;
    }
  } catch {
    return false;
  }
  return false;
}

function commandBackend(executable: string): ResolvedBackend {
  return {
    executable: path.resolve(executable),
    prefixArguments: [],
    includeServeCommand: true,
  };
}

function findFreePort(errorMessage: string): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.unref();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      if (!address || typeof address === "string") {
        server.close();
        reject(new Error(errorMessage));
        return;
      }
      const port = address.port;
      server.close((error) => (error ? reject(error) : resolve(port)));
    });
  });
}

function isRunning(child: ChildProcess): boolean {
  return child.exitCode === null && child.signalCode === null;
}

function waitForExit(child: ChildProcess): Promise<void> {
  if (!isRunning(child)) return Promise.resolve();
  return new Promise((resolve) => child.once("exit", () => resolve()));
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

async function waitForShutdownEvidence(
  backendPid: number | undefined,
  watchdogPid: number | undefined,
  baseUrl: string | undefined,
  timeoutMilliseconds: number,
): Promise<BackendShutdownEvidence> {
  const deadline = Date.now() + timeoutMilliseconds;
  let evidence = await shutdownEvidence(backendPid, watchdogPid, baseUrl);
  while (
    Date.now() < deadline &&
    !isCompleteShutdownEvidence(evidence)
  ) {
    await delay(100);
    evidence = await shutdownEvidence(backendPid, watchdogPid, baseUrl);
  }
  return evidence;
}

async function shutdownEvidence(
  backendPid: number | undefined,
  watchdogPid: number | undefined,
  baseUrl: string | undefined,
): Promise<BackendShutdownEvidence> {
  return {
    backendPid,
    watchdogPid,
    backendExited: !backendPid || !isProcessAlive(backendPid),
    watchdogExited: !watchdogPid || !isProcessAlive(watchdogPid),
    listenerClosed: !baseUrl || await listenerIsClosed(baseUrl),
  };
}

function isCompleteShutdownEvidence(evidence: BackendShutdownEvidence): boolean {
  return evidence.backendExited && evidence.watchdogExited && evidence.listenerClosed;
}

async function listenerIsClosed(baseUrl: string): Promise<boolean> {
  let endpoint: URL;
  try {
    endpoint = new URL(baseUrl);
  } catch {
    return false;
  }
  const port = Number(endpoint.port);
  if (!Number.isSafeInteger(port) || port <= 0 || port > 65_535) return false;
  return new Promise((resolve) => {
    const socket = connect({ host: endpoint.hostname, port });
    let settled = false;
    const finish = (closed: boolean): void => {
      if (settled) return;
      settled = true;
      socket.destroy();
      resolve(closed);
    };
    socket.setTimeout(500, () => finish(false));
    socket.once("connect", () => finish(false));
    socket.once("error", (error: NodeJS.ErrnoException) => {
      // Only an explicit loopback refusal proves that no listener accepted the
      // connection. Timeouts and other socket failures stay fail-closed.
      finish(error.code === "ECONNREFUSED");
    });
  });
}

function runTaskkill(pid: number): Promise<void> {
  if (process.platform !== "win32") {
    try {
      process.kill(pid, "SIGKILL");
    } catch {
      // The watchdog has already exited.
    }
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    const killer = spawn("taskkill.exe", ["/PID", String(pid), "/T", "/F"], {
      windowsHide: true,
      stdio: "ignore",
    });
    killer.once("exit", () => resolve());
    killer.once("error", () => resolve());
  });
}
