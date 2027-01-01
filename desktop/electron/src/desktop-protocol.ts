import { readFile } from "node:fs/promises";
import path from "node:path";

export const appUrl = "vibe-app://app/";
const csp = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; connect-src 'self'; frame-src 'none'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'";
const types: Record<string, string> = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
  ".svg": "image/svg+xml", ".woff2": "font/woff2", ".png": "image/png", ".webmanifest": "application/manifest+json",
};

export function isAppUrl(url: URL): boolean {
  return url.protocol === "vibe-app:" && url.host === "app" && !url.username && !url.password;
}

export function desktopHandler(root: string, ready: (request: Request) => Promise<string | undefined>, token: string) {
  // Overlap the local chat document read with Chromium startup. Older frontend
  // builds and deep links still use the standard SPA entry.
  const chat = readFile(path.join(root, "desktop.html")).catch(() => undefined);
  return async (request: Request): Promise<Response> => {
    const url = new URL(request.url);
    const origin = request.headers.get("origin");
    if (!isAppUrl(url) || (origin && origin !== "vibe-app://app") ||
        request.headers.get("sec-fetch-site") === "cross-site") {
      return new Response(null, { status: 403 });
    }
    const file = url.pathname.slice(1);
    const asset = /^(?:(?:assets|fonts)\/[\w.-]+|theme-boot\.js|favicon\.svg|logo\.svg|manifest\.webmanifest|icon-(?:192|512)\.png)$/.test(file);
    const navigation = request.mode === "navigate" || request.headers.get("sec-fetch-dest") === "document";
    if (asset || navigation || !file || file === "index.html") {
      const name = asset ? file : "index.html";
      const type = types[path.extname(name)];
      if (!type || request.method !== "GET") return new Response(null, { status: 404 });
      try {
        const entry = !file ? await chat : undefined;
        return new Response(entry ?? await readFile(path.join(root, name)), { headers: {
          "Content-Type": type, "Content-Security-Policy": csp, "X-Content-Type-Options": "nosniff",
        } });
      } catch {
        return new Response(null, { status: 404 });
      }
    }

    // Bind each request to one boot. Never retry a write or follow a redirect with credentials.
    const base = await ready(request);
    if (!base || request.signal.aborted) return new Response(null, { status: 503 });
    const target = new URL(base);
    target.pathname = url.pathname;
    target.search = url.search;
    const headers = new Headers({ Authorization: 'Bearer ' + token });
    for (const name of ["content-type", "accept", "range", "last-event-id", "if-none-match", "if-match"]) {
      const value = request.headers.get(name);
      if (value) headers.set(name, value);
    }
    try {
      const init: RequestInit & { duplex: "half" } = {
        headers, method: request.method, body: request.body, duplex: "half",
        signal: request.signal, redirect: "manual",
      };
      const response = await fetch(target, init);
      if (response.status >= 300 && response.status < 400 && response.status !== 304) {
        await response.body?.cancel();
        return new Response(null, { status: 502 });
      }
      const outgoing = new Headers(response.headers);
      for (const name of ["connection", "keep-alive", "transfer-encoding", "content-length", "content-encoding", "set-cookie"]) {
        outgoing.delete(name);
      }
      return new Response(response.body, { status: response.status, headers: outgoing });
    } catch {
      return new Response(null, { status: 502 });
    }
  };
}
