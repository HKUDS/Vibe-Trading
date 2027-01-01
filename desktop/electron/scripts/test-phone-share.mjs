import assert from "node:assert/strict";
import { request } from "node:https";
import { share, privateAddress } from "../dist/phone-share.js";

const address = process.argv.includes("--lan") ? privateAddress() : "127.0.0.1";
assert(address);
let paired = 0, ended = 0, calls = 0;
const session = await share(address, async req => {
  calls++;
  assert.equal(req.headers.get("authorization"), null);
  assert.equal(req.headers.get("cookie"), null);
  assert.equal(req.headers.get("x-forwarded-for"), null);
  return new Response(req.method === "POST" ? await req.text() : "ok", {
    headers: { "Cache-Control": "public, max-age=3600", "Referrer-Policy": "unsafe-url", "Set-Cookie": "upstream=fixture" },
  });
}, "Connect", () => ended++, () => paired++);
const { origin, cert, code, stop } = session;
function send(path, body, headers = {}) {
  return new Promise((resolve, reject) => {
    const req = request(origin + path, { agent: false, ca: cert, headers,
      method: body === undefined ? "GET" : "POST" }, res => {
      let text = "";
      res.on("data", chunk => { text += chunk; });
      res.on("end", () => resolve({ status: res.statusCode, headers: res.headers, text }));
    });
    req.on("error", reject);
    req.end(body);
  });
}
try {
  const form = await send("/");
  assert.equal(form.headers["referrer-policy"], "same-origin");
  assert(!form.text.includes(code));
  assert.equal((await send("/sessions")).status, 401);
  assert.equal((await send("/pair", "code=" + code, { origin: "https://example.org" })).status, 403);
  assert.equal((await send("/pair", "code=wrong", { origin })).status, 401);
  assert.equal(calls, 0);
  const accept = await send("/pair", "code=" + code, { origin });
  assert.equal(accept.status, 303);
  const set = accept.headers["set-cookie"][0];
  assert.match(set, /; Secure; HttpOnly; SameSite=Strict; Path=\/$/);
  const cookie = set.split(";")[0];
  assert.equal((await send("/pair", "code=" + code, { origin })).status, 401);
  assert.equal(paired, 1);
  const reopen = await send("/", undefined, { "sec-fetch-dest": "document" });
  assert.equal(reopen.status, 401);
  assert.match(reopen.text, /<a href="\/"/);
  assert(!reopen.text.includes(code) && !reopen.text.includes(cookie));
  assert.equal(reopen.headers["set-cookie"], undefined);
  assert.equal((await send("/sessions", undefined, { "sec-fetch-dest": "document" })).status, 401);
  assert.equal((await send("/sessions", undefined, { cookie, host: address + ":1" })).status, 403);
  assert.equal((await send("/sessions", "no", { cookie })).status, 403);
  assert.equal((await send("/sessions", undefined, { cookie, "sec-fetch-site": "cross-site" })).status, 403);
  assert.equal(calls, 0);
  const read = await send("/sessions", undefined, { cookie });
  assert.equal(read.text, "ok");
  assert.equal(read.headers["cache-control"], "no-store");
  assert.equal(read.headers["referrer-policy"], "same-origin");
  assert.equal(read.headers["set-cookie"], undefined);
  assert.equal((await send("/sessions", "data", { cookie, origin, authorization: "ignored", "x-forwarded-for": "unknown" })).text, "data");
  assert.equal(calls, 2);
} finally { stop(); }
stop();
assert.equal(ended, 1);
await assert.rejects(send("/"), { code: "ECONNREFUSED" });
console.log("TLS, pairing, revocation and forwarding passed");
