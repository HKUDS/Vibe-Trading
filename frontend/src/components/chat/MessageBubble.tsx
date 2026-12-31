import { useTranslation } from "react-i18next";
import { usePhoneLayout } from "@/hooks/usePhoneLayout";
import { AnswerReader } from "./AnswerReader";
import { useCopyText } from "@/lib/clipboard";
import i18n from '@/i18n';
import { Component, lazy, memo, Suspense, useEffect, useState, useRef, type ReactNode } from "react";
import { XCircle, RefreshCw, Copy, Check, Paperclip, Users, Target, Clock3, Ellipsis, GitFork } from "lucide-react";
import ReactMarkdown, { type Options as ReactMarkdownOptions } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import { toast } from "sonner";
import { normalizeMathDelimiters } from "@/lib/markdown";
import { Link } from "react-router";
import { api, downloadGeneratedReport, downloadWrittenOutput } from "@/lib/api";
import type { AgentMessage } from "@/types/agent";
import { useAgentStore, type StoredAgentMessage } from "@/stores/agent";
import { AgentAvatar } from "./AgentAvatar";
import { RunCompleteCard } from "./RunCompleteCard";

// singleDollarTextMath off: dollar amounts ("$150 to $120") must never parse as
// formulas; LLM \(...\)/\[...\] delimiters are normalized to $$ before render.
const remarkPlugins: ReactMarkdownOptions["remarkPlugins"] = [
  remarkGfm,
  [remarkMath, { singleDollarTextMath: false }],
];
// Math fonts and syntax highlighters are only needed for completed answers.
const EnhancedMarkdown = lazy(() => import("./EnhancedMarkdown"));
const markdownComponents: ReactMarkdownOptions["components"] = {
  table: ({ node, ...props }) => {
    void node;
    return (
      <div data-message-table tabIndex={0} className="overflow-x-auto focus-visible:outline-ring">
        <table {...props} />
      </div>
    );
  },
  a: ({ node, ...props }) => {
    void node;
    const report = props.href?.match(/^\/api\/reports\/([0-9a-f]{32})$/);
    if (report) {
      return <a {...props} onClick={(event) => {
        event.preventDefault();
        const filename = event.currentTarget.textContent || "report.pdf";
        void downloadGeneratedReport(report[1], filename).catch(() => {
          toast.error(i18n.t("settings.unknownError"));
        });
      }} />;
    }
    return <a {...props} target="_blank" rel="noopener noreferrer" />;
  },
};
const proseClassName = "prose prose-sm dark:prose-invert max-w-none text-[15px] leading-relaxed prose-p:font-serif prose-p:text-[15.5px] prose-p:leading-[1.75] prose-li:font-serif prose-li:text-[15.5px] prose-li:leading-[1.75] prose-headings:font-sans prose-table:font-sans prose-code:font-mono prose-blockquote:font-sans [&_blockquote_p]:font-sans prose-table:border prose-table:border-border/50 prose-th:bg-muted/30 prose-th:px-3 prose-th:py-1.5 prose-td:px-3 prose-td:py-1.5 prose-th:text-left prose-th:text-xs prose-th:font-medium prose-td:text-xs prose-hr:hidden";

interface MarkdownErrorBoundaryProps {
  content: string;
  children: ReactNode;
}

interface MarkdownErrorBoundaryState {
  failed: boolean;
}

class MarkdownErrorBoundary extends Component<MarkdownErrorBoundaryProps, MarkdownErrorBoundaryState> {
  state: MarkdownErrorBoundaryState = { failed: false };

  static getDerivedStateFromError(): MarkdownErrorBoundaryState {
    return { failed: true };
  }

  componentDidUpdate(previous: MarkdownErrorBoundaryProps) {
    if (this.state.failed && previous.content !== this.props.content) {
      this.setState({ failed: false });
    }
  }

  render() {
    if (this.state.failed) {
      return <span className="whitespace-pre-wrap">{this.props.content}</span>;
    }
    return this.props.children;
  }
}

