import { useMemo, useRef, useState } from "react";
import { ListTree, Search, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { StoredAgentMessage } from "@/stores/agent";
import { createPortal } from "react-dom";
import { useDialogFocus } from "@/components/command/useDialogFocus";
// Keep the exact editable attachment in the message. Only collapse the suffix
// used by the paper-account links, never arbitrary JSON in ordinary prompts.
function paperContext(text: string) {
  const at = text.lastIndexOf(" · ");
  if (at < 1) return "";
  const ref = text.slice(at + 3);
  return /^(?:run_id="[^"\n]+"|id=[\w-]+|\{"(?:strategy_ref|source_id|snapshot_id)":.*\})$/.test(ref)
    ? text.slice(at) : "";
}

interface Props {
  messages: StoredAgentMessage[];
  onJump: (index: number) => void;
}

export function QuestionNavigator({ messages, onJump }: Props) {
  const { t } = useTranslation();
  const questions = useMemo(() => messages.flatMap((m, index) => {
    if (m.type !== "user") return [];
    const files = m.meta?.attachments ?? (m.meta?.attachment ? [m.meta.attachment] : []);
    const reference = paperContext(m.content);
    const content = reference ? m.content.slice(0, -reference.length) : m.content;
    const text = content.trim() || files.map(file => file.filename).join(", ") || "—";
    return [{ index, text }];
  }), [messages]);
  const [open, setOpen] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const close = () => {
    setOpen(false);
    trigger.current?.focus();
  };
  const input = useRef<HTMLInputElement>(null);
  useDialogFocus(open && questions.length >= 2, panel, close, { initial: input });
  if (questions.length < 2) return null;
  const label = t("turn.jumpToPrompt");
  return <>
    <button type="button" ref={trigger} title={label} aria-label={label} aria-haspopup="dialog"
      className="rounded-full px-3 hover:bg-muted" onClick={() => setOpen(true)}>
      <ListTree aria-hidden className="size-4" />
    </button>
    {open && createPortal(
      <div className="fixed inset-0 z-[80] bg-scrim/30 p-3" onClick={event => {
        if (event.currentTarget === event.target) close();
      }}>
        <div ref={panel} role="dialog" aria-modal="true" aria-label={label}
          className="mx-auto mt-[10dvh] max-w-lg rounded-xl border bg-background p-3 shadow-lg">
          <div className="mb-2 flex items-center justify-between ps-2 text-sm font-medium">
            {label}
            <button type="button" className="rounded-lg p-2 hover:bg-muted" aria-label={t("shell.close")} onClick={close}>
              <X aria-hidden size={16} />
            </button>
          </div>
          <QuestionList input={input} questions={questions} onJump={index => { close(); onJump(index); }} />
        </div>
      </div>, document.body)}
  </>;
}

function QuestionList({ questions, onJump, input }: {
  input: React.RefObject<HTMLInputElement | null>;
  questions: { index: number; text: string }[];
  onJump: Props["onJump"];
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const matches = questions.map((q, i) => ({ ...q, number: i + 1 }))
    .filter(q => q.text.toLowerCase().includes(needle)).reverse();
  return <div onKeyDown={event => {
    if (event.nativeEvent.isComposing) return;
    const controls = Array.from(event.currentTarget.querySelectorAll<HTMLElement>("input,button"));
    const index = controls.indexOf(event.target as HTMLElement);
    if (event.key === "Enter" && index === 0 && matches.length) {
      event.preventDefault();
      onJump(matches[0].index);
    } else if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      event.preventDefault();
      const delta = event.key === "ArrowUp" ? -1 : 1;
      controls[(index + controls.length + delta) % controls.length]?.focus();
    }
  }}>
    <label className="mb-1 flex items-center gap-2 rounded-lg border bg-background px-2 focus-within:ring-1 focus-within:ring-ring">
      <Search size={14} aria-hidden className="shrink-0 text-muted-foreground" />
      <input ref={input} value={query} onChange={e => setQuery(e.target.value)}
        aria-label={t("turn.findQuestion")} placeholder={t("turn.findQuestion")}
        className="h-11 min-w-0 flex-1 bg-transparent text-base outline-none md:text-sm" />
      <span className="text-xs tabular-nums text-muted-foreground">{matches.length}</span>
    </label>
    <ol className="max-h-[min(42dvh,24rem)] overflow-y-auto overscroll-contain">
      {matches.map(q => <li key={q.index}>
        <button type="button" aria-label={`${q.number} ${q.text}`} onClick={() => onJump(q.index)}
          className="flex min-h-11 w-full items-baseline gap-2 rounded-lg px-2 py-2 text-start hover:bg-muted focus-visible:bg-muted focus-visible:outline-offset-[-2px]">
          <span className="shrink-0 font-mono text-xs text-muted-foreground">{q.number}</span>
          <span dir="auto" className="line-clamp-2 min-w-0 [overflow-wrap:anywhere]">{q.text}</span>
        </button>
      </li>)}
    </ol>
    {!matches.length && <p role="status" className="px-2 py-4 text-xs text-muted-foreground">{t("turn.noQuestions")}</p>}
  </div>;
}
