import { initialLocaleReady } from "./i18n";
import { StrictMode, Suspense, use } from "react";
import { createRoot } from "react-dom/client";
import { RouterProvider } from "react-router";
import { Toaster } from "sonner";
import { ErrorBoundary } from "./components/common/ErrorBoundary";
import { router } from "./router";
import "highlight.js/styles/github-dark-dimmed.min.css";
import "./index.css";

// Only web clients are installable. The desktop protocol forwards unknown
// assets to the local API, which must not be started by an install probe.
if (!window.vibeDesktop) {
  const manifest = document.createElement("link");
  manifest.rel = "manifest";
  manifest.href = "/manifest.webmanifest";
  document.head.appendChild(manifest);
}

const prefetchMiniEquityChart = () => {
  void import("@/components/charts/MiniEquityChart");
};

const idleWindow = window as Window & {
  requestIdleCallback?: (
    callback: IdleRequestCallback,
    options?: IdleRequestOptions,
  ) => number;
};

if (!window.vibeDesktop && typeof idleWindow.requestIdleCallback === "function") {
  idleWindow.requestIdleCallback(prefetchMiniEquityChart, { timeout: 2000 });
} else if (!window.vibeDesktop) {
  window.setTimeout(prefetchMiniEquityChart, 0);
}

function LocalizedRouter() {
  if (initialLocaleReady) use(initialLocaleReady);
  return <RouterProvider router={router} />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary>
      {/* The desktop locale and chat route load concurrently. Let React
          commit them together instead of throttling a second reveal. */}
      {window.vibeDesktop ? <LocalizedRouter /> : <Suspense fallback={<div role="status" aria-busy="true" className="m-6 h-12 rounded-xl bg-muted motion-safe:animate-pulse" />}>
        <LocalizedRouter />
      </Suspense>}
      <Toaster position="bottom-right" richColors closeButton duration={3500} />
    </ErrorBoundary>
  </StrictMode>
);
