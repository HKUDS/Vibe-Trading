import { defineConfig, loadEnv, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";

// Electron opens chat on every local launch. Let Chromium discover the chat
// graph while it parses the document, without preloading it on web deep links.
function desktopEntry(): Plugin {
  return {
    name: "desktop-chat-entry",
    apply: "build",
    enforce: "post",
    generateBundle(_, bundle) {
      const html = bundle["index.html"];
      const chat = Object.values(bundle).find(chunk =>
        chunk.type === "chunk" && chunk.facadeModuleId?.endsWith("/src/pages/Agent.tsx"));
      if (html?.type !== "asset" || typeof html.source !== "string" || chat?.type !== "chunk") {
        this.error("Expected the HTML and chat entries for desktop startup");
      }
      const source = html.source;
      const seen = new Set<string>();
      const links: string[] = [];
      function preload(file: string) {
        if (seen.has(file)) return;
        seen.add(file);
        const chunk = bundle[file];
        if (chunk?.type !== "chunk") return;
        if (!source.includes(`"/${file}"`)) {
          links.push(`<link rel="modulepreload" crossorigin href="/${file}">`);
        }
        for (const dependency of chunk.imports) preload(dependency);
      }
      preload(chat.fileName);
      for (const css of chat.viteMetadata?.importedCss ?? []) {
        links.push(`<link rel="preload" as="style" href="/${css}" crossorigin>`);
      }
      this.emitFile({ type: "asset", fileName: "desktop.html",
        source: source.replace("</head>", links.join("\n") + "\n</head>") });
    },
  };
}

const PROXY_PATHS = [
  "/api",
  "/data",
  "/auth",
  "/sessions",
  "/settings/llm",
  "/settings/data-sources",
  "/settings/custom-providers",
  "/channels",
  "/mandate",
  "/live",
  "/upload",
  "/shadow-reports",
  "/scheduled-runs",
  "/options",
];

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const apiTarget = env.VITE_API_URL || "http://127.0.0.1:8899";
  const apiProxy = { target: apiTarget, changeOrigin: true };
  const apiProxyWithHtmlFallback = {
    ...apiProxy,
    bypass(req: { headers: { accept?: string } }) {
      if (req.headers.accept?.includes("text/html")) {
        return "/index.html";
      }
    },
  };

  return {
    plugins: [react(), desktopEntry()],
    resolve: {
      alias: { "@": path.resolve(import.meta.dirname, "./src") },
    },
    server: {
      port: 5899,
      proxy: {
        ...Object.fromEntries(PROXY_PATHS.map((p) => [p, apiProxy])),
        // SPA RunDetail page — only the two-segment ``/runs/{id}``
        // form should fall back to ``index.html`` on browser navigation.
        // ``/runs/{id}/code`` and ``/runs/{id}/pine`` are API-only and
        // must keep proxying to the backend even when Accept is text/html.
        "^/runs/[^/]+/?$": apiProxyWithHtmlFallback,
        "/runs": apiProxy,
        "/correlation": apiProxyWithHtmlFallback,
        // /options is both the SPA Options Lab route and an API prefix
        // (/options/payoff, /options/chain) — same dual role as /correlation.
        // Overrides the plain PROXY_PATHS entry above.
        "/options": apiProxyWithHtmlFallback,
        "^/alpha(?:/|$)": apiProxy,
      },
    },
    build: {
      rollupOptions: {
        output: {
          manualChunks: (id: string) => {
            if (id.includes("/node_modules/lucide-react/")) return "vendor-icons";
            if (/node_modules\/(react|react-dom|react-router)\//.test(id)) return "vendor-react";
            if (/node_modules\/echarts\/lib\/chart\//.test(id)) return "vendor-series";
            if (/node_modules\/zrender\//.test(id)) return "vendor-renderer";
            return undefined;
          },
        },
      },
    },
  };
});
