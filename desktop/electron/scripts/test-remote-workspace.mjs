import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(path.join(root, "package.json"));
const ts = require("typescript");
const sessions = new Map();
let nextContentsId = 1;
class Window extends EventEmitter {
  constructor(options) {
    super();
    this.options = options;
    this.loads = [];
    const session = sessions.get(options.webPreferences.partition) ?? {
      webRequest: { onBeforeRequest(_filter, handler) { this.handler = handler; } },
      setPermissionCheckHandler(handler) { this.checkPermission = handler; },
      setPermissionRequestHandler(handler) { this.requestPermission = handler; },
      setDevicePermissionHandler(handler) { this.devicePermission = handler; },
      setDisplayMediaRequestHandler(handler) { this.displayMedia = handler; },
    };
    sessions.set(options.webPreferences.partition, session);
    this.webContents = new EventEmitter();
    this.webContents.getUserAgent = () => "Chrome";
    this.webContents.setUserAgent = value => { this.agent = value; };
    this.webContents.id = nextContentsId++;
    this.webContents.session = session;
    this.webContents.setWindowOpenHandler = handler => { this.openWindow = handler; };
  }
  isDestroyed() { return false; }
  async loadURL(url) { this.loads.push(url); }
}
const module = { exports: {} };
const source = ts.transpileModule(readFileSync(path.join(root, "src/remote-workspace.ts"), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
vm.runInNewContext(source, {
  require: name => name === "electron" ? { BrowserWindow: Window } : require(name),
  exports: module.exports, module, URL,
}, { filename: "remote-workspace.js" });
const { normalizeWorkspaceOrigin, createRemoteWorkspace } = module.exports;

for (const [input, expected] of [
  [" https://Workspace.Example/ ", "https://workspace.example"],
  ["https://workspace.example:443", "https://workspace.example"],
  ["https://workspace.example:8443", "https://workspace.example:8443"],
  ["http://localhost:8899", "http://localhost:8899"],
  ["http://127.0.0.1:8899/", "http://127.0.0.1:8899"],
  ["http://[::1]:8899", "http://[::1]:8899"],
]) assert.equal(normalizeWorkspaceOrigin(input), expected);

for (const input of [
  "http://workspace.example", "http://192.168.1.2", "http://localhost.evil.example",
  "https://user:secret@workspace.example", "https://@workspace.example", "https://workspace.example/agent",
  "https://workspace.example/?key=secret", "https://workspace.example?", "https://workspace.example/#",
  "https://workspace.example#x", "file:///tmp/index.html", "javascript:alert(1)",
  "data:text/html,hello", "vibe-app://app/", "//workspace.example", "https:\\workspace.example",
  "https://workspace.example\n.evil.example", "",
]) assert.throws(() => normalizeWorkspaceOrigin(input), input);

let closed = 0;
const window = createRemoteWorkspace("https://workspace.example", {
  title: "Test", onClosed: () => closed++, show: false,
  messages: { offlineTitle: '<img src=x onerror="alert(1)">', offlineBody: "A & B", retryLabel: "Retry" },
});
const preferences = window.options.webPreferences;
assert.equal(window.options.show, false);
assert.equal(preferences.sandbox, true);
assert.equal(preferences.contextIsolation, true);
assert.equal(preferences.webSecurity, true);
for (const key of ["nodeIntegration", "nodeIntegrationInWorker", "nodeIntegrationInSubFrames", "webviewTag", "devTools", "allowRunningInsecureContent"]) {
  assert.equal(preferences[key], false, key);
}
assert.equal(preferences.preload, undefined);
assert.match(preferences.partition, /^persist:vibe-remote-[a-f0-9]{64}$/);
assert.notEqual(preferences.partition, "persist:vibe-trading-desktop");
const other = createRemoteWorkspace("https://other.example", { title: "Other", onClosed() {} });
assert.notEqual(other.options.webPreferences.partition, preferences.partition);
const reopened = createRemoteWorkspace("https://workspace.example/", { title: "Same", onClosed() {} });
assert.equal(reopened.options.webPreferences.partition, preferences.partition);
assert.equal(reopened.webContents.session, window.webContents.session);
assert.deepEqual(window.loads, ["https://workspace.example/"]);

const session = window.webContents.session;
assert.equal(session.checkPermission(), false);
assert.equal(session.devicePermission(), false);
session.requestPermission(null, "media", decision => assert.equal(decision, false));
session.displayMedia({}, decision => assert.equal(Object.keys(decision).length, 0));
assert.equal(window.openWindow({ url: "https://workspace.example/reports" }).action, "deny");
assert.equal(window.openWindow({ url: "file:///private/secret" }).action, "deny");

function navigation(eventName, url) {
  let denied = false;
  window.webContents.emit(eventName, { url, preventDefault() { denied = true; } }, url);
  return denied;
}
for (const event of ["will-navigate", "will-frame-navigate", "will-redirect"]) {
  assert.equal(navigation(event, "https://workspace.example/agent?session=example"), false);
  assert.equal(navigation(event, "https://workspace.example/reports"), false);
  for (const url of ["file:///private/secret", "vibe-app://app/api/settings", "https://other.example/", "http://127.0.0.1:8899/", "javascript:alert(1)"]) {
    assert.equal(navigation(event, url), true, event + " " + url);
  }
}
function request(url, resourceType = "xhr") {
  let result;
  session.webRequest.handler({ url, resourceType, webContentsId: window.webContents.id }, decision => { result = decision.cancel; });
  return result;
}
assert.equal(request("https://workspace.example/sessions"), false);
assert.equal(request("https://workspace.example/agent?session=example", "mainFrame"), false);
assert.equal(request("https://workspace.example/reports/export", "other"), false);
assert.equal(request("blob:https://workspace.example/report-export", "other"), false);
assert.equal(request("data:image/png;base64,eA==", "image"), false);
for (const url of ["http://127.0.0.1:8899/sessions", "https://other.example/api", "file:///private/secret", "blob:https://other.example/export"]) {
  assert.equal(request(url), true, url);
  assert.equal(request(url, "mainFrame"), true, url);
}
assert.equal(request("data:text/html,<script>hello</script>", "mainFrame"), true);

window.webContents.emit("did-fail-load", {}, -3, "aborted", "https://workspace.example/", true);
window.webContents.emit("did-fail-load", {}, -105, "offline", "https://workspace.example/image", false);
assert.equal(window.loads.length, 1);
const failedUrl = "https://workspace.example/agent?session=example&step=1";
window.webContents.emit("did-fail-load", {}, -105, "offline", failedUrl, true);
const fallback = window.loads.at(-1);
assert.ok(fallback.startsWith("data:text/html;charset=utf-8,"));
assert.equal(request(fallback, "mainFrame"), false);
const html = decodeURIComponent(fallback.split(",").slice(1).join(","));
assert.ok(html.includes('href="https://workspace.example/agent?session=example&amp;step=1"'));
assert.ok(html.includes("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;"));
assert.ok(html.includes("A &amp; B"));
assert.ok(html.includes("default-src 'none'"));
assert.ok(!html.includes("<script"));
window.emit("closed");
window.emit("closed");
assert.equal(closed, 1);
console.log("Remote workspace origin, isolation, navigation, permissions and recovery checks passed.");
