import { app, safeStorage } from "electron";
import { createHash, randomBytes } from "node:crypto";
import { promises as fs } from "node:fs";
import os from "node:os";
import path from "node:path";
import type { DesktopMessages } from "./locales";

type CredentialFile = {
  version: 1;
  pendingProvider?: string;
  endpoints?: Record<string, string>;
  values: Record<string, string>;
};

// Bundled from agent/src/providers/llm_providers.json by copy-static.mjs.
const providers: {
  name: string;
  aliases?: string[];
  setup?: { key_placeholder?: string };
  backend?: string;
  base_url_env: string;
  default_base_url?: string;
  api_key_env?: string | null;
}[] = require("./llm_providers.json");
const ENV_CREDENTIALS = new Set([
  ...providers.flatMap((provider) => provider.api_key_env ? [provider.api_key_env] : []),
  "ANTHROPIC_AUTH_TOKEN",
  "TUSHARE_TOKEN",
  "GILDATA_TOKEN",
]);

const PLACEHOLDER_VALUES = new Set([
  "",
  "sk-or-v1-your-key-here",
  "sk-or-...here",
  "sk-xxx",
  "xxx",
  "gsk_xxx",
  "sk-ant-xxx",
  "nvapi-xxx",
  "sk-kimi-xxx",
  ...providers.map(p => p.setup?.key_placeholder?.toLowerCase() ?? ""),
  "your-tushare-token",
  "your-gildata-token",
]);

export type CredentialStatus = {
  available: boolean;
  configured: string[];
  migrated: string[];
};

export type SecureCredentialStoreOptions = {
  userDataDirectory?: string;
  homeDirectory?: string;
  messages?: Pick<
    DesktopMessages,
    | "credentialEncryptionUnavailable"
    | "credentialFileUnsupported"
    | "credentialKeyUnsupported"
  >;
};

const defaultMessages: NonNullable<SecureCredentialStoreOptions["messages"]> = {
  credentialEncryptionUnavailable: "Credential encryption is unavailable for this Windows user session.",
  credentialFileUnsupported: "The desktop credential file format is not supported.",
  credentialKeyUnsupported: "This credential key is not supported.",
};

export class SecureCredentialStore {
  private readonly filePath: string;
  private readonly homeDirectory: string;
  private readonly messages: NonNullable<SecureCredentialStoreOptions["messages"]>;
  private values: Record<string, string> = {};
  private migrated: string[] = [];
  private pendingProvider?: string;
  private endpoints: Record<string, string> = {};
  private writeQueue: Promise<unknown> = Promise.resolve();

  constructor(options: SecureCredentialStoreOptions = {}) {
    this.filePath = path.join(
      options.userDataDirectory ?? app.getPath("userData"),
      "credentials.v1.json",
    );
    this.homeDirectory = options.homeDirectory ?? os.homedir();
    this.messages = options.messages ?? defaultMessages;
  }

  private available(): boolean {
    return safeStorage.isEncryptionAvailable() &&
      (process.platform !== "linux" || safeStorage.getSelectedStorageBackend() !== "basic_text");
  }

  private requireEncryption(): void {
    if (!this.available()) {
      throw new Error(this.messages.credentialEncryptionUnavailable);
    }
  }

  async initialize(beforeUnlock?: () => Promise<void>): Promise<void> {
    await this.load();
    if (Object.keys(this.values).length) {
      await beforeUnlock?.();
      this.requireEncryption();
    }
    // Verify existing ciphertext before removing any plaintext migration source.
    this.environment();
    await this.migrateDotenv(path.join(this.homeDirectory, ".vibe-trading", ".env"),
      Object.keys(this.values).length ? undefined : beforeUnlock);
  }

  status(): CredentialStatus {
    return {
      available: this.available(),
      configured: Object.keys(this.values).sort(),
      migrated: [...this.migrated],
    };
  }

  async set(name: string, value: string | null): Promise<void> {
    this.assertAllowed(name);
    // Serialise whole updates so a failed write rolls back only its own change.
    return this.serialize(async () => {
      const normalized = value?.trim() ?? "";
      const previous = this.values[name];
      const previousEndpoint = this.endpoints[name];
      const bindings = this.endpointBindings(await this.readSettings());
      if (PLACEHOLDER_VALUES.has(normalized.toLowerCase())) {
        delete this.values[name];
        delete this.endpoints[name];
      } else {
        this.requireEncryption();
        this.values[name] = safeStorage.encryptString(normalized).toString("base64");
        if (bindings[name]) this.endpoints[name] = bindings[name];
      }
      try {
        await this.persist();
      } catch (error) {
        if (previous) this.values[name] = previous;
        else delete this.values[name];
        if (previousEndpoint) this.endpoints[name] = previousEndpoint;
        else delete this.endpoints[name];
        throw error;
      }
    });
  }

