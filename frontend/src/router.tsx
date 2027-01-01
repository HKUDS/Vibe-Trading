import { Suspense, lazy, type ComponentType } from "react";
import { createBrowserRouter } from "react-router";
import { useTranslation } from "react-i18next";
import { Layout } from "@/components/layout/Layout";

const News = lazy(() => import("@/components/chat/Headlines").then(m => ({ default: m.NewsPage })));
const Home = lazy(() => import("@/pages/Home").then((m) => ({ default: m.Home })));
// Start the desktop entry chunk alongside the locale. React Router can render
// the resolved page directly without a second Suspense reveal on first load.
const loadAgent = () => import("@/pages/Agent");
const Agent = lazy(() => loadAgent().then((m) => ({ default: m.Agent })));
const Desk = lazy(() => import("@/pages/Desk").then((m) => ({ default: m.Desk })));
const DeskEdit = lazy(() => import("@/pages/DeskEdit").then((m) => ({ default: m.DeskEdit })));
const DeskRun = lazy(() => import("@/pages/DeskRun").then((m) => ({ default: m.DeskRun })));
const RunDetail = lazy(() =>
  import("@/pages/RunDetail").then((m) => ({ default: m.RunDetail })),
);
const Compare = lazy(() =>
  import("@/pages/Compare").then((m) => ({ default: m.Compare })),
);
const HistoryStorage = lazy(() => import("./components/settings/HistoryStorageSettings").then(m => ({ default: m.HistoryStorageSettings })));
const Settings = lazy(() =>
  import("@/pages/Settings").then((m) => ({ default: m.Settings })),
);
const Runtime = lazy(() =>
  import("@/pages/Runtime").then((m) => ({ default: m.Runtime })),
);
const Scheduled = lazy(() =>
  import("@/pages/Scheduled").then((m) => ({ default: m.Scheduled })),
);
const Reports = lazy(() =>
  import("@/pages/Reports").then((m) => ({ default: m.Reports })),
);
const Projects = lazy(() =>
  import("@/pages/Projects").then((m) => ({ default: m.Projects })),
);
const ResearchLab = lazy(() => import("@/pages/ResearchLab").then((m) => ({ default: m.ResearchLab })));
const PaperTrading = lazy(() => import("@/pages/PaperTrading").then((m) => ({ default: m.PaperTrading })));
const Portfolio = lazy(() =>
  import("@/pages/Portfolio").then((m) => ({ default: m.Portfolio })),
);
const Correlation = lazy(() =>
  import("@/pages/Correlation").then((m) => ({ default: m.Correlation })),
);
const AlphaZoo = lazy(() =>
  import("@/pages/AlphaZoo").then((m) => ({ default: m.AlphaZoo })),
);
const OptionsLab = lazy(() =>
  import("@/pages/OptionsLab").then((m) => ({ default: m.OptionsLab })),
);

function PageLoader() {
  const { t } = useTranslation();
  return (
    <div role="status" className="flex h-[60vh] items-center justify-center text-muted-foreground">
      {t("settings.loading")}
    </div>
  );
}

function wrap(Component: ComponentType) {
  return (
    <Suspense fallback={<PageLoader />}>
      <Component />
    </Suspense>
  );
}

const Connect = lazy(() => import("@/pages/Connect"));

const initialChat = window.vibeDesktop && window.location.pathname === "/"
  ? { lazy: () => loadAgent().then(({ Agent }) => ({ Component: Agent })), hydrateFallbackElement: <PageLoader /> }
  : { element: wrap(Agent) };

export const router = createBrowserRouter([
  ...(!window.vibeDesktop ? [{ path: "/connect", element: wrap(Connect) }] : []),
  {
    element: <Layout />,
    children: [
      { path: "/", ...initialChat },
      { path: "/about", element: wrap(Home) },
      { path: "/news", element: wrap(News) },
      { path: "/agent", element: wrap(Agent) },
      { path: "/desk", element: wrap(Desk) },
      { path: "/desk/edit", element: wrap(DeskEdit) },
      { path: "/desk/runs/:runId", element: wrap(DeskRun) },
      { path: "/runtime", element: wrap(Runtime) },
      { path: "/scheduled", element: wrap(Scheduled) },
      { path: "/reports", element: wrap(Reports) },
      { path: "/projects", element: wrap(Projects) },
      { path: "/projects/:projectId", element: wrap(Projects) },
      { path: "/research-lab", element: wrap(ResearchLab) },
      { path: "/paper-trading", element: wrap(PaperTrading) },
      { path: "/portfolio", element: wrap(Portfolio) },
      { path: "/settings", element: wrap(Settings) },
      { path: "/history-storage", element: wrap(HistoryStorage) },
      { path: "/runs/:runId", element: wrap(RunDetail) },
      { path: "/compare", element: wrap(Compare) },
      { path: "/correlation", element: wrap(Correlation) },
      { path: "/options", element: wrap(OptionsLab) },
      { path: "/alpha-zoo", element: wrap(AlphaZoo) },
      { path: "/alpha-zoo/bench", element: wrap(AlphaZoo) },
      { path: "/alpha-zoo/compare", element: wrap(AlphaZoo) },
      { path: "/alpha-zoo/:alphaId", element: wrap(AlphaZoo) },
    ],
  },
]);
