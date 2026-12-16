import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../api";

async function loadApiModule() {
  vi.resetModules();
  return import("../api");
}

describe("generated report download", () => {
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
  it("keeps the report digest on every lazy analysis and localizes stale results", async () => {
    const fetch = vi.fn(async () => Response.json({ detail: "stale report" }, { status: 409 }));
    vi.stubGlobal("fetch", fetch);
    const { api, fetchRunSectorMap } = await loadApiModule();
    const { default: i18n } = await import("@/i18n");
    const scope = { report_sha256: "original" };
    for (const read of [
      () => api.getRunFactor("sample", scope),
      () => api.getRunAttribution("sample", scope),
      () => fetchRunSectorMap("sample", true, scope),
    ]) {
      await expect(read()).rejects.toMatchObject({ status: 409, message: i18n.t("projects.changedEvidence") });
    }
    expect(fetch.mock.calls.map(call => call[0])).toEqual([
      "/runs/sample/factor?report_sha256=original",
      "/runs/sample/attribution?report_sha256=original",
      "/runs/sample/positions/sectors?report_sha256=original&refresh=1",
    ]);
  });

  it("downloads OOS equity CSV with bearer authentication", async () => {
    vi.stubGlobal("localStorage", { getItem: vi.fn((key) => key === "vibe_trading_api_auth_key" ? "research-key" : "en"), setItem: vi.fn(), removeItem: vi.fn() });
    const fetch = vi.fn().mockResolvedValue(new Response("return,equity\n0.01,101\n", { headers: { "content-type": "text/csv" } }));
    vi.stubGlobal("fetch", fetch);
    const { api } = await loadApiModule();
    const blob = await api.downloadResearchLabOosEquity("job/1");
    expect(fetch).toHaveBeenCalledWith("/api/research-lab/jobs/job%2F1/report?format=oos_equity_csv", expect.objectContaining({ headers: { Authorization: "Bearer research-key" } }));
    expect(await blob.text()).toBe("return,equity\n0.01,101\n");
  });

  it("downloads walk-forward fold audit CSV with bearer authentication", async () => {
    vi.stubGlobal("localStorage", { getItem: vi.fn((key) => key === "vibe_trading_api_auth_key" ? "research-key" : "en"), setItem: vi.fn(), removeItem: vi.fn() });
    const fetch = vi.fn().mockResolvedValue(new Response("phase,fold\nvalidation,1\n", { headers: { "content-type": "text/csv" } }));
    vi.stubGlobal("fetch", fetch);
    const { api } = await loadApiModule();
    const blob = await api.downloadResearchLabFoldSummary("job/1");
    expect(fetch).toHaveBeenCalledWith("/api/research-lab/jobs/job%2F1/report?format=folds_csv", expect.objectContaining({ headers: { Authorization: "Bearer research-key" } }));
    expect(await blob.text()).toBe("phase,fold\nvalidation,1\n");
  });

  it("downloads PDF bytes with bearer authentication and keeps the key out of the URL", async () => {
    vi.stubGlobal("localStorage", { getItem: vi.fn((key) => key === "vibe_trading_api_auth_key" ? "report-test-key" : "en"), setItem: vi.fn(), removeItem: vi.fn() });
    const fetch = vi.fn().mockResolvedValue(new Response("%PDF-contents", { headers: { "content-type": "application/pdf" } }));
    vi.stubGlobal("fetch", fetch);
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL = vi.fn(() => "blob:report");
      static revokeObjectURL = vi.fn();
    });
    const { downloadGeneratedReport } = await loadApiModule();
    await downloadGeneratedReport("a".repeat(32), "研究报告.pdf");
    expect(fetch).toHaveBeenCalledWith(`/api/reports/${"a".repeat(32)}`, expect.objectContaining({ headers: { Authorization: "Bearer report-test-key" } }));
    expect(click).toHaveBeenCalledOnce();
  });
});