  private serialize<T>(task: () => Promise<T>): Promise<T> {
    const run = this.writeQueue.then(task);
    this.writeQueue = run.catch(() => undefined);
    return run;
  }

  environment(): NodeJS.ProcessEnv {
    const output: NodeJS.ProcessEnv = {};
    for (const name of Object.keys(this.values)) {
      const value = this.decrypt(name);
      if (value) output[name] = value;
    }
    return output;
  }

  // The server saves the endpoint before the renderer replaces the encrypted
  // credential. A crash between those writes must never replay the old key.
  async backendEnvironment(ambient: NodeJS.ProcessEnv = process.env): Promise<NodeJS.ProcessEnv> {
    // Read, bind and persist in the same queue as set(), so neither can save or
    // roll back the other's half-finished change.
    return this.serialize(() => this.bindAndBuildEnvironment(ambient));
  }

  private async bindAndBuildEnvironment(ambient: NodeJS.ProcessEnv): Promise<NodeJS.ProcessEnv> {
    const output = this.environment();
    const settings = await this.readSettings();
    const bindings = this.endpointBindings(settings);
    // BackendManager inherits the parent environment and python-dotenv
    // preserves exported settings, including empty endpoint overrides.
    const effective = new Map(settings);
    for (const name of ["LANGCHAIN_PROVIDER", "OPENAI_API_BASE", "ANTHROPIC_API_URL",
                       ...providers.map(p => p.base_url_env)]) {
      const value = ambient[name];
      if (value !== undefined) effective.set(name, value);
    }
    const runtime = this.endpointBindings(effective);
    const previousEndpoints = { ...this.endpoints };
    let changed = false;
    for (const name of Object.keys(output)) {
      if (!bindings[name]) continue;
      if (!this.endpoints[name]) {
        this.endpoints[name] = bindings[name];
        changed = true;
      }
      if (this.endpoints[name] !== bindings[name] || this.endpoints[name] !== runtime[name]) {
        delete output[name];
      }
    }
    const selected = effective.get("LANGCHAIN_PROVIDER")?.trim().toLowerCase().replaceAll("_", "-");
    const provider = providers.find(p => selected && (p.name === selected || p.aliases?.includes(selected)));
    if (provider?.api_key_env && provider.api_key_env !== "OPENAI_API_KEY"
        && !effective.has(provider.base_url_env) && !output[provider.api_key_env]) {
      // A provider-only edit must not activate the generic legacy fallback.
      delete output.OPENAI_API_KEY;
    }
    if (changed) {
      try {
        await this.persist();
      } catch (error) {
        this.endpoints = previousEndpoints;
        throw error;
      }
    }
    return output;
  }

  private async readSettings(): Promise<Map<string, string>> {
    const settings = new Map<string, string>();
    const file = path.join(this.homeDirectory, ".vibe-trading", ".env");
    const text = await fs.readFile(file, "utf8").catch((error: NodeJS.ErrnoException) => {
      if (error.code === "ENOENT") return "";
      throw error;
    });
    for (const line of text.split(/\r?\n/u)) {
      const match = line.match(DOTENV_LINE);
      if (match) settings.set(match[1], unquote(match[2]));
    }
    return settings;
  }

  private endpointBindings(settings: Map<string, string>): Record<string, string> {
    const bindings: Record<string, string> = {};
    for (const provider of providers) {
      if (!provider.api_key_env || !provider.base_url_env) continue;
      const alias = provider.base_url_env === "OPENAI_BASE_URL" ? settings.get("OPENAI_API_BASE")
        : provider.backend === "anthropic" ? settings.get("ANTHROPIC_API_URL") : undefined;
      const endpoint = settings.get(provider.base_url_env) || alias || provider.default_base_url || "";
      const digest = createHash("sha256").update(endpoint.replace(/\/+$/u, "")).digest("hex");
      bindings[provider.api_key_env] = digest;
      if (provider.backend === "anthropic") bindings.ANTHROPIC_AUTH_TOKEN = digest;
    }
    return bindings;
  }

  private decrypt(name: string): string {
    return safeStorage.decryptString(Buffer.from(this.values[name], "base64"));
  }

  private assertAllowed(name: string): void {
    if (!ENV_CREDENTIALS.has(name)) {
      throw new Error(this.messages.credentialKeyUnsupported);
    }
  }