function SavedNote({ reference }: { reference: string }) {
  const sid = useAgentStore(state => state.sessionId);
  const [note, setNote] = useState<{ title: string; path: string }>();
  useEffect(() => {
    if (!sid) return;
    let active = true;
    // Only turn a model-supplied reference into a link after the attached
    // project confirms both the note and its current revision.
    void api.getSessionProject(sid).then(async ({ project }) => {
      if (!project || !active) return;
      const detail = await api.getProject(project.project_id);
      const found = detail.notes.find(item => item.note_id === reference ||
        item.note_id + "_r" + item.revision === reference);
      if (active && found && detail.project.project_id === project.project_id) {
        setNote({ title: found.subject,
          path: "/projects/" + encodeURIComponent(project.project_id) + "?note=" + encodeURIComponent(found.note_id) });
      }
    }).catch(() => {});
    return () => { active = false; };
  }, [sid, reference]);
  return note ? <Link className="text-primary underline" to={note.path}>{note.title}</Link> : <code>{reference}</code>;
}

const answerComponents: ReactMarkdownOptions["components"] = {
  ...markdownComponents,
  code: ({ node, children, ...props }) => {
    void node;
    if (!props.className && typeof children === "string" && /^note_[a-f0-9]{12}(?:_r[1-9]\d*)?$/.test(children)) {
      return <SavedNote key={children} reference={children} />;
    }
    return <code {...props}>{children}</code>;
  },
};

interface MarkdownContentProps {
  resolveNotes?: boolean;
  content: string;
  streaming?: boolean;
  showCursor?: boolean;
}

export const MarkdownContent = memo(function MarkdownContent({
  content,
  streaming = false,
  showCursor = false,
  resolveNotes = false,
}: MarkdownContentProps) {
  let normalized = content;
  try {
    normalized = normalizeMathDelimiters(content);
  } catch {
    normalized = content;
  }

  const structuralMarkdown = (
    <ReactMarkdown remarkPlugins={remarkPlugins} components={markdownComponents}>
      {normalized}
    </ReactMarkdown>
  );

  return (
    <div data-message-prose className={`${proseClassName} vt-bidi`} dir="auto">
      <MarkdownErrorBoundary content={content}>
        {streaming ? structuralMarkdown : (
          <Suspense fallback={structuralMarkdown}>
            <EnhancedMarkdown
              content={normalized}
              remarkPlugins={remarkPlugins}
              components={resolveNotes ? answerComponents : markdownComponents}
            />
          </Suspense>
        )}
      </MarkdownErrorBoundary>
      {showCursor && (
        <span className="inline-block w-0.5 h-4 bg-primary ml-0.5 animate-pulse align-middle" />
      )}
    </div>
  );
});

function CopyButton({ text, className, showLabel }: { text: string; className?: string; showLabel?: boolean }) {
  const { copied, handleCopy } = useCopyText(text, 1500);
  const label = copied ? i18n.t("messageBubble.copied") : i18n.t("messageBubble.copy");
  const placementClassName = className
    ?? "absolute top-2 end-2 bg-muted/80 hover:bg-muted opacity-0 group-hover:opacity-100";

  return (
    <button
      onClick={handleCopy}
      className={`${placementClassName} p-1.5 rounded-md text-muted-foreground hover:text-foreground focus-visible:opacity-100 transition-opacity`}
      aria-label={label}
      title={label}
    >
      {copied ? <Check className="h-3.5 w-3.5 text-success" /> : <Copy className="h-3.5 w-3.5" />}
      {copied && (
        <span className="sr-only" role="status">
          {i18n.t("messageBubble.copied")}
        </span>
      )}
      {showLabel && label}
    </button>
  );
}

function getRetryHint(content: string): string {
  const lower = content.toLowerCase();
  if (lower.includes("timeout") || lower.includes("timed out")) {
    return i18n.t("messageBubble.timeoutHint");
  }
  if (lower.includes("api") || lower.includes("rate limit") || lower.includes("429") || lower.includes("500") || lower.includes("502") || lower.includes("503")) {
    return i18n.t("messageBubble.apiFailedHint");
  }
  return i18n.t("messageBubble.executionFailedHint");
}

interface Props {
  onFork?: () => void;
  msg: StoredAgentMessage;
  onRetry?: (msg: AgentMessage) => void;
}

function formatElapsed(elapsedMs: number): string {
  if (elapsedMs < 1000) return `${Math.max(1, Math.round(elapsedMs))} ms`;
  const seconds = elapsedMs < 10000 ? elapsedMs / 1000 : Math.round(elapsedMs / 1000);
  if (seconds < 60) return `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${Math.round(seconds % 60)}s`;
}

