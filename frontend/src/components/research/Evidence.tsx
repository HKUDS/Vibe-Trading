import { createContext, useContext, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Check, Plus, X } from "lucide-react";

type Fact = { symbol: string; text: string; url?: string };
const sides = ["bull", "bear"] as const;
export type Entry = Fact & { side: typeof sides[number] };
type Board = { entries: Entry[]; change: (items: Entry[]) => void };
const EvidenceContext = createContext<Board | null>(null);

export function Assign({ fact }: { fact: Fact }) {
  const board = useContext(EvidenceContext);
  const { t } = useTranslation();
  if (!board) return null;
  const current = board.entries.find(e => e.symbol === fact.symbol && e.url === fact.url && (e.url || e.text === fact.text));
  return <div className="flex flex-wrap items-center gap-2 text-xs">
    <span className="text-muted-foreground">{t("desk.evidence")}</span>
    {sides.map(side => <button key={side} type="button" aria-pressed={current?.side === side}
      className="inline-flex items-center gap-1 rounded-lg border px-2 py-1.5 hover:bg-muted aria-pressed:bg-foreground aria-pressed:text-background"
      onClick={() => {
        const rest = board.entries.filter(e => e !== current);
        board.change(current?.side === side ? rest : [{ ...fact, side }, ...rest]);
      }}>
      {current?.side === side ? <Check size={12}/> : <Plus size={12}/>}{t(`desk.${side}`)}
    </button>)}
  </div>;
}

export function Evidence({ entries, change, children, ask }: Board & { children: ReactNode; ask: (prompt: string) => void }) {
  const { t } = useTranslation();
  return <EvidenceContext.Provider value={{ entries, change }}>
    {children}
    {!!entries.length && <details className="sticky bottom-0 z-10 rounded-xl border bg-card text-xs shadow-lg">
      <summary className="cursor-pointer p-3 font-medium">{t("desk.evidence")}
        {sides.map(side => <span key={side} className="ms-3">{t(`desk.${side}`)} · {entries.filter(e => e.side === side).length}</span>)}
      </summary>
      <div className="max-h-52 divide-y overflow-auto px-3">
        {entries.map((e, i) => <div key={i} className="flex items-center gap-2 py-2">
          <div className="min-w-0 flex-1 break-words">
            <strong>{t(`desk.${e.side}`)} · <bdi>{e.symbol}</bdi></strong>
            {e.url ? <a className="block underline" href={e.url} target="_blank" rel="noopener noreferrer">{e.text}</a> : <p>{e.text}</p>}
          </div>
          <button type="button" className="p-2" aria-label={t("desk.remove") + " · " + e.symbol}
            onClick={() => change(entries.filter(row => row !== e))}><X size={14}/></button>
        </div>)}
      </div>
      <button type="button" className="m-3 rounded-lg bg-primary px-3 py-2 text-primary-foreground"
        onClick={() => ask([t("studio.cases"), entries.some(e => e.url) && t("studio.verify"),
          ...entries.map(e => [t(`desk.${e.side}`), e.symbol, e.url ? JSON.stringify(e.text) : e.text, e.url].filter(Boolean).join(" · ")),
        ].filter(Boolean).join("\n"))}>{t("paper.askAgent")} <span aria-hidden="true">↗</span></button>
    </details>}
  </EvidenceContext.Provider>;
}