  private async load(): Promise<void> {
    try {
      const parsed = JSON.parse(await fs.readFile(this.filePath, "utf8")) as CredentialFile;
      if (parsed.version !== 1 || !parsed.values || typeof parsed.values !== "object") {
        throw new Error(this.messages.credentialFileUnsupported);
      }
      this.pendingProvider = parsed.pendingProvider;
      this.endpoints = parsed.endpoints ?? {};
      this.values = Object.fromEntries(
        Object.entries(parsed.values).filter(
          ([name, value]) => ENV_CREDENTIALS.has(name) && typeof value === "string",
        ),
      );
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
  }

  private async persist(): Promise<void> {
    await fs.mkdir(path.dirname(this.filePath), { recursive: true });
    const temporary = `${this.filePath}.${process.pid}.${randomBytes(6).toString("hex")}.tmp`;
    try {
      await fs.writeFile(
        temporary,
        `${JSON.stringify({ version: 1, values: this.values, endpoints: this.endpoints, pendingProvider: this.pendingProvider }, null, 2)}\n`,
        { encoding: "utf8", mode: 0o600 },
      );
      await fs.rename(temporary, this.filePath);
    } finally {
      await fs.rm(temporary, { force: true });
    }
  }

  private async migrateDotenv(filePath: string, beforeUnlock?: () => Promise<void>): Promise<void> {
    let text: string;
    try {
      text = await fs.readFile(filePath, "utf8");
    } catch (error) {
      if (!this.pendingProvider && (error as NodeJS.ErrnoException).code === "ENOENT") return;
      throw error;
    }

    let changed = false;
    const settings = new Map<string, string>();
    const nextLines: string[] = [];
    for (const line of text.split(/\r?\n/u)) {
      const match = line.match(DOTENV_LINE);
      const name = match?.[1] ?? "";
      const value = unquote(match?.[2] ?? "");
      if (name) settings.set(name, value);
      if (ENV_CREDENTIALS.has(name) && !PLACEHOLDER_VALUES.has(value.toLowerCase())) {
        nextLines.push(`# ${name} is stored by Vibe-Trading Desktop secure storage.`);
        changed = true;
      } else {
        nextLines.push(line);
      }
    }
    if (changed) {
      await beforeUnlock?.();
      this.requireEncryption();
      // The last active assignment wins, including an explicit clear. Remove
      // all shadowed plaintext values without replacing an existing vault key.
      for (const [name, value] of settings) {
        if (ENV_CREDENTIALS.has(name) && !this.values[name] && !PLACEHOLDER_VALUES.has(value.toLowerCase())) {
          this.values[name] = safeStorage.encryptString(value).toString("base64");
          this.migrated.push(name);
        }
      }
      await this.persist();
      await atomicTextWrite(filePath, nextLines.join("\n"));
    }

    // A legacy named connection can own both OPENAI_* slots. Journal the
    // destination before rewriting its URL so a restart can finish the move
    // without ever handing the ciphertext to a different provider.
    const name = settings.get("LANGCHAIN_PROVIDER")?.toLowerCase().replaceAll("_", "-");
    const owner = providers.find((p) => name && (p.name === name || p.aliases?.includes(name)));
    const key = owner?.api_key_env;
    const url = owner?.base_url_env;
    const legacy = owner && key && url && key !== "OPENAI_API_KEY"
      && ["deepseek", "openai_compatible"].includes(owner.backend ?? "openai_compatible")
      && this.values.OPENAI_API_KEY && !this.values[key] && !this.endpoints.OPENAI_API_KEY;
    if (this.pendingProvider && (!legacy || this.pendingProvider !== owner.name)) {
      throw new Error(this.messages.credentialFileUnsupported);
    }
    if (legacy && (this.pendingProvider || (!settings.has(url) && !settings.has(key)))) {
      const base = settings.get("OPENAI_BASE_URL") || settings.get("OPENAI_API_BASE");
      if (this.pendingProvider && !base && !settings.get(url)) {
        throw new Error(this.messages.credentialFileUnsupported);
      }
      if (base) {
        this.pendingProvider = owner.name;
        await this.persist();
        const lines = nextLines.filter((line) => {
          const field = line.match(DOTENV_LINE)?.[1];
          return field !== "OPENAI_BASE_URL" && field !== "OPENAI_API_BASE";
        });
        lines.push(`${url}=${JSON.stringify(base)}`, "");
        await atomicTextWrite(filePath, lines.join("\n"));
      }
      this.values[key] = this.values.OPENAI_API_KEY;
      delete this.values.OPENAI_API_KEY;
      this.pendingProvider = undefined;
      await this.persist();
    }
  }
}

// Match the optional export prefix, quotes and inline comments in config/dotenv.py.
const DOTENV_LINE = /^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=\s*(.*)$/iu;

function unquote(value: string): string {
  const trimmed = value.trim();
  const quote = trimmed[0];
  if (quote !== "'" && quote !== '"') return trimmed.split(" #", 1)[0].trimEnd();
  for (let i = 1; i < trimmed.length; i++) {
    if (trimmed[i] === "\\") i++;
    else if (trimmed[i] === quote) return trimmed.slice(1, i).trim();
  }
  return trimmed;
}

async function atomicTextWrite(filePath: string, content: string): Promise<void> {
  const temporary = `${filePath}.${process.pid}.${randomBytes(6).toString("hex")}.tmp`;
  await fs.writeFile(temporary, content, { encoding: "utf8", mode: 0o600 });
  await fs.rename(temporary, filePath);
}
