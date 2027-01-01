import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { mkdtemp } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { BackendManager } from "../dist/backend-manager.js";
import { getDesktopMessages } from "../dist/locales.js";
import { startUnrelatedPythonSentinel } from "./process-sentinel.mjs";

const electronRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const logDirectory = await mkdtemp(path.join(os.tmpdir(), "vibe-trading-desktop-shell-"));
const statuses = [];
let unexpectedExit;
const apiAuthKey = randomBytes(32).toString("base64url");
const unrelatedPython = await startUnrelatedPythonSentinel();

const backend = new BackendManager({
  appPath: electronRoot,
  resourcesPath: electronRoot,
  logDirectory,
  apiAuthKey,
  messages: getDesktopMessages("en"),
  onStatus: (message) => statuses.push(message),
  onUnexpectedExit: (message) => {
    unexpectedExit = message;
  },
});

let url;
let shutdownEvidence;
try {
  url = await backend.start();
  const parsed = new URL(url);
  if (parsed.hostname !== "127.0.0.1") {
    throw new Error(`Expected a loopback backend, received ${parsed.origin}`);
  }
  const health = await fetch(new URL("live", url), {
    headers: { Authorization: `Bearer ${apiAuthKey}` },
  });
  if (!health.ok) throw new Error(`Authenticated health returned HTTP ${health.status}`);
  const unauthorized = await fetch(new URL("sessions", url));
  if (unauthorized.status !== 401) {
    throw new Error(`Expected unauthenticated sessions request to return 401, received ${unauthorized.status}`);
  }
  const authorized = await fetch(new URL("sessions", url), {
    headers: { Authorization: `Bearer ${apiAuthKey}` },
  });
  if (!authorized.ok) {
    throw new Error(`Authenticated sessions request returned HTTP ${authorized.status}`);
  }
  const statusUrl = new URL("system/exit-status", url);
  assert.equal((await fetch(statusUrl)).status, 401);
  const status = await fetch(statusUrl, { headers: { Authorization: `Bearer ${apiAuthKey}` } });
  assert.deepEqual(await status.json(), { live: false, busy: false });
  if (unexpectedExit) throw new Error(unexpectedExit);
} finally {
  try {
    shutdownEvidence = await backend.stopForUpdate();
    assert.equal(unrelatedPython.isAlive(), true, "Shutdown terminated an unrelated Python process");
  } finally {
    await unrelatedPython.stop();
  }
}
assert.equal(shutdownEvidence.backendExited, true);
assert.equal(shutdownEvidence.watchdogExited, true);
assert.equal(shutdownEvidence.listenerClosed, true);

console.log(JSON.stringify({
  backendOrigin: new URL(url).origin,
  statuses,
  logDirectory,
  authBoundaryVerified: true,
  shutdownVerified: true,
  unrelatedPythonPid: unrelatedPython.pid,
  unrelatedPythonSurvived: true,
}, null, 2));
