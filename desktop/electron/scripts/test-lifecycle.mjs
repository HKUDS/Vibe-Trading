import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import { closeAction, inspectExit, restoredBounds } from "../dist/lifecycle.js";

for (const os of ["darwin", "win32", "linux"]) {
  assert.equal(closeAction(os, false, true), "quit");
  assert.equal(closeAction(os, true, true), os === "linux" ? "minimize" : "hide");
  assert.equal(closeAction(os, true, false), os === "darwin" ? "hide" : "minimize");
}
const displays = [{ x: 0, y: 0, width: 1440, height: 900 }];
const bounds = { x: 80, y: 20, width: 1120, height: 800 };
assert.deepEqual(restoredBounds(bounds, displays), bounds);
assert.equal(restoredBounds({ ...bounds, x: -1800 }, displays), undefined);
assert.equal(restoredBounds({ ...bounds, height: "1000" }, displays), undefined);
let payload;
const server = createServer((req, res) => {
  assert.equal(req.url, "/system/exit-status");
  assert.equal(req.headers.authorization, "Bearer local-test");
  res.end(JSON.stringify(payload));
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const url = "http://127.0.0.1:" + server.address().port;
try {
  for (const [data, expected] of [
    [{ busy: false, live: false }, "idle"], [{ busy: true, live: false }, "busy"],
    [{ busy: true, live: true }, "live"], [{}, "unknown"], [null, "unknown"],
  ]) {
    payload = data;
    assert.equal(await inspectExit(url, "local-test"), expected);
  }
} finally { server.closeAllConnections(); server.close(); }
assert.equal(await inspectExit(url, "local-test"), "unknown");
console.log("Window, fallback and interruption checks passed");

const { ServiceHost } = await import("../dist/service-host.js");
let launches = 0, stops = 0, failedStop = true;
const exits = [];
const host = new ServiceHost({
  recover: async () => {}, healthy: async () => {}, publish() {},
  prepare: async () => exit => {
    exits.push(exit);
    return {
      running: true,
      async start() { launches++; return "http://127.0.0.1:9999"; },
      async stopForUpdate() {
        stops++;
        if (failedStop) throw Error("Listener still running");
      },
    };
  },
});
const boots = Array.from({length: 8}, () => host.start());
assert.equal(await host.route(new Request("vibe-app://app/write", {method:"POST"})), undefined);
assert.ok((await Promise.all(boots)).every(Boolean));
assert.equal(launches, 1);
assert.equal(await host.start(true), false);
assert.equal(launches, 1);
failedStop = false;
assert.ok(await host.start());
assert.equal(stops, 2);
exits[0]("stale");
assert.equal(host.state.phase, "ready");
exits[1]("unexpected");
assert.equal(host.state.phase, "failed");
assert.equal(host.online, undefined);
assert.equal(launches, 2);
await host.stop();
assert.equal(await host.start(), false);
const pending = Promise.withResolvers();
const booting = new ServiceHost({
  recover: async () => {}, healthy: async () => {}, publish() {},
  prepare: async () => () => ({
    running: true, async stopForUpdate() {},
    start(signal) {
      pending.resolve();
      return new Promise((_, reject) => signal.addEventListener("abort", () => reject(Error("abort"))));
    },
  }),
});
const startup = booting.start();
await pending.promise;
await booting.stop();
assert.equal(await startup, false);
assert.equal(booting.state.phase, "idle");
console.log("Service ownership, single launch, failed shutdown, stale exit and cancellation verified");

// A bind line is only a hint. Even repeated hints with a 503 must never
// finish startup, and missing or split logs still have the timer fallback.
const { BackendManager } = await import("../dist/backend-manager.js");
let probes = 0;
const health = createServer((req, res) => {
  assert.equal(req.url, "/live");
  assert.equal(req.headers.authorization, "Bearer local-test");
  res.writeHead(++probes < 3 ? 503 : 200).end();
});
health.listen(0, "127.0.0.1");
await once(health, "listening");
try {
  const manager = new BackendManager({ apiAuthKey: "local-test" });
  manager.watchdog = { exitCode: null, signalCode: null };
  manager.baseUrl = "http://127.0.0.1:" + health.address().port;
  const startup = manager.waitUntilHealthy(AbortSignal.timeout(5000));
  const hint = setInterval(() => {
    if (probes === 1) manager.capture("ERR", Buffer.from("Uvicorn running on http://127.0.0.1"));
  }, 5);
  try { await startup; } finally { clearInterval(hint); }
  assert.equal(probes, 3);
  assert.equal(manager.wakeProbe, undefined);
} finally {
  health.closeAllConnections();
  health.close();
}

// The packaged path waits for bind without polling. A hint cannot authorize
// startup, even on a loopback redirect, and cancellation releases the timer.
{
  const manager = new BackendManager({ apiAuthKey: "local-test" });
  manager.watchdog = { exitCode: null, signalCode: null };
  const controller = new AbortController();
  manager.baseUrl = "http://127.0.0.1:1/";
  const pending = manager.waitUntilHealthy(controller.signal, true);
  assert.equal(typeof manager.wakeProbe, "function");
  controller.abort();
  await assert.rejects(pending, { name: "AbortError" });
  assert.equal(manager.wakeProbe, undefined);

  let calls = 0;
  const server = createServer((req, res) => {
    assert.equal(req.url, "/_desktop/ready");
    assert.equal(req.headers.authorization, "Bearer local-test");
    if (++calls === 1) res.writeHead(302, { Location: "/unexpected" }).end();
    else if (calls === 2) res.writeHead(200).end("not ready");
    else res.writeHead(204).end();
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  try {
    manager.baseUrl = "http://127.0.0.1:" + server.address().port;
    const ready = manager.waitUntilHealthy(AbortSignal.timeout(5000), true);
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(calls, 0);
    manager.capture("ERR", Buffer.from("Uvicorn running on http://127.0.0.1"));
    await ready;
    assert.equal(calls, 3);
    manager.bindSeen = false;
    await manager.waitUntilHealthy(AbortSignal.timeout(5000), true);
    assert.equal(calls, 4);
  } finally {
    server.closeAllConnections();
    server.close();
  }
}