function AnswerActions({ text, elapsedMs, onFork }: { text: string; elapsedMs?: number; onFork?: () => void }) {
  const { t } = useTranslation();
  const phoneLayout = usePhoneLayout();
  const menu = useRef<HTMLDetailsElement>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!phoneLayout || !open) return;
    const dismiss = (event: PointerEvent) => {
      if (menu.current && !menu.current.contains(event.target as Node)) menu.current.open = false;
    };
    document.addEventListener("pointerdown", dismiss);
    return () => document.removeEventListener("pointerdown", dismiss);
  }, [open, phoneLayout]);

  if (!phoneLayout) {
    return <div className="flex items-center gap-2 text-[10px] text-muted-foreground/55">
      <CopyButton text={text} className="text-muted-foreground/60 hover:bg-muted" />
      {elapsedMs != null && <span className="inline-flex items-center gap-1 tabular-nums" title={t("messageBubble.elapsedTime")}>
        <Clock3 className="h-3 w-3" aria-hidden="true" />{formatElapsed(elapsedMs)}
      </span>}
    </div>;
  }

  return <div data-message-actions>
    <details ref={menu} data-message-menu onToggle={event => {
      const node = event.currentTarget;
      setOpen(node.open);
      const viewport = node.closest(".chat-scroll-container");
      const panel = node.querySelector<HTMLElement>("[data-message-menu-panel]");
      if (!node.open || !viewport || !panel) return;
      const bounds = viewport.getBoundingClientRect();
      const trigger = node.getBoundingClientRect();
      const above = trigger.top - bounds.top;
      const below = bounds.bottom - trigger.bottom;
      const down = above < panel.scrollHeight + 10 && below > above;
      node.toggleAttribute("data-below", down);
      panel.style.maxHeight = Math.max(44, (down ? below : above) - 8) + "px";
    }}
      onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false; }}
      onKeyDown={event => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        event.currentTarget.open = false;
        event.currentTarget.querySelector("summary")?.focus();
      }}>
      <summary aria-label={t("agent.moreOptions")} title={t("agent.moreOptions")}>
        <Ellipsis size={18} aria-hidden="true" />
      </summary>
      <div data-message-menu-panel role="group" aria-label={t("agent.moreOptions")}>
        <CopyButton text={text} className="" showLabel />
        {onFork && <button type="button" onClick={() => { if (menu.current) menu.current.open = false; onFork(); }}>
          <GitFork size={15} aria-hidden="true" /><span>{t("agent.forkFromHere")}</span>
        </button>}
        {elapsedMs != null && <p data-message-duration><span>{t("messageBubble.elapsedTime")}</span><bdi>{formatElapsed(elapsedMs)}</bdi></p>}
      </div>
    </details>
  </div>;
}

