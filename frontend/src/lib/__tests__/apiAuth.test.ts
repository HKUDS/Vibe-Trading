import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { REQUEST_TIMEOUT_MS } from "../apiTransport";
import { getApiAuthKey, setApiAuthKey, authHeaders, withAuthTicket } from "../apiAuth";

describe("apiAuth", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  describe("getApiAuthKey", () => {
    it("returns empty string when nothing stored", () => {
      expect(getApiAuthKey()).toBe("");
    });
    it("returns stored key", () => {
      localStorage.setItem("vibe_trading_api_auth_key", "my-secret");
      expect(getApiAuthKey()).toBe("my-secret");
    });
    it("returns empty string when storage access is blocked", () => {
      vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
        throw new DOMException("blocked", "SecurityError");
      });
      expect(getApiAuthKey()).toBe("");
    });
  });

  describe("setApiAuthKey", () => {
    it("stores trimmed value", () => {
      setApiAuthKey("  abc-123  ");
      expect(localStorage.getItem("vibe_trading_api_auth_key")).toBe("abc-123");
    });
    it("removes key when value is empty/whitespace", () => {
      setApiAuthKey("abc");
      setApiAuthKey("   ");
      expect(localStorage.getItem("vibe_trading_api_auth_key")).toBeNull();
    });
    it("removes key when value is empty string", () => {
      setApiAuthKey("abc");
      setApiAuthKey("");
      expect(localStorage.getItem("vibe_trading_api_auth_key")).toBeNull();
    });
    it("does not throw when storage writes are blocked", () => {
      vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
        throw new DOMException("blocked", "SecurityError");
      });
      expect(() => setApiAuthKey("abc")).not.toThrow();
    });
  });

  describe("authHeaders", () => {
    it("returns empty object when no key set", () => {
      expect(authHeaders()).toEqual({});
    });
    it("returns Bearer header when key exists", () => {
      setApiAuthKey("token-xyz");
      expect(authHeaders()).toEqual({ Authorization: "Bearer token-xyz" });
    });
  });

  describe("withAuthTicket", () => {
    it("returns url unchanged and makes no request when no key (dev/loopback)", async () => {
      const fetchSpy = vi.fn();
      vi.stubGlobal("fetch", fetchSpy);
      await expect(withAuthTicket("http://api/stream")).resolves.toBe("http://api/stream");
      expect(fetchSpy).not.toHaveBeenCalled();
    });

    it("mints a ticket via header-authed POST and appends ?ticket=", async () => {
      setApiAuthKey("token-xyz");
      const fetchSpy = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ ticket: "TICKET-123" }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      );
      vi.stubGlobal("fetch", fetchSpy);

      const url = await withAuthTicket("http://api/stream");

      expect(url).toBe("http://api/stream?ticket=TICKET-123");
      expect(fetchSpy).toHaveBeenCalledTimes(1);
      const [path, init] = fetchSpy.mock.calls[0];
      expect(path).toBe("/auth/sse-ticket");
      expect(init.method).toBe("POST");
      expect(init.headers).toEqual({ Authorization: "Bearer token-xyz" });
    });

    it("never puts the raw API key in the returned URL", async () => {
      setApiAuthKey("super-secret-key");
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue(
          new Response(JSON.stringify({ ticket: "one-shot" }), {
            status: 200,
            headers: { "content-type": "application/json" },
          }),
        ),
      );
      const url = await withAuthTicket("http://api/stream");
      expect(url).not.toContain("super-secret-key");
      expect(url).not.toContain("api_key=");
      expect(url).toContain("ticket=one-shot");
    });

    it("joins with & when the url already has a query string", async () => {
      setApiAuthKey("k");
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue(
          new Response(JSON.stringify({ ticket: "t1" }), {
            status: 200,
            headers: { "content-type": "application/json" },
          }),
        ),
      );
      const url = await withAuthTicket("http://api/stream?replay=active");
      expect(url).toBe("http://api/stream?replay=active&ticket=t1");
    });

    it.each(["connection", "body"])("bounds the ticket %s read and aborts without replaying the POST", async (stage) => {
      vi.useFakeTimers();
      setApiAuthKey("token-xyz");
      let requestSignal: AbortSignal | undefined;
      const hangUntilAbort = (signal: AbortSignal) => new Promise<never>((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
      });
      const fetch = vi.fn((_path, options: RequestInit) => {
        requestSignal = options.signal as AbortSignal;
        if (stage === "connection") return hangUntilAbort(requestSignal);
        return Promise.resolve({ ok: true, json: () => hangUntilAbort(requestSignal!) });
      });
      vi.stubGlobal("fetch", fetch);
      const timedOut = expect(withAuthTicket("/stream")).rejects.toThrow(/timed out/i);
      await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);
      await timedOut;
      expect(requestSignal?.aborted).toBe(true);
      expect(fetch).toHaveBeenCalledTimes(1);
      expect(vi.getTimerCount()).toBe(0);
    });

    it("throws when the ticket endpoint returns a non-OK status", async () => {
      setApiAuthKey("k");
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("", { status: 401 })));
      await expect(withAuthTicket("http://api/stream")).rejects.toThrow(/HTTP 401/);
    });

    it("throws when the response is missing a ticket", async () => {
      setApiAuthKey("k");
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue(
          new Response(JSON.stringify({}), {
            status: 200,
            headers: { "content-type": "application/json" },
          }),
        ),
      );
      await expect(withAuthTicket("http://api/stream")).rejects.toThrow(/missing ticket/);
    });
  });
});
