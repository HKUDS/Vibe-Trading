import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "react-router";
import { Pause, Play, SkipBack, SkipForward, Square, Volume2, VolumeOff } from "lucide-react";
import { newsSymbol, useMarketRefresh, type Article } from "./marketReads";
import { pauseNews, preference, rates, refreshNews, startNews, stepNews, stopNews, useSpeech } from "./newsSpeech";

const button = "inline-flex shrink-0 items-center justify-center gap-2 rounded-lg p-2 text-sm hover:bg-accent disabled:opacity-40";

export function Listen({ rows, single = false, compact = false }: { rows?: Article[]; single?: boolean; compact?: boolean }) {
  const { t, i18n } = useTranslation();
  const { live, queue, mic } = useSpeech();
  const on = single ? !live && !!queue.length && queue[0].url === rows?.[0]?.url : live;
  const label = t(on ? "live.stop" : single ? "home.readStory" : "home.broadcast");
  return <button type="button" aria-label={label} title={label} aria-pressed={on}
    disabled={!on && (mic || !rows?.length)} className={button + " aria-pressed:text-primary"}
    onClick={() => on ? stopNews() : startNews(newsSymbol(i18n.language), rows!, !single)}>
    {on ? <VolumeOff size={16}/> : <Volume2 size={16}/>}{!compact && label}
  </button>;
}

function Speed() {
  const { t } = useTranslation();
  const rate = useSpeech(s => s.rate);
  return <select aria-label={t("home.speed")} title={t("home.speed")} value={rate} className="rounded-md bg-transparent p-1 text-sm"
    onChange={e => preference("rate", Number(e.target.value))}>
    {rates.map(r => <option key={r} value={r}>{r}×</option>)}
  </select>;
}

export function NewsSettings() {
  const { t, i18n } = useTranslation();
  const settings = useSpeech();
  return <section className="space-y-3 border-t pt-3 text-sm">
    <div className="flex items-center justify-between gap-2">
      <label className="flex items-center gap-2 font-medium">
        <input type="checkbox" checked={settings.live} disabled={settings.mic && !settings.live}
          onChange={e => e.target.checked ? startNews(newsSymbol(i18n.language), [], true) : stopNews()}/>
        {t("home.broadcast")}
      </label>
      <label>{t("home.speed")} <Speed/></label>
    </div>
    <div className="flex flex-wrap gap-x-6 gap-y-2 text-muted-foreground">
      {(["summary", "background"] as const).map(key => <label key={key} className="flex items-center gap-2">
        <input type="checkbox" checked={settings[key]} onChange={e => preference(key, e.target.checked)}/>
        {t(key === "summary" ? "home.includeSummary" : "home.keepPlaying")}
      </label>)}
    </div>
  </section>;
}

export function NewsPlayer() {
  const { t, i18n } = useTranslation();
  const { pathname } = useLocation();
  const { live, queue, index, mic, symbol, paused, background, failed } = useSpeech();
  const current = queue[index];
  useMarketRefresh(live, refreshNews);
  useEffect(() => {
    // Chromium may populate the local voice list asynchronously on first access.
    window.speechSynthesis?.getVoices();
    window.addEventListener("pagehide", stopNews);
    return () => { window.removeEventListener("pagehide", stopNews); stopNews(); };
  }, []);
  useEffect(() => {
    if ((live || current) && symbol !== newsSymbol(i18n.language)) stopNews();
  }, [symbol, i18n.language, live, current]);
  useEffect(() => {
    if (!useSpeech.getState().background) stopNews();
  }, [pathname]);
  useEffect(() => {
    if (background) return;
    const hide = () => { if (document.hidden) stopNews(); };
    document.addEventListener("visibilitychange", hide);
    return () => document.removeEventListener("visibilitychange", hide);
  }, [background]);
  if (!live && !current) return null;
  const toggle = t(paused ? "automation.resume" : "automation.pause");
  return <aside aria-label={t("home.broadcast")} className="flex shrink-0 items-center gap-1 border-t bg-card px-2 py-1.5 text-sm md:px-5">
    <Volume2 size={16} className="me-1 shrink-0 text-orange-600"/>
    {current ? <Link to={"/news?story=" + encodeURIComponent(current.url)} state={{ article: current }}
      className="flex-1 truncate hover:underline" title={current.title}>{current.title}</Link>
      : <span className="flex-1 truncate">{t(failed ? "home.newsFailed" : "home.waitNews")}</span>}
    {live && <button className={button} disabled={!index || mic} aria-label={t("reports.previous")} onClick={() => stepNews(-1)}><SkipBack size={16}/></button>}
    <button className={button} disabled={mic} aria-label={toggle} onClick={pauseNews}>{paused || mic ? <Play size={16}/> : <Pause size={16}/>}</button>
    {live && <button className={button} disabled={!current || mic} aria-label={t("reports.next")} onClick={() => stepNews(1)}><SkipForward size={16}/></button>}
    <Speed/>
    <button className={button} aria-label={t("live.stop")} onClick={stopNews}><Square size={15}/></button>
  </aside>;
}
