import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { onRequest as middleware } from "../../wiki/functions/_middleware.js";
import * as stats from "../../wiki/functions/api/stats.js";

const wiki = fileURLToPath(new URL("../../wiki/", import.meta.url));

function statsDb({ cacheRow = null, visits = [] } = {}) {
  const writes = [];
  return {
    writes,
    prepare() {
      return {
        bind(...args) {
          return {
            run: async () => {
              writes.push(args);
            },
          };
        },
        first: async () => cacheRow,
        all: async () => ({ results: visits }),
      };
    },
  };
}

async function withFetch(stub, fn) {
  const original = globalThis.fetch;
  globalThis.fetch = stub;
  try {
    return await fn();
  } finally {
    globalThis.fetch = original;
  }
}

test("stats handler is exported GET-only", () => {
  assert.equal(typeof stats.onRequestGet, "function");
  // Pages answers 405 for methods without a named export, which only
  // happens when there is no catch-all onRequest to fall back to.
  assert.equal(stats.onRequest, undefined);
});

test("stats serves a fresh D1 pypi cache without calling upstream", async () => {
  const cached = { last_day: 1, last_week: 2, last_month: 3 };
  const db = statsDb({
    cacheRow: { value: JSON.stringify(cached), updated: new Date().toISOString() },
  });
  let calls = 0;
  const body = await withFetch(
    async () => {
      calls += 1;
      throw new Error("upstream must not be called for a fresh cache");
    },
    async () => (await stats.onRequestGet({ env: { DB: db } })).json(),
  );
  assert.equal(calls, 0);
  assert.deepEqual(body.pypi, cached);
});

test("stats refreshes a stale pypi cache live, with a timeout signal", async () => {
  const stale = { last_day: 1, last_week: 2, last_month: 3 };
  const db = statsDb({
    cacheRow: {
      value: JSON.stringify(stale),
      updated: new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString(),
    },
  });
  let seenSignal;
  const body = await withFetch(
    async (url, init) => {
      assert.match(String(url), /pypistats\.org/);
      seenSignal = init?.signal;
      return Response.json({ data: { last_day: 7, last_week: 8, last_month: 9 } });
    },
    async () => (await stats.onRequestGet({ env: { DB: db } })).json(),
  );
  assert.deepEqual(body.pypi, { last_day: 7, last_week: 8, last_month: 9 });
  assert.ok(seenSignal instanceof AbortSignal, "upstream fetch must carry an abort signal");
  assert.equal(db.writes.length, 1);
  assert.deepEqual(JSON.parse(db.writes[0][0]), body.pypi);
  assert.ok(!Number.isNaN(Date.parse(db.writes[0][1])));
});

test("stats falls back to the stale cache when upstream fails", async () => {
  const stale = { last_day: 4, last_week: 5, last_month: 6 };
  const db = statsDb({
    cacheRow: {
      value: JSON.stringify(stale),
      updated: new Date(Date.now() - 48 * 60 * 60 * 1000).toISOString(),
    },
  });
  const body = await withFetch(
    async () => {
      throw new Error("upstream down");
    },
    async () => (await stats.onRequestGet({ env: { DB: db } })).json(),
  );
  assert.deepEqual(body.pypi, stale);
});

function visitsDb() {
  const inserts = [];
  return {
    inserts,
    prepare() {
      return {
        bind(day, klass) {
          return {
            run: async () => {
              inserts.push({ day, klass });
            },
          };
        },
      };
    },
  };
}

async function runMiddleware({ method = "GET", response }) {
  const db = visitsDb();
  const pending = [];
  const context = {
    request: new Request("https://vibetrading.wiki/home/", {
      method,
      headers: { "user-agent": "Mozilla/5.0 Chrome", accept: "text/html" },
    }),
    env: { DB: db },
    next: async () => response,
    waitUntil: (promise) => pending.push(promise),
  };
  const served = await middleware(context);
  await Promise.all(pending);
  return { db, served };
}

test("middleware counts only GET page views that were actually served", async () => {
  const html = (status) =>
    new Response("<html>ok</html>", {
      status,
      headers: { "content-type": "text/html; charset=utf-8" },
    });

  const ok = await runMiddleware({ response: html(200) });
  assert.equal(ok.served.status, 200);
  assert.equal(ok.db.inserts.length, 1);
  assert.equal(ok.db.inserts[0].klass, "human");
  assert.match(ok.db.inserts[0].day, /^\d{4}-\d{2}-\d{2}$/);

  const missing = await runMiddleware({ response: html(404) });
  assert.equal(missing.served.status, 404);
  assert.equal(missing.db.inserts.length, 0);

  const json = await runMiddleware({
    response: Response.json({ ok: true }),
  });
  assert.equal(json.db.inserts.length, 0);

  const posted = await runMiddleware({ method: "POST", response: html(200) });
  assert.equal(posted.db.inserts.length, 0);
});

test("wiki headers carry a script-strict CSP and HSTS", () => {
  const headers = readFileSync(path.join(wiki, "_headers"), "utf8");
  assert.match(headers, /Content-Security-Policy:/);
  // script-src ends right after 'self': no unsafe-inline or unsafe-eval creep.
  assert.match(headers, /script-src 'self';/);
  assert.match(headers, /object-src 'none'/);
  assert.match(headers, /Strict-Transport-Security: max-age=\d+/);
  const index = readFileSync(path.join(wiki, "index.html"), "utf8");
  assert.doesNotMatch(index, /<script>/);
});