describe("api request helper", () => {
  it("preserves the structured error code when a connection is still in use", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: { code: "connection_in_use", message: "remove this connection from the portfolio before deleting it" },
    }), { status: 400, headers: { "content-type": "application/json" } })));
    const { api } = await loadApiModule();
    await expect(api.deleteConnection("main-alpaca")).rejects.toMatchObject({
      status: 400, code: "connection_in_use", message: "remove this connection from the portfolio before deleting it",
    });
  });

  it("translates the server's message-size error into a recovery instruction", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: { code: "message_too_long", max_length: 100_000, message: "Shorten input" },
    }), { status: 422, headers: { "content-type": "application/json" } })));
    const { api } = await loadApiModule();
    await expect(api.sendMessage("session", "oversized")).rejects.toMatchObject({
      status: 422, code: "message_too_long", message: expect.stringContaining("Shorten it"),
    });
  });

  it("surfaces FastAPI validation arrays instead of reducing them to HTTP 422", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: [{
        loc: ["body", "observations"],
        msg: "List should have at most 400 items after validation, not 401",
        type: "too_long",
      }],
    }), { status: 422, headers: { "content-type": "application/json" } })));
    const { api } = await loadApiModule();
    await expect(api.computeVolatilitySurface({
      observations: [{ strike: 90, time_to_expiry: 30 / 365, implied_volatility: 0.24 }],
      spot: 100,
    })).rejects.toMatchObject({
      status: 422,
      message: "body.observations: List should have at most 400 items after validation, not 401",
    });
  });
  beforeEach(() => {
    vi.stubGlobal("localStorage", {
      getItem: vi.fn(() => ""),
      setItem: vi.fn(),
      removeItem: vi.fn(),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("binds edits and deletes to the reviewed schedule revision", async () => {
    const send = vi.fn()
      .mockResolvedValueOnce(Response.json({}))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", send);
    const { api } = await loadApiModule();
    await api.updateScheduledRun("job", { title: "edited" }, "before");
    await api.deleteScheduledRun("job", "after");
    expect(send).toHaveBeenCalledWith(expect.stringMatching(/scheduled-runs\/job\?revision=before$/), expect.objectContaining({ method: "PATCH" }));
    expect(send).toHaveBeenCalledWith(expect.stringMatching(/scheduled-runs\/job\?revision=after$/), expect.objectContaining({ method: "DELETE" }));
  });

  it("rejects non-JSON responses with a descriptive error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response("<!doctype html><html><body>SPA</body></html>", {
          status: 200,
          headers: { "content-type": "text/html" },
        }),
      ),
    );

    const { api } = await loadApiModule();

    await expect(api.getChannelStatus()).rejects.toMatchObject({
      name: "ApiError",
      status: 200,
      message: expect.stringContaining("Expected JSON from /channels/status, got text/html"),
    } satisfies Partial<ApiError>);
  });

  it("posts an authenticated connector verification request with an encoded profile id", async () => {
    vi.stubGlobal("localStorage", {
      getItem: vi.fn(() => "remote-test-key"),
      setItem: vi.fn(),
      removeItem: vi.fn(),
    });
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "ok", connection_state: "connected" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const { api } = await loadApiModule();

    await expect(api.verifyConnector("longbridge/live sdk")).resolves.toMatchObject({ status: "ok" });
    expect(fetchMock).toHaveBeenCalledWith(
      "/live/connectors/longbridge%2Flive%20sdk/verify?force=true",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({ Authorization: "Bearer remote-test-key" }),
      }),
    );
  });

  it("sends the stored API key when fetching a correlation matrix", async () => {
    vi.stubGlobal("localStorage", {
      getItem: vi.fn(() => "remote-test-key"),
      setItem: vi.fn(),
      removeItem: vi.fn(),
    });
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ correlation: { labels: ["A", "B"], matrix: [[1, 0], [0, 1]] } }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const { api } = await loadApiModule();

    await expect(api.getCorrelationAnalysis("A,B", 90, "pearson", false)).resolves.toEqual({
      correlation: { labels: ["A", "B"], matrix: [[1, 0], [0, 1]] },
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "/correlation/analysis?codes=A%2CB&days=90&method=pearson&include_regime=false",
      expect.objectContaining({
        headers: expect.objectContaining({ Authorization: "Bearer remote-test-key" }),
      }),
    );
  });

  it("sends the stored API key when fetching a correlation regime timeline", async () => {
    vi.stubGlobal("localStorage", {
      getItem: vi.fn(() => "remote-test-key"),
      setItem: vi.fn(),
      removeItem: vi.fn(),
    });
    const regime = {
      labels: ["A", "B"],
      dates: ["2024-01-01"],
      density: [0.5],
      smoothed: [0.5],
      fused: [0],
      episodes: [],
      params: {},
    };
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ regime }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const { api } = await loadApiModule();

    await expect(api.getCorrelationAnalysis("A,B", 90, "pearson", true)).resolves.toEqual({ regime });
    expect(fetchMock).toHaveBeenCalledWith(
      "/correlation/analysis?codes=A%2CB&days=90&method=pearson&include_regime=true",
      expect.objectContaining({
        headers: expect.objectContaining({ Authorization: "Bearer remote-test-key" }),
      }),
    );
  });

  it("resolves authorization errors through the active i18n key", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail: "server fallback" }), {
          status: 401,
          headers: { "content-type": "application/json" },
        }),
      ),
    );

    const apiModule = await loadApiModule();
    const { default: i18n } = await import("@/i18n");
    i18n.addResource(
      "en",
      "translation",
      "agent.authRequired",
      "Add an API key in Settings.",
    );
    await i18n.changeLanguage("en");

    expect(apiModule.AUTH_REQUIRED_MESSAGE).toBe("Add an API key in Settings.");
    await expect(apiModule.api.getCorrelationAnalysis("A,B", 90, "pearson", false)).rejects.toMatchObject({
      status: 401,
      message: "Add an API key in Settings.",
    } satisfies Partial<ApiError>);
  });
});

