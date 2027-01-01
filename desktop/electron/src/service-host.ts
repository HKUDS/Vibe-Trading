// One owner per child. Navigation, activation and window visibility never start a service.
export type Phase = "idle" | "stopping" | "recovery" | "credentials" | "backend" | "ready" | "failed";
export type ServiceState = { phase: Phase; revision: number; error?: string };
interface Child {
  running: boolean;
  processId?: number;
  start(signal: AbortSignal): Promise<string>;
  stopForUpdate(): Promise<unknown>;
}
interface Hooks {
  recover(): Promise<void>;
  prepare(): Promise<(onExit: (message: string) => void) => Child>;
  healthy(): Promise<void>;
  publish(state: ServiceState): void;
}

export class ServiceHost {
  private child?: Child;
  private address?: string;
  private operation?: Promise<boolean>;
  private startup?: AbortController;
  private closing = false;
  state: ServiceState = { phase: "idle", revision: 0 };
  constructor(private hooks: Hooks) {}

  get pid() { return this.child?.processId; }
  get online() { return this.state.phase === "ready" && this.child?.running ? this.address : undefined; }
  get busy() { return !!this.operation; }

  async waitUntilReady() {
    await this.operation;
    return Boolean(this.online);
  }

  async route(request: Request) {
    if (this.online) return this.online;
    // A deferred mutation could execute long after the user had given up.
    if (request.method !== "GET" && request.method !== "HEAD" &&
        !(request.method === "POST" && new URL(request.url).pathname === "/auth/sse-ticket")) return;
    const attempt = this.operation;
    if (attempt && await attempt) return this.online;
  }

  private transition(phase: Phase, error?: string) {
    this.state = { phase, revision: this.state.revision + 1, error };
    this.hooks.publish(this.state);
  }

  start(replace = false): Promise<boolean> {
    if (this.closing) return Promise.resolve(false);
    if (this.operation) return this.operation;
    if (!replace && this.online) return Promise.resolve(true);
    this.startup = new AbortController();
    this.operation = this.launch(this.startup.signal).catch(async error => {
      if (this.child && !this.closing && this.state.phase === "backend") {
        try { await this.child.stopForUpdate(); this.child = undefined; }
        catch { /* Keep ownership until a verified stop succeeds. */ }
      }
      if (!this.closing) this.transition("failed", error instanceof Error ? error.message : String(error));
      return false;
    }).finally(() => { this.operation = undefined; this.startup = undefined; });
    return this.operation;
  }

  private async launch(signal: AbortSignal) {
    if (this.child) await this.release();
    if (this.closing) return false;
    this.transition("recovery");
    await this.hooks.recover();
    if (this.closing) return false;
    this.transition("credentials");
    const create = await this.hooks.prepare();
    if (this.closing) return false;
    this.transition("backend");
    let failure: string | undefined;
    const child = create(message => {
      if (child !== this.child || this.closing || this.state.phase === "stopping") return;
      failure = message;
      if (this.state.phase === "ready") this.transition("failed", message);
    });
    this.child = child;
    this.address = await child.start(signal);
    if (this.closing) return false;
    await this.hooks.healthy();
    if (this.closing) return false;
    if (failure || !child.running) throw Error(failure ?? "Service unavailable");
    this.transition("ready");
    return true;
  }

  private async release() {
    this.transition("stopping");
    await this.child?.stopForUpdate();
    this.child = undefined;
    this.address = undefined;
  }

  async stop(permanent = true) {
    this.closing = true;
    this.startup?.abort();
    try {
      await this.operation;
      await this.release();
      this.transition("idle");
      this.closing = permanent;
    } catch (error) {
      this.closing = false;
      this.transition("failed", String(error));
      throw error;
    }
  }
}
