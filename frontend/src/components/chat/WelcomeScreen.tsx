import { MarketPulse } from "./MarketPulse";
import { Link } from "react-router";
import { useSessionsStore } from "@/stores/sessions";
import { FoldMark } from "@/components/ui/FoldMark";
import { useContentHeight } from "@/hooks/useContentHeight";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Search, ChartPie, FileText, History, ArrowUpRight, TrendingUp, Globe, Sparkles, Users, UserCircle2, NotebookPen, Landmark, Gem } from "lucide-react";


const CATEGORIES = [
  { name: "multiMarketBacktest", icon: TrendingUp, examples: ["adaptStrategy", "crossMarketPortfolio", "btcMacd", "usTechMaxDiv"] },
  { name: "researchAnalysis", icon: Sparkles, examples: ["multiFactorAlpha", "optionsGreeks"] },
  { name: "valueInvesting", icon: Gem, examples: ["valueCommittee", "bottleneckHunter", "thesisTracker", "valuationCheck"] },
  { name: "deskTeams", icon: Users, examples: ["investmentCommittee", "quantStrategyDesk"] },
  { name: "docWebResearch", icon: Globe, examples: ["earningsReport", "macroResearch"] },
  { name: "tradeJournal", icon: NotebookPen, examples: ["analyzeBrokerExport", "diagnoseBehavior"] },
  { name: "tradingConnectors", icon: Landmark, examples: ["checkConnector", "analyzePortfolio", "quoteTrend"] },
  { name: "shadowAccount", icon: UserCircle2, examples: ["trainShadow", "shadowDelta", "shadowReport"] },
] as const;

export const FEATURED = [
  { example: "crossMarketPortfolio", category: "multiMarketBacktest" },
  { example: "thesisTracker", category: "valueInvesting" },
] as const;

export const QUICK_ACTIONS = [
  {
    titleKey: "welcome.tasks.research",
    promptKey: "welcome.tasks.researchPrompt",
    icon: <Search aria-hidden />,
  },
  {
    titleKey: "welcome.tasks.backtest",
    promptKey: "welcome.tasks.backtestPrompt",
    icon: <TrendingUp aria-hidden />,
  },
  {
    titleKey: "welcome.tasks.portfolio",
    promptKey: "welcome.tasks.portfolioPrompt",
    icon: <ChartPie aria-hidden />,
  },
] as const;

interface Props {
  onExample: (prompt: string) => void;
  showWelcome?: boolean;
  children?: React.ReactNode;
}

export function WelcomeScreen({ onExample, showWelcome = true, children }: Props) {
  const { t } = useTranslation();
  // The overview posts a read to /data/bars. Desktop rejects POSTs before
  // the service is ready, so subscribe before mounting its refresh loop.
  // Let the first history snapshot finish before market provider imports
  // compete with chat. Later list refreshes must not remount the overview.
  const historyPending = useSessionsStore(state => state.phase === "initial");
  const [online, setOnline] = useState(!window.vibeDesktop?.onAvailability);
  useEffect(() => window.vibeDesktop?.onAvailability?.(setOnline), []);
  const [selected, setSelected] = useState<string>();
  const fillExample = (prompt: string) => {
    setSelected(prompt);
    onExample(prompt);
  };
  return (
    <div className={showWelcome ? "chat-column research-desk" : "chat-column"}
      onInput={selected ? () => setSelected(undefined) : undefined}>
      {showWelcome && <header className="desk-heading">
        <h1 className="research-question">{t("home.help")}</h1>
      </header>}
      {children}
      {showWelcome && <>
        <Suggestions selected={selected} onExample={fillExample} />
        {online && (!window.vibeDesktop || !historyPending) && <MarketPulse overview onAsk={fillExample} />}
        <div className="mt-10">
          <RecentWork />
        </div>
      </>}
    </div>
  );
}

function RecentWork() {
  const { t } = useTranslation();
  const sessions = useSessionsStore(state => state.sessions);
  const recent = sessions.filter(item => item.title?.trim()).slice(0, 2);
  if (!recent.length) return null;
  return <section className="recent-work" aria-label={t("journey.resume")}>
    <h2><History aria-hidden className="size-4" />{t("journey.resume")}</h2>
    {recent.map(item => <Link key={item.session_id} to={`/agent?session=${encodeURIComponent(item.session_id)}`}
      title={item.title} className="min-w-0 truncate rounded-sm hover:underline focus-visible:outline-primary [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:py-3">{item.title}</Link>)}
    <Link className="rounded-sm text-muted-foreground hover:underline focus-visible:outline-primary [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:py-3" to="/reports">{t("layout.reports")}<ArrowUpRight aria-hidden className="size-4 rtl:-rotate-90" /></Link>
  </section>;
}

