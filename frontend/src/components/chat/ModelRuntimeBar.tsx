import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router";
import { Check, Loader2, RotateCcw, Search, Settings2, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useDialogFocus } from "@/components/command/useDialogFocus";
import { FoldMark } from "@/components/ui/FoldMark";
import type { LLMReadiness, LLMSettings, ModelChoice, SessionModelSelection } from "@/lib/api";
import { allowedEfforts, effortLabelKey } from "@/lib/reasoningEffort";
import { userError } from "@/lib/presentation/errors";

interface Props {
  compact?: boolean;
  sessionKey?: string;
  checking?: boolean;
  settings: LLMSettings | null;
  readiness?: LLMReadiness | null;
  runtimeProvider?: string;
  runtimeModel?: string;
  runtimeReasoningEffort?: string;
  sessionModel?: SessionModelSelection | null;
  draftModel?: ModelChoice;
  onSelectionChange?: (selection: ModelChoice) => void | Promise<void | LLMReadiness>;
  onClearSelection?: () => void | Promise<void>;
}

// Keep unknown names verbatim. The provider and exact identifier still drive selection.
function displayName(id: string) {
  const name = id.split("/").pop() || id;
  const family = /^(deepseek|gpt|claude|gemini|minimax|glm)-(.+)$/i.exec(name);
  if (!family) return name;
  const brands: Record<string, string> = {
    deepseek: "DeepSeek", gpt: "GPT", claude: "Claude", gemini: "Gemini", minimax: "MiniMax", glm: "GLM",
  };
  const brand = brands[family[1].toLowerCase()];
  const variant = family[2].replace(/-\d{6,8}$/, "").replace(/(\d)-(\d)(?=-|$)/, "$1.$2")
    .split(/[-:]/).map(word => word.charAt(0).toUpperCase() + word.slice(1)).join(" ");
  return brand + (brand === "GPT" || brand === "GLM" ? "-" : " ") + variant;
}

function choices(settings: LLMSettings, current: ModelChoice) {
  const rows = new Map<string, { provider: string; model: string }>();
  function add(provider: string, model: string) {
    if (provider && model) rows.set(JSON.stringify([provider, model]), { provider, model });
  }
  add(current.provider, current.model);
  add(settings.provider, settings.model_name);
  for (const provider of settings.providers) {
    for (const model of provider.model_options ?? []) add(provider.name, model);
    add(provider.name, provider.default_model);
  }
  return [...rows.values()];
}

export function ModelRuntimeBar(props: Props) {
  const { compact, checking, settings, readiness, sessionModel, draftModel } = props;
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [props.sessionKey]);
  const override = draftModel ?? (sessionModel?.source === "session" ? sessionModel : null);
  const ready = readiness?.ready ?? Boolean(settings?.model_name);
  // A previous reply may have used a different model from the next turn.
  const provider = override?.provider || readiness?.provider || settings?.provider || "";
  const model = override?.model || (readiness?.model ?? settings?.model_name ?? "");
  const current = { provider, model, reasoning_effort: override ? override.reasoning_effort ?? "" : settings?.reasoning_effort ?? "" };
  const status = t(checking ? "settings.loading" : ready ? "topbar.ready" : "topbar.notReady");
  const reason = !checking && !ready && readiness?.reason
    ? t(`shell.readiness.${readiness.reason}`, { provider }) : undefined;
  const hint = reason || (model ? `${t("agent.changeModel")} · ${model}` : status);
  const shortName = displayName(model);
  const triggerName = checking ? t("agent.model") : ready && model ? shortName : status;
  const narrowName = triggerName.replace(/^DeepSeek /, "");

  return <>
    <button type="button" aria-expanded={open} aria-haspopup="dialog" title={hint}
      aria-label={ready && !checking ? `${t("agent.changeModel")} · ${model}` : status}
      onClick={() => setOpen(true)}
      className={`model-trigger inline-flex min-h-9 min-w-0 items-center justify-center gap-1 rounded-full px-2 text-xs hover:bg-muted focus-visible:outline-primary [@media(pointer:coarse)]:min-h-11 ${compact ? "max-w-full text-muted-foreground" : "max-w-[min(12rem,19vw)] bg-muted/50 max-md:max-w-[28vw]"}`}>
      {checking && <Loader2 aria-hidden className="size-3 shrink-0 motion-safe:animate-spin" />}
      {!checking && !ready && <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-warning" />}
      <span dir="auto" className={`truncate ${compact ? "max-[369px]:hidden" : "max-md:hidden"}`}>{triggerName}</span>
      <span dir="auto" className={`truncate ${compact ? "min-[370px]:hidden" : "md:hidden"}`}>
        {narrowName.length > (compact ? 13 : 10) ? t("agent.model") : narrowName}
      </span>
      <FoldMark className="shrink-0" />
    </button>
    {open && createPortal(<ModelPicker {...props} current={current} custom={!!override}
      reason={reason} close={() => setOpen(false)} />, document.body)}
  </>;
}

