import { randomBytes, randomInt, X509Certificate } from "node:crypto";
import { createServer } from "node:https";
import { networkInterfaces } from "node:os";
import { Readable, pipeline } from "node:stream";
import { generate } from "selfsigned";

export function privateAddress() {
  return Object.values(networkInterfaces()).flat().find(info => info && !info.internal &&
    info.family === "IPv4" && /^(?:10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)/.test(info.address))?.address;
}

export async function share(address: string, handler: (request: Request) => Promise<Response>,
                            label: string, onEnd: () => void, onPair: () => void) {
  const lifetime = 12 * 3600_000;
  const keys = await generate([{ name: "commonName", value: "Vibe-Trading" }], {
    algorithm: "sha256", keySize: 2048, notAfterDate: new Date(Date.now() + lifetime),
    extensions: [{ name: "basicConstraints", cA: false },
      { name: "subjectAltName", altNames: [{ type: 7, ip: address }] }],
  });
  const code = String(randomInt(100000000)).padStart(8, "0");
  const cookie = "__Host-vibe=" + randomBytes(32).toString("base64url");
  let origin = "";
  let attempts = 5;
  let paired = false;
  let stopped = false;
  let timer: NodeJS.Timeout;
  const server = createServer({ key: keys.private, cert: keys.cert, minVersion: "TLSv1.2" }, async (req, res) => {
    const deny = (status = 403) => res.writeHead(status).end();
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("Referrer-Policy", "same-origin");
    const path = req.url ?? "";
    const method = req.method!;
    if (stopped || !origin || "https://" + req.headers.host !== origin ||
        !/^\/(?!\/)/.test(path) || path.includes("\\") ||
        (req.headers.origin && req.headers.origin !== origin) ||
        (method !== "GET" && method !== "HEAD" && req.headers.origin !== origin)) return deny();
    try {
      if (!paired || !req.headers.cookie?.split(/;\s*/).includes(cookie)) {
        if (method === "GET" && path === "/") {
          // An external QR scanner can open a new tab without the Strict cookie.
          // A user-initiated same-origin navigation can present it again.
          if (paired && req.headers["sec-fetch-dest"] !== "document") return deny(401);
          res.writeHead(paired ? 401 : 200, { "Content-Type": "text/html; charset=utf-8",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'" });
          const page = `<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
            <title>Vibe-Trading</title><body style="background:#faf8f2;color:#352f28;font:16px system-ui;text-align:center;margin:17vh auto">
            <h2>Vibe-Trading</h2>`;
          if (paired) return res.end(page + `<a href="/" style="color:inherit;padding:16px">${label} →</a>`);
          return res.end(page + `<form method="post" action="/pair"><label>${label}<br>
            <input style="margin:22px auto;padding:12px;width:185px;font:22px monospace;letter-spacing:8px" type="password" name="code" inputmode="numeric" pattern="[0-9]{8}" autocomplete="one-time-code" required></label><br>
            <button style="padding:12px 42px;border:0;border-radius:10px;background:#40372f;color:white;font-size:16px">${label} →</button></form>`);
        }
        if (paired || method !== "POST" || path !== "/pair" || attempts < 1) return deny(401);
        let body = "";
        for await (const part of req) {
          body += part;
          if (body.length > 64) return deny(413);
        }
        if (paired || stopped || attempts < 1) return deny();
        if (body !== "code=" + code) {
          if (--attempts === 0) res.once("finish", stop);
          return deny(401);
        }
        paired = true;
        clearTimeout(timer);
        timer = setTimeout(stop, lifetime);
        onPair();
        return res.writeHead(303, { Location: "/", "Set-Cookie": cookie + "; Secure; HttpOnly; SameSite=Strict; Path=/" }).end();
      }
      if (req.headers["sec-fetch-site"] === "cross-site") return deny();
      const abort = new AbortController();
      res.once("close", () => abort.abort());
      const headers = new Headers();
      for (const name of ["accept","content-type","range","last-event-id","if-none-match","if-match","sec-fetch-dest"]) {
        const value = req.headers[name];
        if (typeof value === "string") headers.set(name, value);
      }
      const init: RequestInit & { duplex: "half" } = { method, headers, signal: abort.signal, duplex: "half" };
      if (method !== "GET" && method !== "HEAD") init.body = Readable.toWeb(req) as BodyInit;
      const response = await handler(new Request("vibe-app://app" + path, init));
      response.headers.forEach((value, key) => {
        // Keep the phone bridge's privacy headers even when an API allows caching.
        if (key !== "cache-control" && key !== "referrer-policy" && key !== "set-cookie") {
          res.setHeader(key, value);
        }
      });
      res.writeHead(response.status);
      res.flushHeaders();
      if (!response.body) return res.end();
      pipeline(Readable.fromWeb(response.body as import("node:stream/web").ReadableStream), res, () => abort.abort());
    } catch {
      if (!res.headersSent) deny(502);
      else res.destroy();
    }
  });
  function stop() {
    if (stopped) return;
    stopped = true;
    clearTimeout(timer);
    server.close();
    server.closeAllConnections();
    onEnd();
  }
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, address, () => {
      server.off("error", reject);
      server.on("error", stop);
      resolve();
    });
  });
  const socket = server.address();
  if (!socket || typeof socket === "string") throw Error("No listener");
  origin = "https://" + address + ":" + socket.port;
  timer = setTimeout(stop, 180000);
  return { origin, code, cert: keys.cert, fingerprint: new X509Certificate(keys.cert).fingerprint256, stop };
}