export function Suggestions({ onExample, selected, libraryOnly = false }: Pick<Props, "onExample"> & { selected?: string; libraryOnly?: boolean }) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(libraryOnly);
  const library = useContentHeight(open);
  const [visited, setVisited] = useState(libraryOnly);
  const [category, setCategory] = useState(0);
  const tabs = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const choose = (prompt: string) => {
    setOpen(false);
    onExample(prompt);
  };
  const selectExample = (key: typeof CATEGORIES[number]["examples"][number]) => {
    choose(t(`welcome.examples.${key}Prompt`));
  };

  return (
    <div className="welcome-suggestions mt-3 [container-type:inline-size]" onKeyDown={(event) => {
      if (!libraryOnly && open && event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        trigger.current?.focus();
      }
    }}>
      {!libraryOnly && <div className="task-launchers">
        <div className="contents" role="group" aria-label={t("welcome.quickActions")} aria-describedby="suggestion-hint">
          {QUICK_ACTIONS.map(({ titleKey, promptKey, icon }) => (
            <button key={titleKey} type="button" title={t(promptKey)} aria-pressed={selected === t(promptKey)}
              className={selected === t(promptKey) ? "task-launch text-primary" : "task-launch"}
              onClick={() => choose(t(promptKey))}>
              {icon}<span>{t(titleKey)}</span>
            </button>
          ))}
        </div>
        <button type="button" ref={trigger} aria-expanded={open} aria-controls="welcome-examples"
          className="desk-examples" onClick={() => { setVisited(true); setOpen(!open); }}>
          {t("welcome.browseAllExamples")}
          <FoldMark />
        </button>
      </div>}
      <p id="suggestion-hint" className="sr-only">{t("welcome.tasks.hint")}</p>
      <div id="welcome-examples" inert={!open} aria-hidden={!open} className="overflow-hidden motion-safe:transition-[height,opacity] motion-safe:duration-200 aria-hidden:opacity-0">
        <div ref={library} className="pt-4">
        <button type="button"
          className="task-launch" aria-pressed={selected === t("welcome.examples.earningsReportPrompt")}
          onClick={() => selectExample("earningsReport")}>
          <FileText aria-hidden /><span>{t("welcome.examples.earningsReport")}</span>
        </button>

          {visited && <section aria-label={t("welcome.featured")} className="desk-featured">
            {FEATURED.map(({ example, category }) => (
              <button key={example} type="button" className="inline-flex min-h-11 items-center rounded-sm text-start text-sm hover:underline focus-visible:outline-primary" onClick={() => selectExample(example)}>
                <span className="sr-only">{t(`welcome.categories.${category}`)} · </span>
                {t(`welcome.examples.${example}`)}
              </button>
            ))}
          </section>}
          <div id="welcome-example-library" aria-hidden={!open}>
            {visited && <>
              <select className="desk-category" aria-controls="example-list" aria-label={t("welcome.browseAllExamples")} value={category}
                onChange={e => setCategory(Number(e.currentTarget.value))}>
                {CATEGORIES.map(({name}, index) => <option key={name} value={index}>{t(`welcome.categories.${name}`)}</option>)}
              </select>
              <div ref={tabs} className="desk-tabs flex flex-wrap gap-1" role="tablist" aria-label={t("welcome.browseAllExamples")}
                onKeyDown={event => {
                  const forward = i18n.dir() === "rtl" ? "ArrowLeft" : "ArrowRight";
                  const count = CATEGORIES.length;
                  let next: number;
                  if (event.key === "Home") next = 0;
                  else if (event.key === "End") next = count - 1;
                  else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
                    next = (category + (event.key === forward ? 1 : -1) + count) % count;
                  } else return;
                  event.preventDefault();
                  setCategory(next);
                  tabs.current?.querySelectorAll("button")[next]?.focus();
                }}>
                {CATEGORIES.map(({ name, icon: Icon }, index) => (
                  <button key={name} id={`welcome-category-${name}`} type="button" role="tab" tabIndex={index === category ? 0 : -1} aria-selected={index === category} aria-controls="example-list"
                    onClick={() => setCategory(index)}
                    className="suggestion-chip border-transparent text-muted-foreground aria-selected:bg-muted aria-selected:text-foreground">
                    <Icon className="h-4 w-4" aria-hidden />{t(`welcome.categories.${name}`)}
                  </button>
                ))}
              </div>
              <div id="example-list" aria-labelledby={`welcome-category-${CATEGORIES[category].name}`} aria-label={t(`welcome.categories.${CATEGORIES[category].name}`)} role="tabpanel" className="mt-3 grid gap-1 sm:grid-cols-2">
                {CATEGORIES[category].examples.map(example => (
                  <button key={example} type="button" onClick={() => selectExample(example)}
                    className="rounded-lg p-3 text-start hover:bg-muted focus-visible:ring-2 focus-visible:ring-primary/40">
                    <span className="block text-sm font-medium">{t(`welcome.examples.${example}`)}</span>
                    <span className="block text-xs text-muted-foreground">{t(`welcome.examples.${example}Desc`)}</span>
                  </button>
                ))}
              </div>
            </>}
          </div>
        </div>
      </div>
    </div>
  );
}