export const MessageBubble = memo(function MessageBubble({ msg, onRetry, onFork }: Props) {
  if (msg.type === "user") {
    const meta = msg.meta;
    const attachments = meta?.attachments
      ?? (meta?.attachment ? [meta.attachment] : []);
    return (
      <div data-message-kind="user" className="flex justify-end group">
        <div className="relative max-w-[72%]">
          <div dir="auto" className="max-h-[40vh] overflow-y-auto break-words rounded-[18px] bg-muted px-4 py-3 pe-10 text-[15px] text-foreground leading-relaxed whitespace-pre-wrap">
            {meta && (attachments.length > 0 || meta.deskMode || meta.goalMode) && (
              <div className="mb-1.5 flex flex-wrap justify-end gap-1.5 text-[10px] leading-none text-muted-foreground">
                {attachments.map((attachment, index) => (
                  <span
                    key={`${attachment.filename}-${index}`}
                    className="inline-flex max-w-full items-center gap-1 rounded-full bg-background/60 px-2 py-1 text-muted-foreground"
                    title={i18n.t("agent.attachmentChip" as never)}
                  >
                    <Paperclip className="h-3 w-3 shrink-0" />
                    <span className="sr-only">{i18n.t("agent.attachmentChip" as never)}: </span>
                    <span className="truncate">{attachment.filename}</span>
                  </span>
                ))}
                {meta.deskMode && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-background/60 px-2 py-1 text-muted-foreground">
                    <Users className="h-3 w-3" />
                    {i18n.t("agent.deskModeChip" as never)}
                  </span>
                )}
                {meta.goalMode && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-background/60 px-2 py-1 text-muted-foreground">
                    <Target className="h-3 w-3" />
                    {i18n.t("agent.goalModeChip" as never)}
                  </span>
                )}
              </div>
            )}
            {msg.content}
          </div>
          <CopyButton
            text={msg.content}
            className="absolute end-1.5 top-1.5 bg-background/70 opacity-100 sm:opacity-0 sm:group-hover:opacity-100"
          />
        </div>
      </div>
    );
  }

  if (msg.type === "answer") {
    return (
      <div data-message-kind="answer" className="flex gap-3 group relative">
        <AgentAvatar />
        <div className="flex-1 min-w-0 space-y-1.5">
          {msg.content && <>
            <AnswerReader><MarkdownContent content={msg.content} resolveNotes /></AnswerReader>
          </>}
          {msg.meta?.partial && !!msg.meta.outputs?.length && (
            <p className="text-sm text-muted-foreground">{i18n.t("deskStatus.partialResults")}</p>
          )}
          {msg.meta?.outputs?.map(file => (
            <button key={file.seq} type="button"
              className="flex max-w-full items-center gap-2 rounded-md border bg-background px-3 py-2 text-start text-sm hover:bg-muted"
              onClick={() => void downloadWrittenOutput(file).catch(() => toast.error(i18n.t("settings.unknownError")))}>
              <Paperclip aria-hidden className="h-4 w-4 shrink-0" />
              <span className="shrink-0">{i18n.t("history.download")}</span>
              <bdi className="min-w-0 [overflow-wrap:anywhere]">{file.filename}</bdi>
            </button>
          ))}
          {msg.content && <AnswerActions text={msg.content} elapsedMs={msg.elapsed_ms} onFork={onFork} />}
        </div>
      </div>
    );
  }

  if (msg.type === "commentary") {
    // What the agent said between steps: part of the turn, quieter than the answer.
    return (
      <div className="flex gap-3" data-commentary={msg.meta?.partial ? "partial" : "step"}>
        <div className="w-8 shrink-0" aria-hidden="true" />
        <div className="flex-1 min-w-0 border-s-2 border-border/40 ps-3 text-muted-foreground [&_.prose]:text-muted-foreground [&_.prose_p]:text-[14.5px]">
          <MarkdownContent content={msg.content} />
          {msg.meta?.partial && (
            <p className="mt-1 text-[11px] text-muted-foreground/70">
              {i18n.t("agent.activity.partial" as never)}
            </p>
          )}
        </div>
      </div>
    );
  }

  if (msg.type === "notice") {
    return (
      <div role="note" className="flex items-center gap-3 text-[11px] text-muted-foreground/80" title={msg.content || undefined}>
        <span className="h-px flex-1 bg-border/60" aria-hidden="true" />
        <span>{i18n.t("agent.notice.compaction" as never)}</span>
        <span className="h-px flex-1 bg-border/60" aria-hidden="true" />
      </div>
    );
  }

  if (msg.type === "run_complete" && msg.runId) {
    return <RunCompleteCard msg={msg} />;
  }

  if (msg.type === "error") {
    const hint = getRetryHint(msg.content);
    return (
      <div className="flex gap-3">
        <AgentAvatar />
        <div className="space-y-2">
          <div className="flex items-start gap-2 rounded-xl border border-danger/30 bg-danger/5 px-4 py-3">
            <XCircle className="h-4 w-4 text-danger shrink-0 mt-0.5" />
            <p dir="auto" className="text-sm text-danger leading-relaxed">{msg.content}</p>
          </div>
          {onRetry && (
            <div className="space-y-1.5">
              <p className="text-xs leading-relaxed text-muted-foreground">{hint}</p>
              <button
                onClick={() => onRetry(msg)}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-muted-foreground hover:text-foreground hover:bg-muted/80 border border-transparent hover:border-border transition-all"
                title={i18n.t("messageBubble.retry" as never)}
              >
                <RefreshCw className="h-3 w-3" />
                <span>{i18n.t("messageBubble.retry" as never)}</span>
              </button>
            </div>
          )}
        </div>
      </div>
    );
  }

  // Fallback: show content for any unhandled message type
  if (msg.content) {
    return (
      <div className="flex gap-3">
        <AgentAvatar />
        <p dir="auto" className="text-sm text-muted-foreground leading-relaxed">{msg.content}</p>
      </div>
    );
  }

  return null;
});