describe("API failure recovery", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubEnv("VITE_API_TIMEOUT_MS", "1000");
    vi.stubGlobal("localStorage", { getItem: () => "", setItem: vi.fn(), removeItem: vi.fn() });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  function hangUntilAbort(signal: AbortSignal) {
    return new Promise<never>((_, reject) => {
      signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    });
  }

  it("bounds a stalled conversation-list request and clears its timer", async () => {
    vi.stubGlobal("fetch", vi.fn((_url, init) => hangUntilAbort(init.signal)));
    const { api } = await loadApiModule();
    const pending = expect(api.listSessions()).rejects.toMatchObject({
      code: "request_timeout", message: expect.stringContaining("timed out"),
    });
    await vi.advanceTimersByTimeAsync(1000);
    await pending;
    expect(vi.getTimerCount()).toBe(0);
  });

  it("keeps the timeout active while reading a stalled response body", async () => {
    vi.stubGlobal("fetch", vi.fn(async (_url, init) => ({
      ok: true,
      text: () => hangUntilAbort(init.signal),
    })));
    const { api } = await loadApiModule();
    const pending = expect(api.listSessions()).rejects.toMatchObject({ code: "request_timeout" });
    await vi.advanceTimersByTimeAsync(1000);
    await pending;
  });

  it("explains a failed server connection in the active locale", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const { api } = await loadApiModule();
    await expect(api.listSessions()).rejects.toMatchObject({
      code: "network_error", message: expect.stringContaining("Check that it is running"),
    });
  });

  it("does not replay a timed-out write and reports its uncertain outcome", async () => {
    const fetch = vi.fn((_url, init) => hangUntilAbort(init.signal));
    vi.stubGlobal("fetch", fetch);
    const { api } = await loadApiModule();
    const pending = expect(api.renameSession("session", "new title")).rejects.toMatchObject({
      code: "request_timeout", message: expect.stringContaining("check the current state"),
    });
    await vi.advanceTimersByTimeAsync(1000);
    await pending;
    expect(fetch).toHaveBeenCalledOnce();
  });
});

describe("NIFTY 100 Alpha Zoo requests", () => {
  afterEach(() => vi.unstubAllGlobals());
  it.each(["bench", "compare"] as const)("sends nifty100 unchanged to /alpha/%s", async (kind) => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ status: "ok", job_id: "offline-fixture" }), { headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetch);
    const { api } = await loadApiModule();
    const common = { universe: "nifty100", period: "2021-2024" };
    if (kind === "bench") await api.createAlphaBench({ ...common, zoo: "alpha101", top: 5 });
    else await api.createAlphaCompare({ ...common, alpha_ids: ["alpha101_001", "alpha101_002"], sort: "ir" });
    expect(fetch).toHaveBeenCalledWith(expect.stringMatching(new RegExp(`/alpha/${kind}$`)), expect.objectContaining({ method: "POST" }));
    expect(JSON.parse(fetch.mock.calls[0][1].body as string)).toMatchObject(common);
  });
});

describe("Paper account directory", () => {
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
  it("keeps older accounts accessible and rejects overlapping pages", async () => {
    const page = Array.from({ length: 500 }, (_, i) => ({ id: String(i) }));
    const fetch = vi.fn().mockResolvedValueOnce(Response.json(page))
      .mockResolvedValueOnce(Response.json([{ id: "older" }]))
      .mockResolvedValueOnce(Response.json(page)).mockResolvedValueOnce(Response.json([page[499]]));
    vi.stubGlobal("fetch", fetch);
    const { paperApi } = await loadApiModule();
    expect((await paperApi.list(true))[500].id).toBe("older");
    expect(fetch.mock.calls[1][0]).toBe("/api/paper-accounts?include_hidden=true&limit=500&offset=500");
    await expect(paperApi.list()).rejects.toThrow();
  });
});
