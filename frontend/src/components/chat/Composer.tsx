import { usePhoneLayout } from "@/hooks/usePhoneLayout";
import { useVoiceInput } from "./useVoiceInput";
import { paperContext } from "@/lib/presentation/paperDraft";
import { DeskIcon } from "@/components/layout/ResearchIcons";
import { useComposerDrafts } from "./ComposerDrafts";
import { AttachmentTray, type DraftFile } from "./AttachmentTray";
import { useOverlayPresence } from "@/hooks/useOverlayPresence";
import {
  forwardRef,
  memo,
  useCallback,
  useEffect,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
  type ChangeEvent,
  type ClipboardEvent,
  type DragEvent,
  type FormEvent,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import {
  ArrowUp,
  Download,
  Landmark,
  ChartPie,
  Loader2,
  Mic,
  Paperclip,
  Plus,
  Send,
  Square,
  Target,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import type { UploadedAttachment } from "@/lib/attachments";
import { buildChatPrompt, MAX_GOAL_CHARS, MAX_MESSAGE_CHARS, promptExceedsLimit } from "@/lib/chatPrompt";
import {
  LiveRuntimeControl,
  LiveRuntimeStatus,
} from "@/components/chat/LiveRuntimePanel";

const ACCEPTED_FILE_TYPES =
  ".pdf,.docx,.xlsx,.xls,.pptx,.csv,.tsv,.txt,.md,.log,.json,.toml,.html,.xml,.rst,.png,.jpg,.jpeg,.gif,.bmp,.webp,.tiff";
const MAX_ATTACHMENT_COUNT = 5;
const MAX_FILE_SIZE = 50 * 1024 * 1024;
const BLOCKED_EXTENSIONS = [
  ".exe", ".msi", ".bat", ".cmd", ".com", ".scr", ".app", ".dmg",
  ".so", ".dll", ".dylib", ".py", ".pyw", ".sh", ".bash", ".zsh",
  ".fish", ".ps1", ".yaml", ".yml", ".j2", ".jinja", ".jinja2",
  ".template", ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2",
  ".xz",
];
const BLOCKED_FILENAMES = new Set(["dockerfile", "containerfile"]);

export type ComposerAttachment = UploadedAttachment;

export interface ComposerHandle {
  fill(prompt: string, append?: boolean | "example"): void;
  prepareGoal?(): boolean;
  focus(): void;
  submit(prompt: string): void;
  retry(): void;
}

interface Props {
  sessionKey?: string;
  initialDraft?: string;
  paperLabel?: string;
  modelControl?: React.ReactNode;
  streaming: boolean;
  /** While streaming, a sent message queues behind the running turn instead of being refused. */
  canQueue?: boolean;
  activityLabel?: string;
  hasCompletedTurn: boolean;
  hasBacktestResult?: boolean;
  showExport: boolean;
  canExport: boolean;
  goalComposerActive: boolean;
  deskMode: boolean;
  panels?: ReactNode;
  onSubmit: (prompt: string, attachments: ComposerAttachment[]) => void | Promise<void | false>;
  onCancel: () => void;
  onExport: () => void;
  onStartGoal: () => void;
  onCancelGoal: () => void;
  onStartDesk: () => void;
  onCancelDesk: () => void;
}

export const Composer = memo(forwardRef<ComposerHandle, Props>(function Composer({
  streaming,
  sessionKey = "",
  initialDraft,
  paperLabel,
  modelControl,
  canQueue = false,
  activityLabel,
  hasCompletedTurn,
  hasBacktestResult = false,
  showExport,
  canExport,
  goalComposerActive,
  deskMode,
  panels,
  onSubmit,
  onCancel,
  onExport,
  onStartGoal,
  onCancelGoal,
  onStartDesk,
  onCancelDesk,
}, ref) {
  const { t } = useTranslation();
  const drafts = useComposerDrafts();
  // Seed both fields before the first layout pass. A Strict Mode effect replay
  // must never replace a restored draft with an empty initial snapshot.
  const [input, setInput] = useState(() => drafts.get(sessionKey)?.input ?? initialDraft ?? "");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const lastExample = useRef<string | undefined>(undefined);
  const isComposingRef = useRef(false);
  /* Typing stays open during a turn when the message can queue behind it. */
  const [sending, setSending] = useState(false);
  // Keep the draft for failed sends, but don't echo an optimistic bubble in the locked input.
  const [sendingDraft, setSendingDraft] = useState(false);
  const reference = paperLabel && initialDraft ? paperContext(initialDraft) : "";
  const attached = !!reference && input.endsWith(reference);
  const body = attached ? input.slice(0, -reference.length) : input;
  const visibleInput = sending && sendingDraft && streaming ? "" : body;
  const submitting = useRef(false);
  const queueHelpId = useId();
  const phone = usePhoneLayout();
  const [serviceReady, setServiceReady] = useState(!window.vibeDesktop?.whenReady);
  useEffect(() => window.vibeDesktop?.onAvailability?.(setServiceReady), []);
  const inputLocked = sending || (streaming && !canQueue);
  const edit = useCallback((next: string) => setInput(next.trim() && attached ? next + reference : next), [attached, reference]);
  const lastCompositionEndRef = useRef(0);
  const [files, setFiles] = useState<DraftFile[]>(() => drafts.get(sessionKey)?.files ?? []);
  const incomplete = files.some(item => !item.uploaded);
  const uploading = files.some(item => !item.uploaded && !item.failure);
  const sequence = useRef(0);
  const transfers = useRef(new Map<number, AbortController>());
  const epoch = useRef(Symbol());
  const [draggingFiles, setDraggingFiles] = useState(false);
  const dragDepthRef = useRef(0);
  const [showUploadMenu, setShowUploadMenu] = useState(false);
  const menuLayer = useRef<HTMLDivElement>(null);
  const menuPresent = useOverlayPresence(showUploadMenu, menuLayer);
  const uploadMenuRef = useRef<HTMLDivElement>(null);
  const uploadMenuTriggerRef = useRef<HTMLButtonElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const current = useRef({ input, files });
  const actionRetry = useRef<string | null>(null);
  useLayoutEffect(() => {
    const saved = drafts.get(sessionKey);
    drafts.delete(sessionKey);
    lastExample.current = undefined;
    setInput(saved?.input ?? initialDraft ?? "");
    if (initialDraft && !saved) inputRef.current?.focus({ preventScroll: true });
    for (const file of saved?.files ?? []) sequence.current = Math.max(sequence.current, file.id);
    setFiles(saved?.files ?? []);
    setSending(false);
    actionRetry.current = null;
    setShowUploadMenu(false);
    setDraggingFiles(false);
    isComposingRef.current = false;
    dragDepthRef.current = 0;
    const pending = transfers.current;
    return () => {
      const scope = epoch.current;
      epoch.current = Symbol();
      for (const controller of pending.values()) controller.abort();
      pending.clear();
      const draft = current.current;
      // Keep only completed attachment references, never raw File objects, across threads.
      const ready = draft.files.filter(item => item.uploaded);
      if (draft.input || ready.length) {
        drafts.set(sessionKey, {input: draft.input, files: ready, scope});
      } else drafts.delete(sessionKey);
      submitting.current = false;
    };
  }, [sessionKey, initialDraft, drafts]);
  useLayoutEffect(() => { current.current = { input, files }; }, [input, files]);
  useLayoutEffect(() => {
    const el = inputRef.current;
    // Native field sizing avoids a synchronous layout read on every keystroke.
    if (!el || globalThis.CSS?.supports?.("field-sizing", "content")) return;
    el.style.height = "auto";
    if (visibleInput) el.style.height = el.scrollHeight + "px";
  }, [visibleInput]);
  const focus = useCallback(() => {
    inputRef.current?.focus({ preventScroll: true });
  }, []);

  const voice = useVoiceInput(text => {
    lastExample.current = undefined;
    edit(body + (body && !/\s$/.test(body) ? "\n" : "") + text);
    requestAnimationFrame(focus);
  }, sessionKey, initialDraft, inputLocked);

  const submitPrompt = useCallback(async (prompt: string, fromDraft = false) => {
    const attachments = fromDraft ? files.flatMap(item => item.uploaded ? [item.uploaded] : []) : [];
    if ((!prompt.trim() && !attachments.length) || inputLocked || !serviceReady || voice.busy || submitting.current || (fromDraft && incomplete)) return;
    if (goalComposerActive && (!prompt.trim() || attachments.length)) return;
    const submitted = prompt.trim();
    const limit = goalComposerActive ? MAX_GOAL_CHARS : MAX_MESSAGE_CHARS;
    const requestText = goalComposerActive ? submitted : buildChatPrompt(submitted, attachments, deskMode);
    if (promptExceedsLimit(requestText, limit)) {
      toast.error(t('agent.messageTooLong', { limit: limit.toLocaleString() }));
      return;
    }
    const scope = epoch.current;
    actionRetry.current = fromDraft ? null : submitted;
    submitting.current = true;
    setSendingDraft(fromDraft && !streaming);
    setSending(true);
    try {
      const accepted = await onSubmit(submitted, attachments);
      if (scope !== epoch.current) {
        // Only retire the snapshot that was actually sent, never a newer draft.
        if (accepted !== false && fromDraft && drafts.get(sessionKey)?.scope === scope) {
          drafts.delete(sessionKey);
        }
        return;
      }
      if (accepted !== false && fromDraft) {
        setInput("");
        setFiles([]);
        if (inputRef.current) inputRef.current.style.height = "auto";
      }
    } catch {
      if (scope === epoch.current) toast.error(t("agent.failedToSend"));
    } finally {
      if (scope === epoch.current) {
        submitting.current = false;
        setSending(false);
        if (!document.activeElement || document.activeElement === document.body) focus();
      }
    }
  }, [drafts, files, goalComposerActive, incomplete, inputLocked, serviceReady, voice.busy, streaming, onSubmit, sessionKey, deskMode, t, focus]);

  const fill = useCallback((prompt: string, append: boolean | "example" = false) => {
    const previousExample = append === "example" ? lastExample.current : undefined;
    lastExample.current = append === "example" ? prompt : undefined;
    setInput(previous => {
      if (!append || !previous.trim() || previous === previousExample) return prompt;
      // Swap only the untouched example. Keep the user's own draft and edits.
      if (previousExample && previous.endsWith("\n\n" + previousExample)) {
        return previous.slice(0, -previousExample.length) + prompt;
      }
      return previous + "\n\n" + prompt;
    });
    requestAnimationFrame(() => {
      focus();
      if (append === "example") {
        inputRef.current?.closest(".composer-surface")?.scrollIntoView?.({ block: "center" });
      }
    });
  }, [focus]);

  useImperativeHandle(ref, () => ({
    prepareGoal() {
      if (files.length || streaming || sending) return false;
      onStartGoal();
      return true;
    },
    fill,
    focus,
    submit: submitPrompt,
    retry: () => void (actionRetry.current ? submitPrompt(actionRetry.current) : submitPrompt(input, true)),
  }), [focus, fill, input, submitPrompt, files.length, streaming, sending, onStartGoal]);

  const handleSubmit = useCallback((event: FormEvent) => {
    event.preventDefault();
    void submitPrompt(input, true);
  }, [input, submitPrompt]);

  const transfer = useCallback(async (id: number, file: File) => {
    const controller = new AbortController();
    transfers.current.set(id, controller);
    setFiles(items => items.map(item => item.id === id ? { ...item, failure: undefined } : item));
    try {
      const result = await api.uploadFile(file, controller.signal);
      if (controller.signal.aborted) return;
      const uploaded = { filename: result.filename, filePath: result.file_path };
      setFiles(items => items.map(item => item.id === id ? { ...item, filename: result.filename, uploaded } : item));
    } catch (error) {
      if (controller.signal.aborted) return;
      const message = error instanceof Error ? error.message : t("connection.requestFailed");
      setFiles(items => items.map(item => item.id === id ? { ...item, failure: { file, message } } : item));
    } finally {
      if (transfers.current.get(id) === controller) transfers.current.delete(id);
    }
  }, [t]);

  const remove = (id: number) => {
    transfers.current.get(id)?.abort();
    setFiles(items => items.filter(item => item.id !== id));
    focus();
  };

  const uploadFiles = useCallback((incoming: File[]) => {
    if (!incoming.length || streaming || sending || goalComposerActive || uploading) return;
    const remainingSlots = MAX_ATTACHMENT_COUNT - files.length;
    if (remainingSlots <= 0) {
      toast.error(t("agent.attachmentLimit", { count: MAX_ATTACHMENT_COUNT }));
      return;
    }
    const validFiles = incoming.filter((file) => {
      const lowered = file.name.toLowerCase();
      if (
        BLOCKED_FILENAMES.has(lowered)
        || BLOCKED_EXTENSIONS.some((extension) => lowered.endsWith(extension))
      ) {
        toast.error(t("agent.executablesNotAllowed"));
        return false;
      }
      if (file.size > MAX_FILE_SIZE) {
        toast.error(t("agent.fileSizeExceeds"));
        return false;
      }
      return true;
    });
    if (validFiles.length > remainingSlots) {
      toast.error(t("agent.attachmentLimit", { count: MAX_ATTACHMENT_COUNT }));
    }
    const accepted = validFiles.slice(0, remainingSlots);
    if (accepted.length === 0) return;

    setShowUploadMenu(false);
    const batch = accepted.map(file => ({ id: ++sequence.current, filename: file.name, size: file.size }));
    setFiles(items => [...items, ...batch]);
    batch.forEach((item, index) => void transfer(item.id, accepted[index]));
  }, [files.length, streaming, sending, goalComposerActive, t, transfer, uploading]);

  const handleFileSelect = useCallback((event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    void uploadFiles(files);
  }, [uploadFiles]);

  const handlePaste = useCallback((event: ClipboardEvent<HTMLFormElement>) => {
    const files = Array.from(event.clipboardData.files ?? []);
    if (files.length === 0) return;
    event.preventDefault();
    void uploadFiles(files);
  }, [uploadFiles]);

  const handleDragEnter = useCallback((event: DragEvent<HTMLFormElement>) => {
    if (streaming || uploading || sending || goalComposerActive) return;
    if (!Array.from(event.dataTransfer.types ?? []).includes("Files")) return;
    event.preventDefault();
    dragDepthRef.current += 1;
    setDraggingFiles(true);
  }, [streaming, uploading, sending, goalComposerActive]);

  const handleDragLeave = useCallback((event: DragEvent<HTMLFormElement>) => {
    event.preventDefault();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) setDraggingFiles(false);
  }, []);

  const handleDrop = useCallback((event: DragEvent<HTMLFormElement>) => {
    event.preventDefault();
    dragDepthRef.current = 0;
    setDraggingFiles(false);
    void uploadFiles(Array.from(event.dataTransfer.files ?? []));
  }, [uploadFiles]);

  useLayoutEffect(() => {
    const menu = menuLayer.current;
    const trigger = uploadMenuTriggerRef.current;
    if (!showUploadMenu || !menu || !trigger) return;
    const place = () => {
      const rect = trigger.getBoundingClientRect();
      const header = trigger.closest(".chat-scroll-container")?.querySelector("header");
      const above = rect.top - (header?.getBoundingClientRect().bottom ?? 0) - 16;
      const below = window.innerHeight - rect.bottom - 16;
      const down = above < menu.scrollHeight && below > above;
      menu.dataset.side = down ? "below" : "above";
      menu.style.maxHeight = Math.max(0, down ? below : above) + "px";
    };
    place();
    menu.querySelector<HTMLButtonElement>("button:enabled")?.focus({preventScroll: true});
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [showUploadMenu]);

  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (uploadMenuRef.current && !uploadMenuRef.current.contains(event.target as Node)) {
        setShowUploadMenu(false);
      }
    };
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setShowUploadMenu(false);
      uploadMenuTriggerRef.current?.focus();
    };
    if (showUploadMenu) {
      document.addEventListener("mousedown", handleClickOutside);
      document.addEventListener("keydown", handleEscape);
      return () => {
        document.removeEventListener("mousedown", handleClickOutside);
        document.removeEventListener("keydown", handleEscape);
      };
    }
  }, [showUploadMenu]);

  return (
    <form
      onSubmit={handleSubmit}
      onPaste={handlePaste}
      onDragEnter={handleDragEnter}
      onDragOver={(event) => event.preventDefault()}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
      className="liquid-glass-surface composer-surface relative space-y-2 rounded-[20px] p-2" data-writing={!!input || files.length > 0}
    >
      {attached && visibleInput && <div className="flex items-start gap-2 px-2 text-xs text-muted-foreground">
        <bdi className="min-w-0 flex-1 self-center font-medium text-foreground [overflow-wrap:anywhere]">{paperLabel}</bdi>
        <button type="button" className="min-h-11 shrink-0 rounded-md px-2 py-2 hover:underline focus-visible:outline-primary" disabled={inputLocked} onClick={() => setInput(body)}>{t("paper.remove")}</button>
      </div>}
      {draggingFiles && (
        <div role="status" className="pointer-events-none absolute inset-0 z-50 flex items-center justify-center rounded-2xl border-2 border-dashed border-primary bg-background/90 text-sm font-medium text-primary">
          {t("agent.dropFiles")}
        </div>
      )}
      {deskMode && (
        <div>
          <button type="button" className="composer-mode" onClick={() => { onCancelDesk(); focus(); }}
            aria-label={t("desk.closeMode")} title={t("desk.closeMode")}>
            <DeskIcon className="size-4" />
            {t("agent.agentDesk")}
            <X className="size-3.5" aria-hidden />
          </button>
        </div>
      )}
      {goalComposerActive && (
        <div>
          <button type="button" className="composer-mode" onClick={() => { onCancelGoal(); focus(); }}
            aria-label={t("agent.cancelGoal")} title={t("agent.cancelGoal")}>
            <Target className="size-4" aria-hidden />
            {t("agent.newResearchGoal")}
            <X className="size-3.5" aria-hidden />
          </button>
        </div>
      )}
      {panels}
      <LiveRuntimeStatus />
      <AttachmentTray files={files} locked={sending} remove={remove} retry={transfer} />
      <LiveRuntimeControl />
      {voice.busy && <div className="flex items-center justify-between gap-2 px-3 text-xs" role="status">
        <span>{voice.recording ? t("home.listening") : t("desk.loading")}</span>
        <button type="button" className="rounded px-2 py-1 hover:bg-muted" onClick={voice.cancel}>{t("layout.cancel")}</button>
      </div>}
      {voice.failed && <p role="alert" className="px-3 text-xs text-danger">{t("home.dictationFailed")}</p>}
      <div data-compose-box={phone || undefined} className="composer-row flex items-end gap-2">
        <div className="relative" ref={uploadMenuRef}>
          <button
            ref={uploadMenuTriggerRef}
            type="button"
            onClick={() => setShowUploadMenu((previous) => !previous)}
            disabled={streaming || uploading || sending}
            aria-haspopup="menu"
            aria-expanded={showUploadMenu}
            aria-controls="agent-more-options-menu"
            className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-muted-foreground ring-1 ring-inset ring-border transition-colors hover:bg-accent hover:text-foreground disabled:opacity-40"
            aria-label={t("agent.moreOptions")}
            title={t("agent.moreOptions")}
          >
            <Plus className={`h-4 w-4 motion-safe:transition-transform ${showUploadMenu ? "rotate-45" : ""}`} />
          </button>
          {menuPresent && (
            <div
              ref={menuLayer} inert={!showUploadMenu} aria-hidden={!showUploadMenu}
              id="agent-more-options-menu"
              role="menu"
              onKeyDown={event => {
                const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("button:enabled"));
                const index = items.indexOf(document.activeElement as HTMLButtonElement);
                if (event.key === "Tab") {
                  setShowUploadMenu(false);
                  uploadMenuTriggerRef.current?.focus();
                  return;
                }
                if (!items.length || !["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
                event.preventDefault();
                const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
                  : (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
                items[next].focus();
              }}
              className="overlay-menu liquid-glass-panel absolute start-0 my-2 w-56 rounded-xl p-1.5 z-50 overflow-y-auto data-[side=above]:bottom-full data-[side=below]:top-full"
            >
              <button
                type="button"
                disabled={goalComposerActive}
                role="menuitem"
                onClick={() => {
                  fileInputRef.current?.click();
                  setShowUploadMenu(false);
                }}
                className="w-full rounded-lg px-3 py-2 text-start text-sm hover:bg-muted transition-colors flex items-center gap-2.5"
              >
                <Paperclip className="h-4 w-4" />
                {t("agent.uploadFile")}
              </button>
              {showExport && <>
                <button type="button" role="menuitem" disabled={!canExport}
                  onClick={() => { setShowUploadMenu(false); onExport(); }}
                  className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-start text-sm hover:bg-muted disabled:opacity-40">
                  <Download aria-hidden size={16} />{t("agent.exportChat")}
                </button>
              </>}
              <div className="border-t my-1" />
              <button
                type="button"
                disabled={!!files.length}
                role="menuitem"
                onClick={() => {
                  setShowUploadMenu(false);
                  onStartGoal();
                  inputRef.current?.focus();
                }}
                className="w-full rounded-lg px-3 py-2 text-start text-sm hover:bg-muted transition-colors flex items-center gap-2.5"
              >
                <Target className="h-4 w-4" />
                {t("agent.researchGoal")}
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setShowUploadMenu(false);
                  onStartDesk();
                  inputRef.current?.focus();
                }}
                className="w-full rounded-lg px-3 py-2 text-start text-sm hover:bg-muted transition-colors flex items-center gap-2.5"
              >
                <DeskIcon className="h-4 w-4" />
                {t("agent.agentDesk")}
              </button>
              <div className="border-t my-1" />
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setShowUploadMenu(false);
                  fill(t("welcome.examples.checkConnectorPrompt"), true);
                }}
                className="w-full rounded-lg px-3 py-2 text-start text-sm hover:bg-muted transition-colors flex items-center gap-2.5"
              >
                <Landmark className="h-4 w-4" />
                {t("agent.checkConnector")}
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setShowUploadMenu(false);
                  fill(t("welcome.examples.analyzePortfolioPrompt"), true);
                }}
                className="w-full rounded-lg px-3 py-2 text-start text-sm hover:bg-muted transition-colors flex items-center gap-2.5"
              >
                <ChartPie className="h-4 w-4" />
                {t("agent.analyzePortfolio")}
              </button>
            </div>
          )}
        </div>
        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept={ACCEPTED_FILE_TYPES}
          onChange={handleFileSelect}
          className="hidden"
        />
        <textarea
          ref={inputRef}
          dir={visibleInput ? "auto" : undefined}
          value={visibleInput}
          rows={1}
          onChange={(e) => {
            edit(e.currentTarget.value);
          }}
          onCompositionStart={() => {
            isComposingRef.current = true;
          }}
          onCompositionEnd={() => {
            isComposingRef.current = false;
            lastCompositionEndRef.current = Date.now();
          }}
          onKeyDown={(e) => {
            if (phone && !e.ctrlKey && !e.metaKey) return;
            const native = e.nativeEvent;
            if (isComposingRef.current || native.isComposing || native.keyCode === 229) return;
            if (Date.now() - lastCompositionEndRef.current < 80) {
              if (e.key === "Enter" && !e.shiftKey) e.preventDefault();
              return;
            }
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void submitPrompt(input, true);
            }
          }}
          placeholder={
            streaming
              ? canQueue ? t("turn.followUp") : activityLabel ?? t("agent.activity.verbs.working")
              : goalComposerActive
              ? t("agent.describeGoal")
              : hasCompletedTurn
              ? t(hasBacktestResult ? "turn.backtestFollowUp" : "turn.followUp")
              : t("agent.placeholder")
          }
          aria-label={t("agent.messageInputLabel")}
          aria-describedby={streaming && canQueue ? queueHelpId : undefined}
          aria-readonly={inputLocked}
          className={[
            "min-h-[52px] min-w-0 flex-1 [field-sizing:content] resize-none overflow-y-auto bg-transparent px-3 py-3 text-sm outline-none max-h-[min(35dvh,20rem)] placeholder-shown:overflow-hidden placeholder-shown:whitespace-nowrap placeholder:text-ellipsis",
            inputLocked ? "cursor-not-allowed text-muted-foreground/70" : "",
          ].join(" ")}
          readOnly={inputLocked}
        />
        {modelControl && <div className="welcome-model">{modelControl}</div>}
        {!inputLocked && <button type="button" aria-pressed={voice.recording}
          aria-label={voice.recording ? t("home.stopVoice") : t("home.dictate")}
          title={voice.recording ? t("home.stopVoice") : t("home.dictate")}
          disabled={voice.busy && !voice.recording} onClick={() => void voice.toggle()}
          className="flex size-9 shrink-0 items-center justify-center rounded-full hover:bg-muted aria-pressed:bg-danger/10 aria-pressed:text-danger">
          {voice.recording ? <Square className="size-4 fill-current" /> : voice.busy
            ? <Loader2 className="size-4 motion-safe:animate-spin" /> : <Mic className="size-[18px]" />}
        </button>}
        {streaming && canQueue && input.trim() && (
          <button
            type="submit"
            disabled={incomplete || sending || voice.busy}
            className="flex h-9 w-9 items-center justify-center rounded-full text-primary ring-1 ring-inset ring-primary/40 transition-colors hover:bg-primary/10 disabled:opacity-40"
            title={t("agent.queue.send" as never)}
            aria-label={t("agent.queue.send" as never)}
          >
            <Send className="h-4 w-4" />
          </button>
        )}
        {streaming ? (
          <button
            type="button"
            onClick={onCancel}
            className="relative flex h-9 items-center justify-center gap-2 rounded-full bg-primary px-3.5 text-[13px] font-medium text-primary-foreground transition-opacity hover:opacity-90"
            aria-label={t("agent.stopGeneration")}
            title={t("agent.stopGeneration")}
          >
            <span aria-hidden="true" className="pointer-events-none absolute -inset-[3px] rounded-full border-2 border-primary/20 motion-safe:animate-pulse" />
            <Square className="h-3 w-3 fill-current" aria-hidden="true" />
            <span>{t("live.stop")}</span>
          </button>
        ) : (
          <button
            type="submit"
            disabled={!serviceReady || sending || voice.busy || incomplete || (!input.trim() && !files.length)}
            aria-busy={sending || uploading}
            className="composer-send flex h-9 w-9 items-center justify-center rounded-full bg-primary text-primary-foreground motion-safe:transition-colors duration-150 disabled:bg-transparent disabled:text-muted-foreground disabled:ring-1 disabled:ring-inset disabled:ring-border"
            title={t("agent.send")}
            aria-label={t("agent.send")}
          >
            {sending || uploading ? <Loader2 className="size-4 motion-safe:animate-spin" /> : <ArrowUp className="size-[18px]" strokeWidth={2} aria-hidden />}
          </button>
        )}
      </div>
      {streaming && canQueue ? (
        <p id={queueHelpId} className="px-3 pb-1 text-end text-xs text-muted-foreground">{t("agent.queue.placeholder")}</p>
      ) : (
        <span className="composer-hint hidden px-3 pb-1 text-end text-[11px] text-muted-foreground [@media(pointer:coarse)]:hidden">
          {t("agent.inputHint")}
        </span>
      )}
    </form>
  );
}));
