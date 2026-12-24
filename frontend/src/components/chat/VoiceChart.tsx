import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Mic, Square } from "lucide-react";
import { useVoiceInput } from "./useVoiceInput";
import { request } from "@/lib/api";

type Hit = { symbol: string; name?: string; exchange?: string };

function instrument(text: string) {
  return text.trim().replace(/^(?:请)?(?:帮我)?(?:打开|查看|显示|调出|看看)\s*|^(?:please )?(?:show me|show|open|load) (?:the )?(?:chart (?:for|of) )?/i, "")
    .replace(/[。？！,.!?]+$/, "").replace(/(?:的)?(?:股价)?(?:走势图|行情图|图表|K线图|走势)$| chart$/i, "")
    .trim().replace(/^(?:[A-Z] ){1,5}[A-Z]$/, s => s.replace(/ /g, ""));
}

export function VoiceChart({ load }: { load: (symbol: string) => void }) {
  const { t } = useTranslation();
  const [busy, wait] = useState(false);
  const [text, show] = useState("");
  const [query, edit] = useState("");
  const [results, list] = useState<Hit[]>();
  const [error, fail] = useState("");
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  const voice = useVoiceInput(value => {
    show(value);
    edit(instrument(value).slice(0, 64));
  });
  function listen() {
    show("");
    fail("");
    list(undefined);
    void voice.toggle();
  }
  async function search() {
    const controller = new AbortController();
    pending.current = controller;
    wait(true);
    fail("");
    list(undefined);
    try {
      const data = await request<{ results: Hit[] }>("/api/market/symbols", {
        method: "POST", body: JSON.stringify({ query }), signal: controller.signal,
      });
      if (!controller.signal.aborted) list(data.results);
    } catch {
      if (!controller.signal.aborted) fail(t("home.priceUnavailable"));
    } finally { if (!controller.signal.aborted) wait(false); }
  }
  return <div className="space-y-2">
    <div className="flex flex-wrap items-center gap-2">
    <button type="button" disabled={busy || (voice.busy && !voice.recording)} aria-pressed={voice.recording} title={t("home.voiceHint")}
      onClick={listen}
      className="flex items-center gap-2 rounded-lg border px-3 py-2 hover:bg-muted aria-pressed:text-danger">
      {voice.recording ? <Square size={14}/> : <Mic size={14}/>}
      {voice.recording ? t("home.stopVoice") : voice.busy ? t("desk.loading") : t("home.voiceChart")}
    </button>
    <span className="min-w-0 flex-1 basis-36 text-muted-foreground">{t("home.voiceHint")}</span>
    </div>
    {(voice.failed || error) && <p role="alert" className="text-danger">{error || t("home.voiceFailed")}</p>}
    {text && <div className="space-y-2 rounded-lg bg-muted/50 p-2">
      <p dir="auto">“{text}”</p>
      <form className="flex gap-1" onSubmit={e => { e.preventDefault(); if (query.trim() && !busy) void search(); }}>
        <input className="min-w-0 flex-1 rounded-lg border bg-background px-2 py-2" aria-label={t("home.voiceChart")}
          value={query} maxLength={64} disabled={busy} onChange={e => { edit(e.target.value); list(undefined); }}/>
        <button className="rounded-lg border px-3" disabled={!query.trim() || busy}>{t("alphaZoo.search")}</button>
      </form>
      {results?.length === 0 && <p>{t("home.noSymbol")}</p>}
      {results?.map((hit, i) => <button key={i} type="button" onClick={() => { show(""); load(hit.symbol); }}
        className="block w-full rounded-lg bg-card px-2 py-2 text-start hover:text-primary">
        <strong>{hit.symbol}</strong> · {hit.name || hit.exchange}
      </button>)}
    </div>}
  </div>;
}
