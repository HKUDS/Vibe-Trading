import { useEffect, useRef, useState } from "react";
import { ArrowUpRight, Newspaper } from "lucide-react";
import { Link, useLocation, useSearchParams } from "react-router";
import { useTranslation } from "react-i18next";
import { newsSymbol, readNews, useMarketRefresh, type Article } from "./marketReads";
import { Listen } from "./NewsPlayer";
import { refreshNews, useSpeech } from "./newsSpeech";

export function Headlines({ hidden }: { hidden: boolean }) {
  const symbol = newsSymbol(useTranslation().i18n.language);
  return <Channel key={symbol} symbol={symbol} hidden={hidden}/>;
}

export function NewsPage() {
  const symbol = newsSymbol(useTranslation().i18n.language);
  const [params] = useSearchParams();
  const { state, key } = useLocation();
  const top = useRef<HTMLDivElement>(null);
  useEffect(() => { top.current?.scrollIntoView?.({ block: "start" }); }, [key]);
  return <div ref={top}>
    <Channel key={symbol} symbol={symbol} reader selected={params.get("story")} initial={state?.article}/>
  </div>;
}

function Channel({ symbol, hidden = false, reader, selected, initial }: {
  symbol: string; hidden?: boolean; reader?: boolean; selected?: string | null; initial?: Article;
}) {
  const { t, i18n } = useTranslation();
  const [local, show] = useState<Article[]>();
  const [error, fail] = useState(false);
  const [version, refresh] = useState(0);
  const broadcast = useSpeech();
  const live = broadcast.live && broadcast.symbol === symbol;
  const articles = live ? broadcast.feed : local;
  const failed = live ? broadcast.failed : error;
  const retry = () => live ? void refreshNews() : refresh(v => v + 1);
  useMarketRefresh(!hidden && !live, retry);
  useEffect(() => {
    if (live) return;
    const controller = new AbortController();
    readNews(symbol, controller.signal).then(rows => {
      if (controller.signal.aborted) return;
      show(rows);
      fail(false);
    }).catch(() => { if (!controller.signal.aborted) fail(true); });
    return () => controller.abort();
  }, [symbol, version, live]);

  // Keep the story open even after it falls out of the provider's latest batch.
  const match = articles?.find(a => a.url === selected);
  const [pinned, pin] = useState<Article>();
  useEffect(() => { if (match) pin(match); }, [match]);
  if (hidden) return null;
  const current = selected ? match ?? [pinned, initial].find(a => a?.url === selected && /^https?:\/\//i.test(selected)) : articles?.[0];
  const today = new Date().toDateString();
  const time = (article: Article, full = false) => {
    const date = new Date(article.published ?? "");
    if (!Number.isFinite(date.getTime())) return <span>—</span>;
    const sameDay = date.toDateString() === today;
    return <time dateTime={date.toISOString()} title={date.toLocaleString(i18n.language)}
      className="shrink-0 text-xs tabular-nums text-muted-foreground">
      {date.toLocaleString(i18n.language, {
        ...(!sameDay || full ? { month: "numeric", day: "numeric" } : {}),
        ...(sameDay || full || reader ? { hour: "2-digit", minute: "2-digit", hour12: false } : {}),
      })}
    </time>;
  };
  const label = <><Newspaper className="text-[#df751f]" size={15} aria-hidden="true"/>{t("layout.news")}{symbol && <bdi className="text-xs text-muted-foreground">{symbol}</bdi>}</>;
  const status = failed ? <button type="button" className="py-1 text-xs underline" onClick={retry}>{t("home.newsFailed")}</button>
    : !articles?.length && <p className="py-2 text-sm text-muted-foreground">{t(articles ? "home.noNews" : "desk.loading")}</p>;
  const rows = (reader ? articles : articles?.slice(0, 3))?.map(article =>
    <Link key={article.url} to={"/news?story=" + encodeURIComponent(article.url)} state={{ article }}
      aria-current={reader && article === current ? "page" : undefined} title={article.title}
      className={reader ? "block border-b px-3 py-3 hover:bg-muted aria-[current=page]:bg-muted" : "flex min-w-0 items-baseline gap-3 py-2 hover:underline"}>
      {reader ? <span className="mb-1 flex items-center gap-2 text-xs text-muted-foreground">{time(article)}<bdi className="truncate">{article.source}</bdi></span> : time(article)}
      <span dir="auto" className={reader ? "block text-sm leading-relaxed" : "truncate"}>{article.title}</span>
    </Link>);

  if (!reader) return <section aria-label={t("layout.news")} className="min-w-0">
    <div className="flex items-center justify-between">
      <Link to="/news" className="flex min-h-9 items-center gap-1.5 font-medium hover:underline">
        {label}<ArrowUpRight size={14} aria-hidden="true"/>
      </Link>
      <Listen rows={articles} compact/>
    </div>
    {status}{rows}
  </section>;

  return <div className="mx-auto max-w-6xl p-4 md:p-8">
    <div className="mb-3 flex items-center justify-between">
      <h1 className="flex items-center gap-2 text-lg font-semibold max-md:sr-only">{label}</h1>
      <Listen rows={articles}/>
    </div>
    <div className="grid gap-6 md:border-t lg:grid-cols-[minmax(18rem,2fr)_3fr]">
      <div className="min-w-0 lg:max-h-[calc(100svh-10rem)] lg:overflow-y-auto">{status}{rows}</div>
      <div className="order-first min-w-0 md:pt-6 lg:order-last lg:px-5">
        {current ? <article className="space-y-5 break-words">
          <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground"><bdi>{current.source}</bdi>{time(current, true)}</div>
          <h2 dir="auto" className="text-2xl font-semibold leading-snug">{current.title}</h2>
          {current.snippet && <p dir="auto" className="leading-loose">{current.snippet}</p>}
          <div className="flex flex-wrap items-center gap-4">
            <Listen rows={[current]} single/>
            <a href={current.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-sm underline underline-offset-4">
              {t("home.readOriginal")}<ArrowUpRight size={15}/>
            </a>
          </div>
        </article> : selected && !!articles?.length && <p>{t("home.noNews")}</p>}
      </div>
    </div>
  </div>;
}
