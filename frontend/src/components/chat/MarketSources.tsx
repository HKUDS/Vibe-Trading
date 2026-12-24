import { marketData, readNews, useMarketRefresh } from "./marketReads";
import { Assign } from "../research/Evidence";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Clock3, ExternalLink } from "lucide-react";

type Session = {
  market: "a_share" | "hk_equity" | "us_equity" | "crypto";
  state: "pre" | "open" | "break" | "post" | "closed";
  estimated: boolean;
  local_time: string;
};
type Filing = { form: string; date: string; url: string };
type Item = { title: string; url: string; date: string };

function Sessions() {
  const { t } = useTranslation();
  const [rows, setRows] = useState<Session[]>();
  const [version, refresh] = useState(0);
  useMarketRefresh(!!rows, () => refresh(v => v + 1));
  useEffect(() => {
    const controller = new AbortController();
    async function update() {
      try {
        const path = "/api/market/sessions";
        const data = await marketData<{ sessions: Session[] }>(path, controller.signal);
        if (!controller.signal.aborted) setRows(data.sessions);
      } catch {
        if (!controller.signal.aborted) setRows([]);
      }
    }
    void update();
    return () => controller.abort();
  }, [version]);
  return <div aria-label={t("home.marketHours")} role="group" className="flex flex-wrap gap-x-4 gap-y-2 py-2 text-xs">
    {!rows ? t("desk.loading") : !rows.length ? t("home.priceUnavailable") : rows.map(row =>
      <span key={row.market} className="inline-flex items-center gap-1.5">
        <span className={row.state === "open" ? "size-1.5 rounded-full bg-success" : "size-1.5 rounded-full bg-muted-foreground"} />
        {t(`home.${row.market}`)} <bdi className="tabular-nums">{row.local_time}</bdi>
        <span className="text-muted-foreground">{t(`home.${row.state}`)}{row.estimated && " · " + t("home.weekdays")}</span>
      </span>)}
  </div>;
}

export function MarketSources({ initialSymbol = "", showSessions = false }: { initialSymbol?: string; showSessions?: boolean }) {
  const { t, i18n } = useTranslation();
  const [clock, toggleClock] = useState(false);
  const [symbol, setSymbol] = useState(initialSymbol);
  const [feed, setFeed] = useState<"news" | "filings">();
  const [items, setItems] = useState<Item[] | null>();
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  useMarketRefresh(feed === "news" && items !== undefined, () => void read("news", true));
  async function read(kind: "news" | "filings", background = false) {
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setFeed(kind);
    if (!background) setItems(undefined);
    try {
      const { signal } = controller;
      const dates = new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" });
      const rows = kind === "news" ? (await readNews(symbol, signal)).map(row => ({
        title: row.title, url: row.url, date: row.published ? row.source + " · " + dates.format(new Date(row.published)) : row.source,
      })) : (await marketData<{ filings: Filing[] }>("/api/market/filings?symbol=" + encodeURIComponent(symbol), signal))
        .filings.map(row => ({ title: symbol + " · " + row.form, url: row.url, date: row.date }));
      if (!signal.aborted) setItems(rows);
    } catch {
      if (!controller.signal.aborted) setItems(null);
    }
  }

  const button = "inline-flex items-center gap-1.5 rounded-lg border px-3 py-2 hover:bg-muted aria-pressed:bg-muted disabled:opacity-50";
  return <div className="mt-3 space-y-2 text-xs">
    <form className="flex flex-wrap items-center gap-2" onSubmit={e => { e.preventDefault(); if (symbol) void read("news"); }}>
      {!showSessions && <button type="button" className={button} aria-expanded={clock} onClick={() => toggleClock(!clock)}>
        <Clock3 className="size-3.5" />{t("home.marketHours")}
      </button>}
      <input aria-label={t("runDetail.symbol")} placeholder="AAPL · 00700.HK · 600519.SH" dir="ltr"
        className="min-w-0 flex-1 basis-44 rounded-lg border bg-background px-3 py-2" maxLength={40}
        value={symbol} onChange={e => {
          pending.current?.abort();
          setFeed(undefined);
          setSymbol(e.target.value.trim().toUpperCase());
        }} />
      <button type="submit" className={button} aria-pressed={feed === "news"} disabled={!symbol}>{t("layout.news")}</button>
      <button type="button" className={button} aria-pressed={feed === "filings"} disabled={!/^[A-Z]{1,6}(\.US)?$/.test(symbol)}
        onClick={() => void read("filings")}>{t("home.filings")}</button>
    </form>
    {(clock || showSessions) && <Sessions />}
    {feed && (items === undefined ? <p role="status">{t("desk.loading")}</p> :
      items === null ? <p role="alert">{t(feed === "news" ? "home.newsFailed" : "home.filingsFailed")}</p> :
      !items.length ? <p>{t(feed === "news" ? "home.noNews" : "home.noFilings")}</p> :
      <ul className="max-h-64 divide-y overflow-y-auto rounded-xl border bg-card px-3">
        {items.map(row => <li key={row.url}>
          <a href={row.url} target="_blank" rel="noopener noreferrer" className="flex items-center justify-between gap-3 py-3 hover:text-primary">
            <span><bdi className="block text-sm font-medium">{row.title}</bdi><bdi className="text-muted-foreground">{row.date}</bdi></span>
            <ExternalLink className="size-3.5 shrink-0" />
          </a>
          <Assign fact={{ symbol, text: [row.date, row.title].join(" · "), url: row.url }}/>
        </li>)}
      </ul>)}
  </div>;
}