function ModelPicker({ settings, current, custom, reason, checking, readiness, runtimeProvider, runtimeModel,
  runtimeReasoningEffort, onSelectionChange, onClearSelection, close }: Props & {
    current: ModelChoice; custom: boolean; reason?: string; close: () => void;
  }) {
  const { t } = useTranslation();
  const panel = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const group = useId();
  const [query, setQuery] = useState("");
  const [choice, setChoice] = useState<ModelChoice>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const selected = choice ?? current;
  const provider = settings?.providers.find(item => item.name === selected.provider);
  const label = (name: string) => name === "custom" ? t("settings.customProvider")
    : settings?.providers.find(item => item.name === name)?.label || name || t("agent.unknownProvider");
  const levels = allowedEfforts(settings, provider, selected.model);
  const canChoose = settings && onSelectionChange;
  const terms = query.trim().toLowerCase().split(/\s+/);
  const catalog = canChoose ? choices(settings, current) : [];
  const rows = catalog.filter(item => {
    const text = [item.model, displayName(item.model), item.provider, label(item.provider)].join(" ").toLowerCase();
    return terms.every(term => text.includes(term));
  });
  const changed = selected.provider !== current.provider || selected.model !== current.model ||
    selected.reasoning_effort !== current.reasoning_effort;
  const dismiss = () => { if (!busy) close(); };
  useDialogFocus(true, panel, dismiss, {
    initial: window.matchMedia("(pointer: fine)").matches ? search : undefined, restore: true,
  });

  async function apply(reset: boolean) {
    setBusy(true);
    setError("");
    try {
      if (reset) await onClearSelection?.();
      else {
        const result = await onSelectionChange?.(selected);
        if (result && !result.ready) {
          setError(t(`shell.readiness.${result.reason || "unavailable"}`, { provider: label(result.provider) }));
          setBusy(false);
          return;
        }
      }
      close();
    } catch (cause) {
      setError(userError(cause, t("agent.modelRejected")));
      setBusy(false);
    }
  }

  const effort = runtimeReasoningEffort ?? current.reasoning_effort;
  const effortKey = effortLabelKey(effort);
  return <div className="fixed inset-0 z-[100] flex items-end justify-center bg-black/20 sm:items-center sm:p-4"
    onClick={event => { if (event.target === event.currentTarget) dismiss(); }}>
    <div ref={panel} role="dialog" aria-modal="true" aria-labelledby={group}
      className="flex max-h-[90dvh] w-full max-w-[27rem] flex-col overflow-hidden rounded-t-2xl border bg-card text-sm text-foreground shadow-xl sm:rounded-2xl">
      <div className="flex items-start justify-between gap-3 px-5 pt-4 pb-3">
        <div>
          <h2 id={group} className="text-base font-semibold">{t("agent.changeModel")}</h2>
          <p className="mt-0.5 text-xs text-muted-foreground">{t("agent.modelScope")}</p>
        </div>
        <button type="button" aria-label={t("shell.close")} disabled={busy} onClick={dismiss}
          className="-me-2 -mt-1 grid size-10 shrink-0 place-items-center rounded-full hover:bg-muted"><X className="size-4" /></button>
      </div>
      {canChoose && <label className="mx-4 mb-2 flex items-center gap-2 rounded-lg border bg-background px-3 focus-within:border-foreground/50">
        <Search className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <input ref={search} type="search" value={query} aria-label={t("agent.modelSearch")}
          placeholder={t("agent.modelSearch")} onChange={e => { setQuery(e.target.value); setError(""); }}
          className="h-11 w-full min-w-0 bg-transparent text-base outline-none sm:text-sm" />
      </label>}
      <div className="min-h-0 overflow-y-auto overscroll-contain px-2 pb-2">
        {!canChoose ? <div className="space-y-1 px-3 py-2">
          <p>{label(readiness?.ready && runtimeProvider || current.provider)}</p>
          <p className="break-all"><bdi>{readiness?.ready && runtimeModel || current.model || t("agent.unknownModel")}</bdi></p>
          {readiness?.ready && <p>{t("agent.reasoningStrength")}: {effortKey ? t(effortKey) : t("settings.providerDefault")}</p>}
        </div> : <div key={query} role="radiogroup" aria-label={t("agent.model")} className="h-[min(38dvh,19rem)]">
          {!rows.length && <p className="px-3 py-5 text-center text-muted-foreground">{t("agent.modelNoMatch")}</p>}
          {rows.map(item => {
            const checked = item.provider === selected.provider && item.model === selected.model;
            const name = displayName(item.model);
            const ambiguous = catalog.some(other => other !== item && other.provider === item.provider && displayName(other.model) === name);
            return <label title={item.model} key={JSON.stringify([item.provider, item.model])}
              className={`flex min-h-12 cursor-pointer items-center gap-2 rounded-xl px-3 py-2 hover:bg-muted/60 has-[:focus-visible]:ring-1 has-[:focus-visible]:ring-inset ${checked ? "bg-muted" : ""}`}>
              <input type="radio" name={group} checked={checked} disabled={busy} className="sr-only" onChange={() => {
                const next = settings.providers.find(p => p.name === item.provider);
                const keep = item.provider === current.provider && allowedEfforts(settings, next, item.model).includes(current.reasoning_effort);
                setChoice({ ...item, reasoning_effort: keep ? current.reasoning_effort : "" });
                setError("");
              }} />
              <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                <bdi dir="ltr" className="font-medium">{ambiguous ? item.model : name}</bdi>
                {!ambiguous && name !== item.model && <span className="sr-only">{item.model}</span>}
                <span className="block text-xs text-muted-foreground">
                  {label(item.provider)}
                  {!custom && item.model === current.model && item.provider === current.provider && <> · {t("agent.inheritedModel")}</>}
                </span>
              </span>
              {checked && <Check className="size-4 shrink-0" aria-hidden />}
            </label>;
          })}
        </div>}
      </div>
      <div className="border-t px-4 pt-2 pb-[max(.75rem,env(safe-area-inset-bottom))]">
        {canChoose && runtimeModel && runtimeModel !== current.model && <p className="mb-1 text-xs text-muted-foreground [overflow-wrap:anywhere]">
          {t("runDashboard.earlierReply")} · <bdi>{runtimeModel}</bdi>
        </p>}
        {canChoose && levels.length > 0 && <label className="flex min-h-11 items-center justify-between gap-2 text-sm">
          {t("agent.reasoningStrength")}
          <select className="min-h-10 max-w-[58%] rounded-lg bg-muted px-2 text-base sm:text-sm" disabled={busy}
            value={levels.includes(selected.reasoning_effort) ? selected.reasoning_effort : ""}
            onChange={e => { setChoice({ ...selected, reasoning_effort: e.target.value }); setError(""); }}>
            <option value="">{t("settings.providerDefault")}</option>
            {levels.map(level => <option key={level} value={level}>{effortLabelKey(level) ? t(effortLabelKey(level)) : level}</option>)}
          </select>
        </label>}
        {(error || (!checking && readiness?.ready === false && !changed)) && <p role="alert" className="py-2 text-xs text-destructive">
          {error || reason || t("shell.readiness.unavailable")}
        </p>}
        {custom && onClearSelection && <button type="button" onClick={() => apply(true)} disabled={busy}
          className="flex min-h-10 items-center gap-2 text-xs hover:underline"><RotateCcw className="size-3.5" />{t("agent.useInheritedModel")}</button>}
        <div className="flex items-center justify-between gap-3">
          <Link to="/settings#llm" onClick={close} className="flex min-h-11 items-center gap-2 text-xs text-muted-foreground hover:text-foreground">
            <Settings2 aria-hidden className="size-4 shrink-0" />{t("settings.llmSettings")}
          </Link>
          {canChoose && <button type="button" disabled={!changed || busy || checking || !rows.some(item => item.provider === selected.provider && item.model === selected.model)} onClick={() => apply(false)}
            className="flex min-h-11 items-center justify-center gap-2 rounded-full bg-foreground px-5 text-sm font-medium text-background disabled:opacity-40">
            {busy && <Loader2 aria-hidden className="size-4 animate-spin" />}{t("layout.confirm")}
          </button>}
        </div>
      </div>
    </div>
  </div>;
}
