import { ResearchObject } from "@/components/ui/ResearchObject";
import type { Target } from "@/components/settings/NotificationPanel";
import { TaskInbox } from "./TaskInbox";
import { AutomationPanel, ResearchControls } from "./AutomationPanel";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { useTranslation } from "react-i18next";
import { ChartNoAxesCombined, ListChecks, CalendarClock, FolderKanban, Loader2, Pencil, Plus, Save, Trash2, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { StatusPill } from "@/components/StatusPill";
import { api, request, ApiError, type ChannelAdapterStatus, type ProjectSummary, type ScheduledRun } from "@/lib/api";
import {
  describeCadence,
  formatInZone,
  formatIntervalMs,
  formatWallTime,
  formatWeekdays,
} from "@/lib/cadence";

const fieldClass =
  "w-full rounded-md border bg-background px-3 py-2 text-sm outline-none transition focus:border-primary focus:ring-2 focus:ring-primary/20 disabled:cursor-not-allowed disabled:opacity-60";
const labelClass = "text-sm font-medium";
const hintClass = "text-xs text-muted-foreground";

const POLL_MS = 15_000;

type DaysChoice = "every" | "weekdays";
type ComposerMode = "time" | "advanced";
type EmailDeliveryFormat = "" | "html" | "pdf";

function isWeekdayCadence(weekdays: number[]): boolean {
  return (
    weekdays.length === 5 &&
    weekdays.every((day, index) => day === index + 1)
  );
}

function browserTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

function maskDeliveryTarget(target: string): string {
  if (target.length <= 2) return "•".repeat(target.length);
  if (target.length <= 6) {
    return `${target.slice(0, 1)}${"•".repeat(target.length - 2)}${target.slice(-1)}`;
  }
  const prefixLength = target.startsWith("-100") ? 4 : 3;
  return `${target.slice(0, prefixLength)}••••${target.slice(-2)}`;
}

function timezoneOptions(): string[] {
  // Not yet in the project's TS lib target, hence the local type.
  const supported = (Intl as { supportedValuesOf?: (key: "timeZone") => string[] })
    .supportedValuesOf;
  const zones = typeof supported === "function" ? supported("timeZone") : [browserTimezone()];
  return zones.includes("UTC") ? zones : ["UTC", ...zones];
}

// Jobs created before timezone support have timezone=null and keep their
// original UTC semantics; render them as UTC without converting anything.
function displayZone(run: ScheduledRun): string {
  return run.timezone ?? "UTC";
}

const reviewInstruction = "When citing a saved financial revision, use facts:note_ID_rN.";

function readBrief(prompt: string) {
  const text = prompt.trim();
  if (/^watch:note_[a-f0-9]{12}_r[1-9]\d*$/.test(text)) return { binding: text, question: "" };
  const binding = text.match(/^review:note_[a-f0-9]{12}_r[1-9]\d*(?=\s|$)/)?.[0];
  if (!binding) return { binding: "", question: prompt };
  const body = text.slice(binding.length);
  const suffix = "\n" + reviewInstruction;
  return { binding, question: (body.endsWith(suffix) ? body.slice(0, -suffix.length) : body).trim() };
}

export function Scheduled() {
  const { t, i18n } = useTranslation();
  const locale = i18n.language;

  const [runs, setRuns] = useState<ScheduledRun[]>([]);
  const [params, setParams] = useSearchParams();
  const view = params.has("task") ? "tasks" : params.has("job") ? "schedule" : params.get("view");
  const panel = view === "tracking" || view === "tasks" ? view : "schedule";
  function panelLink(id: string) {
    const next = new URLSearchParams(params);
    for (const key of ["task", "job", "created"]) next.delete(key);
    next.set("view", id);
    return "?" + next.toString();
  }
  const job = params.has("task") ? null : params.get("job");
  const created = params.get("created");
  const target = job && runs.find((run) => run.id === job && String(run.created_at) === created);
  const linkedJob = useRef<HTMLLIElement>(null);
  const found = !!target;
  useLayoutEffect(() => {
    if (found) {
      linkedJob.current?.focus({ preventScroll: true });
      linkedJob.current?.scrollIntoView?.({ block: "center" });
    }
  }, [job, created, found]);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<ScheduledRun | null>(null);
  const [editing, setEditing] = useState<ScheduledRun | null>(null);
  const editingId = editing?.id;
  const [channelStatus, setChannelStatus] = useState<Record<string, ChannelAdapterStatus>>({});
  const [channelLoadError, setChannelLoadError] = useState(false);

  const [projectId, setProjectId] = useState(() => params.get("project") ?? "");
  const [pin, setPin] = useState(() => {
    for (const key of ["watch", "review"]) {
      const value = params.get(key);
      if (projectId && value && /^note_[a-f0-9]{12}_r[1-9]\d*$/.test(value)) return key + ":" + value;
    }
    return "";
  });
  const [prompt, setPrompt] = useState(() =>
    pin.startsWith("review:")
      ? t("casebook.scheduleHint")
      : projectId && !pin
        ? t("scheduled.projectReviewPrompt")
        : "",
  );
  const watchPin = pin.startsWith("watch:");
  function visiblePrompt(value: string) {
    const { binding, question } = readBrief(value);
    if (binding.startsWith("watch:")) return t("casebook.watchSetup");
    return question || t("casebook.review");
  }
  const composer = useRef<HTMLFormElement>(null);

  const [mode, setMode] = useState<ComposerMode>("time");
  const [time, setTime] = useState("09:00");
  const [days, setDays] = useState<DaysChoice>("weekdays");
  const [advanced, setAdvanced] = useState("");
  const [timezone, setTimezone] = useState(() => browserTimezone());
  // Delivery is opt-in: an empty channel is what every monitor had before, and
  // it means the briefing stays in the app.
  const [deliveryChannel, setDeliveryChannel] = useState("");
  const [deliveryTarget, setDeliveryTarget] = useState("");
  const [savedTargets, setSavedTargets] = useState<Target[]>([]);
  const [deliveryTargetRef, setDeliveryTargetRef] = useState<string | null>(null);
  const [deliveryFormat, setDeliveryFormat] = useState<EmailDeliveryFormat>("");
  const [protectPdf, setProtectPdf] = useState(false);
  const [emailPdfPasswordConfigured, setEmailPdfPasswordConfigured] = useState(false);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [savedId, setSavedId] = useState("");
  const savedRun = runs.find(run => run.id === savedId);
  const [saving, setSaving] = useState(false);
  const [composerError, setComposerError] = useState<string | null>(null);

  // Keep the full IANA list stable across composer keystrokes and background polls.
  const zones = useMemo(() => timezoneOptions().map(zone => (
    <option key={zone} value={zone}>{zone}</option>
  )), []);

  // Stale-response guard: each refresh aborts the previous request and only
  // the newest sequence number may write state, so a slow 15s poll can never
  // overwrite the list a create/delete just updated.
  const refreshSeq = useRef(0);
  const refreshController = useRef<AbortController | null>(null);

  const refresh = useCallback(async () => {
    refreshController.current?.abort();
    const controller = new AbortController();
    refreshController.current = controller;
    const seq = ++refreshSeq.current;
    try {
      const rows = await api.listScheduledRuns(controller.signal);
      if (seq !== refreshSeq.current) return;
      setRuns(rows.filter(row => !["system:thesis-review","system:paper-settle","system:memory-consolidation"].includes(row.id)));
      setListError(null);
    } catch (error) {
      if (seq !== refreshSeq.current || controller.signal.aborted) return;
      setListError(error instanceof ApiError ? error.message : String(error));
    } finally {
      if (seq === refreshSeq.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = setInterval(() => void refresh(), POLL_MS);
    return () => {
      refreshSeq.current++; // invalidate any in-flight response
      refreshController.current?.abort();
      clearInterval(timer);
    };
  }, [refresh]);

  useEffect(() => {
    let cancelled = false;
    void request<{ targets: Target[] }>("/api/notifications?limit=1")
      .then(response => { if (!cancelled) setSavedTargets(response.targets ?? []); })
      .catch(() => { if (!cancelled) setChannelLoadError(true); });
    void api.getChannelStatus()
      .then((status) => {
        if (cancelled) return;
        setChannelStatus(status.channels ?? {});
      })
      .catch(() => {
        if (cancelled) return;
        setChannelStatus({});
        setChannelLoadError(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    void api.getChannelsConfig()
      .then((config) => {
        if (!cancelled) {
          setEmailPdfPasswordConfigured(config.channels.email?.pdf_password_configured === true);
        }
      })
      .catch(() => {
        if (!cancelled) setEmailPdfPasswordConfigured(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    // All statuses, so a job whose project was archived still shows its name.
    Promise.resolve()
      .then(() => api.listProjects("all"))
      .then((result) => { if (!cancelled) setProjects(result.projects ?? []); })
      .catch(() => { if (!cancelled) setProjects([]); });
    return () => {
      cancelled = true;
    };
  }, []);

  // Auto-disarm an armed delete after a few seconds (blur is unreliable on
  // Safari/iOS, where buttons do not take focus on click).
  useEffect(() => {
    if (pendingDelete === null) return;
    const timer = setTimeout(() => setPendingDelete(null), 5_000);
    return () => clearTimeout(timer);
  }, [pendingDelete]);

  function composedSchedule(): string | null {
    if (mode === "advanced") {
      const spec = advanced.trim();
      return spec ? spec : null;
    }
    const match = /^(\d{1,2}):(\d{2})$/.exec(time);
    if (!match) return null;
    return `${Number(match[2])} ${Number(match[1])} * * ${days === "every" ? "*" : "1-5"}`;
  }

  function forgetBinding(clearProject = false) {
    setPin("");
    const next = new URLSearchParams(params);
    next.delete("watch");
    next.delete("review");
    if (clearProject) next.delete("project");
    if (next.toString() !== params.toString()) setParams(next, { replace: true });
  }

  function resetComposer() {
    setEditing(null);
    setPrompt("");
    forgetBinding(true);
    setMode("time");
    setTime("09:00");
    setDays("weekdays");
    setAdvanced("");
    setTimezone(browserTimezone());
    setDeliveryChannel("");
    setDeliveryTarget("");
    setDeliveryTargetRef(null);
    setDeliveryFormat("");
    setProtectPdf(false);
    setProjectId("");
    setComposerError(null);
  }

  function beginEdit(run: ScheduledRun) {
    const cadence = describeCadence(run.schedule);
    setPendingDelete(null);
    setEditing(run);
    document.getElementById("scheduled-prompt")?.focus();
    const { binding, question } = readBrief(run.prompt);
    setPin(binding);
    setPrompt(question);
    composer.current?.scrollIntoView?.({block:"start"});
    setTimezone(displayZone(run));
    setDeliveryChannel(run.delivery_channel ?? "");
    setDeliveryTarget(run.delivery_target ?? "");
    setDeliveryTargetRef(run.delivery_target_ref);
    setDeliveryFormat(run.delivery_format === "html" || run.delivery_format === "pdf" ? run.delivery_format : "");
    setProtectPdf(run.protect_pdf === true);
    setProjectId(run.project_id ?? "");
    setComposerError(null);

    if (cadence.kind === "daily") {
      setMode("time");
      setDays("every");
      setTime(formatWallTime(cadence.hour, cadence.minute));
      setAdvanced("");
    } else if (cadence.kind === "weekly" && isWeekdayCadence(cadence.weekdays)) {
      setMode("time");
      setDays("weekdays");
      setTime(formatWallTime(cadence.hour, cadence.minute));
      setAdvanced("");
    } else {
      setMode("advanced");
      setAdvanced(run.schedule);
    }

  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setComposerError(null);
    if (!prompt.trim() && !watchPin) {
      setComposerError(t("scheduled.promptRequired"));
      return;
    }
    const schedule = composedSchedule();
    if (schedule === null) {
      setComposerError(t("scheduled.invalidTime"));
      return;
    }
    setSaving(true);
    try {
      const channel = deliveryChannel.trim();
      const target = deliveryTarget.trim();
      if (channel && !target && !deliveryTargetRef) {
        setComposerError(t("scheduled.deliveryTargetRequired"));
        return;
      }
      const payload = {
        prompt: watchPin ? pin : [pin, prompt.trim(), pin && reviewInstruction].filter(Boolean).join("\n"),
        schedule,
        timezone,
        delivery_channel: channel || null,
        delivery_target: channel && !deliveryTargetRef ? target : null,
        delivery_format: channel === "email" && deliveryFormat ? deliveryFormat : null,
        protect_pdf: channel === "email" && deliveryFormat === "pdf" && protectPdf,
        delivery_target_ref: channel ? deliveryTargetRef : null,
        // On edit, null removes the project; an unchanged id leaves the job's note in place.
        project_id: projectId || null,
      };
      const saved = editing
        ? await api.updateScheduledRun(editing.id, payload, editing.revision)
        : await api.createScheduledRun(payload);
      setSavedId(saved?.id ?? "");
      resetComposer();
      await refresh();
    } catch (error) {
      setComposerError(error instanceof ApiError ? error.message : String(error));
    } finally {
      setSaving(false);
    }
  }

  async function handleConfirmedDelete({ id, revision }: ScheduledRun) {
    setPendingDelete(null);
    try {
      await api.deleteScheduledRun(id, revision);
      if (editingId === id) resetComposer();
      await refresh();
    } catch (error) {
      setListError(error instanceof ApiError ? error.message : String(error));
    }
  }

  function cadenceLabel(run: ScheduledRun): string {
    const cadence = describeCadence(run.schedule);
    switch (cadence.kind) {
      case "interval":
        return t("scheduled.cadenceEvery", { interval: formatIntervalMs(cadence.ms) });
      case "daily":
        return t("scheduled.cadenceDaily", { time: formatWallTime(cadence.hour, cadence.minute) });
      case "weekly":
        return t("scheduled.cadenceWeekly", {
          days: formatWeekdays(cadence.weekdays, locale),
          time: formatWallTime(cadence.hour, cadence.minute),
        });
      default:
        return cadence.expression;
    }
  }

  function verdictCell(run: ScheduledRun): ReactNode {
    const verdict = run.last_verdict;
    if (verdict == null) {
      return (
        <p className={hintClass} data-testid={`verdict-empty-${run.id}`}>
          {t("scheduled.verdictEmpty")}
        </p>
      );
    }
    // A monitor built from an ad-hoc prompt never produces a verdict section,
    // and that is its correct permanent state: render nothing, not a warning.
    if (verdict.parse === "no_verdict_section") {
      return null;
    }
    if (verdict.parse === "contract_violation") {
      // Never show a wrong verdict: the malformed run reads as unreadable, and
      // the prior good one is still visible through `previous` next release.
      return (
        <p className={hintClass} data-testid={`verdict-unreadable-${run.id}`}>
          {t("scheduled.verdictUnreadable")}
        </p>
      );
    }
    const when = formatInZone(verdict.recorded_at, displayZone(run), locale);
    if (verdict.items.length === 0) {
      return (
        <p className={hintClass} data-testid={`verdict-nocalls-${run.id}`}>
          {t("scheduled.verdictNoCalls")} · {t("scheduled.verdictRecorded", { when })}
        </p>
      );
    }
    const stateName = (state: string) => {
      if (state === "no_calls") return t("scheduled.verdictNoCalls");
      const key = state === "mixed" ? "MIXED" : state;
      return t("scheduled.verdict_" + key, { defaultValue: state });
    };
    const delta =
      verdict.previous && verdict.previous.outcome !== verdict.outcome
        ? t("scheduled.verdictDelta", { was: stateName(verdict.previous.outcome), now: stateName(verdict.outcome) })
        : null;
    return (
      <p className="break-words text-xs text-muted-foreground" data-testid={`verdict-line-${run.id}`}>
        <span className="font-medium text-foreground">
          {verdict.items.map((item) => `${item.symbol} ${stateName(item.state)}${item.reason ? " · " + item.reason : ""}`).join(" · ")}
        </span>
        {" · "}
        {delta ? <span>{delta} · </span> : null}
        {t("scheduled.verdictRecorded", { when })}
      </p>
    );
  }

  function statusLabel(run: ScheduledRun): { label: string; tone: "success" | "danger" | "warning" | "neutral" } {
    if (run.paused) return { label: t("automation.paused"), tone: "neutral" };
    if (run.execution_result && run.status === "completed") {
      switch (run.execution_result) {
        case "queued": return { label: t("automation.queued"), tone: "warning" };
        case "skipped": return { label: t("automation.skipped"), tone: "neutral" };
        case "completed": return { label: t("scheduled.statusCompleted"), tone: "success" };
        default: return { label: t("scheduled.statusFailed"), tone: "danger" };
      }
    }
    switch (run.status) {
      case "completed":
        return { label: t("scheduled.statusCompleted"), tone: "success" };
      case "failed":
        return { label: t("scheduled.statusFailed"), tone: "danger" };
      case "running":
        return { label: t("scheduled.statusRunning"), tone: "warning" };
      case "cancelled":
        return { label: t("scheduled.statusCancelled"), tone: "neutral" };
      case "expired":
        return { label: t("scheduled.statusExpired", { defaultValue: "Expired" }), tone: "neutral" };
      default:
        return { label: t("scheduled.statusPending"), tone: "neutral" };
    }
  }

  const configuredDeliveryChannels = Object.values(channelStatus)
    .filter((channel) => channel.configured && channel.enabled && channel.available)
    .sort((a, b) => a.display_name.localeCompare(b.display_name));

  const selectedChannel = deliveryChannel ? channelStatus[deliveryChannel] : undefined;
  const selectedChannelIsAvailable = configuredDeliveryChannels.some(
    (channel) => channel.name === deliveryChannel,
  );
  const targetLabel = t(`scheduled.deliveryTargetKind_${selectedChannel?.delivery_target_kind || "destination"}`, {
    defaultValue: selectedChannel?.delivery_target_label || t("scheduled.deliveryTargetLabel"),
  });
  const targetPlaceholder = t(`scheduled.deliveryTargetPlaceholder_${selectedChannel?.delivery_target_kind || "destination"}`, {
    defaultValue: selectedChannel?.delivery_target_placeholder || t("scheduled.deliveryTargetPlaceholder"),
  });
  const targetInputType =
    selectedChannel?.delivery_target_input_type === "email" ? "email" : "text";
  const targetSuggestions = selectedChannel?.delivery_target_suggestions ?? [];

  return (
    <div className="mx-auto max-w-4xl space-y-5 px-3 py-5 sm:p-6">
      <header className="flex items-center gap-3">
        <CalendarClock className="h-6 w-6 text-primary" aria-hidden />
        <div>
          <h1 className="text-xl font-semibold">{t("scheduled.title")}</h1>
          <p className={hintClass}>{t("scheduled.subtitle")}</p>
        </div>
      </header>

      <nav aria-label={t("scheduled.title")} className="flex items-stretch gap-1 rounded-xl bg-muted p-1">
        {(
          [
            ["schedule", t("scheduled.listTitle"), CalendarClock],
            ["tasks", t("inbox.title"), ListChecks],
            ["tracking", t("automation.tracking"), ChartNoAxesCombined],
          ] as const
        ).map(([id, title, Icon]) => (
          <Link
            key={id}
            to={panelLink(id)}
            aria-current={panel === id ? "page" : undefined}
            className={cn(
              "flex min-w-0 flex-1 items-center justify-center gap-2 rounded-lg px-2 py-2.5 text-center text-sm [overflow-wrap:anywhere] font-medium focus-visible:ring-2 focus-visible:ring-primary",
              panel === id ? "bg-card text-primary shadow-sm" : "text-muted-foreground hover:text-foreground",
            )}
          >
            <Icon size={16} className="hidden sm:inline" aria-hidden />
            {title}
          </Link>
        ))}
      </nav>
      <div id="automation-tasks" hidden={panel !== "tasks"}>
        <TaskInbox />
      </div>
      {job && !loading && !found && !listError && (
        <p role="alert" className="text-sm text-destructive">
          {t("notices.resultUnavailable")}
        </p>
      )}
      <div id="automation-tracking" hidden={panel === "tasks"}>
        <AutomationPanel scheduleOnly={panel === "schedule"} />
      </div>
      <div id="automation-schedule" className="space-y-5" hidden={panel !== "schedule"}>
        <form ref={composer} onSubmit={handleSubmit} className="space-y-4 rounded-xl border bg-card p-5">
          <div className="flex flex-wrap justify-between gap-2">
            <h2 className="font-semibold">{t(editingId ? "scheduled.edit" : "scheduled.listTitle")}</h2>
            <a href="#automation-history" className="text-sm text-primary underline underline-offset-4">
              {t("automation.history")} · {runs.length}
            </a>
          </div>
          {savedRun && !editing && !savedRun.paused && <p role="status" className="text-sm text-emerald-800 dark:text-emerald-300">
            {t("notices.saved")} · <a className="underline" href="#saved-schedule">{t("scheduled.nextRun", {when:formatInZone(savedRun.next_run_at, displayZone(savedRun), locale)})}</a>
          </p>}
          {pin && (
            <p className="flex flex-wrap items-center gap-2 rounded-md bg-muted p-3 text-sm">
              <span className="font-medium">{t(watchPin ? "casebook.watchSetup" : "casebook.review")}</span>
              <Link className="underline" to={"/projects/" + encodeURIComponent(projectId)}>
                {projects.find((p) => p.project_id === projectId)?.name ?? t("projects.title")}
              </Link>
              {!editingId && (
                <button type="button" className="ms-auto underline" onClick={() => forgetBinding()}>
                  {t("casebook.unlink")}
                </button>
              )}
            </p>
          )}
          {editingId && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/40 px-3 py-2">
            <p className="text-sm">{t("scheduled.editingHint")}</p>
            <button
              type="button"
              onClick={resetComposer}
              className="inline-flex items-center gap-1.5 text-xs text-muted-foreground transition hover:text-foreground"
            >
              <X className="h-3.5 w-3.5" aria-hidden />
              {t("scheduled.cancelEdit")}
            </button>
          </div>
        )}
        <div hidden={watchPin} className="space-y-1.5">
          <label htmlFor="scheduled-prompt" className={labelClass}>
            {t("scheduled.promptLabel")}
          </label>
          <textarea
            id="scheduled-prompt"
            required={!watchPin}
            rows={projectId && !pin ? 4 : 2}
            readOnly={watchPin}
            value={watchPin?t("casebook.watchSetup"):prompt}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder={t("scheduled.promptPlaceholder")}
            className={fieldClass}
          />
        </div>

        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div className="space-y-1.5">
            <label htmlFor="scheduled-mode" className={labelClass}>
              {t("scheduled.modeLabel")}
            </label>
            <select
              id="scheduled-mode"
              value={mode}
              onChange={(e) => setMode(e.target.value as ComposerMode)}
              className={fieldClass}
            >
              <option value="time">{t("scheduled.modeTime")}</option>
              <option value="advanced">{t("scheduled.modeAdvanced")}</option>
            </select>
          </div>

          {mode === "time" ? (
            <>
              <div className="space-y-1.5">
                <label htmlFor="scheduled-time" className={labelClass}>
                  {t("scheduled.timeLabel")}
                </label>
                <input
                  id="scheduled-time"
                  type="time"
                  required
                  value={time}
                  onChange={(e) => setTime(e.target.value)}
                  className={fieldClass}
                />
              </div>
              <div className="space-y-1.5">
                <label htmlFor="scheduled-days" className={labelClass}>
                  {t("scheduled.daysLabel")}
                </label>
                <select
                  id="scheduled-days"
                  value={days}
                  onChange={(e) => setDays(e.target.value as DaysChoice)}
                  className={fieldClass}
                >
                  <option value="weekdays">{t("scheduled.daysWeekdays")}</option>
                  <option value="every">{t("scheduled.daysEveryDay")}</option>
                </select>
              </div>
            </>
          ) : (
            <div className="space-y-1.5 sm:col-span-2">
              <label htmlFor="scheduled-advanced" className={labelClass}>
                {t("scheduled.scheduleLabel")}
              </label>
              <input
                id="scheduled-advanced"
                required
                value={advanced}
                onChange={(e) => setAdvanced(e.target.value)}
                placeholder="30 23 * * 1-5"
                className={cn(fieldClass, "font-mono")}
              />
              <p className={hintClass}>{t("scheduled.advancedHint")}</p>
            </div>
          )}

          <div className="space-y-1.5">
            <label htmlFor="scheduled-timezone" className={labelClass}>
              {t("scheduled.timezoneLabel")}
            </label>
            <select
              id="scheduled-timezone"
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
              className={fieldClass}
            >
              {zones}
            </select>
          </div>
        </div>

        <div className="space-y-1.5">
          <label htmlFor="scheduled-project" className={labelClass}>
            {t("scheduled.projectLabel")}
          </label>
          <select
            id="scheduled-project"
            disabled={!!pin}
            value={projectId}
            onChange={(e) => setProjectId(e.target.value)}
            className={fieldClass}
          >
            <option value="">{t("scheduled.projectNone")}</option>
            {projects
              .filter((project) => project.status === "active" || project.project_id === projectId)
              .map((project) => (
                <option key={project.project_id} value={project.project_id}>
                  {project.status === "archived"
                    ? `${project.name} · ${t("projects.status_archived")}`
                    : project.name}
                </option>
              ))}
            {projectId && !projects.some((project) => project.project_id === projectId) && (
              <option value={projectId}>{t("scheduled.projectLabel")}</option>
            )}
          </select>
          <p className={hintClass}>{t("scheduled.projectHint")}</p>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className={cn("space-y-1.5",!deliveryChannel&&"sm:col-span-2")}>
            <label htmlFor="scheduled-delivery-channel" className={labelClass}>
              {t("scheduled.deliveryChannelLabel")}
            </label>
            <select
              id="scheduled-delivery-channel"
              value={deliveryTargetRef ? "ref:" + deliveryTargetRef : deliveryChannel}
              onChange={(e) => {
                const selection = savedTargets.find(t => "ref:" + t.ref === e.target.value);
                if (selection) {
                  setDeliveryTargetRef(selection.ref);
                  setDeliveryChannel(selection.channel);
                  setDeliveryTarget("");
                  if (selection.channel !== "email") {
                    setDeliveryFormat("");
                    setProtectPdf(false);
                  }
                  return;
                }
                const nextChannel = e.target.value;
                if (nextChannel !== deliveryChannel || deliveryTargetRef) {
                  setDeliveryTarget("");
                  setDeliveryTargetRef(null);
                }
                setDeliveryChannel(nextChannel);
                if (nextChannel !== "email") {
                  setDeliveryFormat("");
                  setProtectPdf(false);
                }
              }}
              className={fieldClass}
            >
              <option value="">{t("scheduled.deliveryInApp")}</option>
              {savedTargets.map(item => (
                <option key={item.ref} value={"ref:" + item.ref}>{item.label} · {item.channel}</option>
              ))}
              {deliveryTargetRef && !savedTargets.some(item => item.ref === deliveryTargetRef) && (
                <option value={"ref:" + deliveryTargetRef}>{t("scheduled.deliveryUnknownTarget")}</option>
              )}
              {deliveryChannel && !deliveryTargetRef && !selectedChannelIsAvailable && (
                <option value={deliveryChannel}>
                  {t("scheduled.deliveryChannelUnavailable", {
                    channel: selectedChannel?.display_name || deliveryChannel,
                  })}
                </option>
              )}
              {configuredDeliveryChannels.map((channel) => (
                <option key={channel.name} value={channel.name}>
                  {channel.display_name}
                </option>
              ))}
            </select>
            {channelLoadError ? (
              <p className="text-xs text-danger">{t("scheduled.deliveryChannelsLoadFailed")}</p>
            ) : configuredDeliveryChannels.length === 0 && !savedTargets.length && !deliveryChannel ? (
              <p className={hintClass}>{t("scheduled.deliveryNoChannels")}</p>
            ) : (
              <p className={hintClass}>{t("scheduled.deliveryHint")}</p>
            )}
          </div>
          <div hidden={!deliveryChannel} className="space-y-1.5">
            <label htmlFor="scheduled-delivery-target" className={labelClass}>
              {targetLabel}
            </label>
            <input
              id="scheduled-delivery-target"
              type={deliveryTargetRef ? "text" : targetInputType}
              disabled={!deliveryChannel || !!deliveryTargetRef}
              value={deliveryTargetRef ? (savedTargets.find(x => x.ref === deliveryTargetRef)?.label ?? t("scheduled.deliveryUnknownTarget")) : deliveryTarget}
              onChange={(e) => {
                setDeliveryTarget(e.target.value);
                setDeliveryTargetRef(null);
              }}
              placeholder={
                deliveryChannel
                  ? targetPlaceholder
                  : t("scheduled.deliveryTargetDisabled")
              }
              className={fieldClass}
            />
            {deliveryChannel && !deliveryTargetRef && targetSuggestions.length > 0 && (
              <select
                aria-label={t("scheduled.deliveryKnownTargetLabel")}
                value=""
                onChange={(e) => {
                  if (!e.target.value) return;
                  setDeliveryTarget(e.target.value);
                  setDeliveryTargetRef(null);
                }}
                className={fieldClass}
              >
                <option value="">{t("scheduled.deliveryKnownTargetPlaceholder")}</option>
                {targetSuggestions.map((suggestion) => {
                  const label = suggestion.kind
                    ? t(`scheduled.deliverySuggestionKind_${suggestion.kind}`, {
                        defaultValue: suggestion.label || suggestion.target,
                      })
                    : suggestion.label || suggestion.target;
                  return (
                    <option
                      key={`${suggestion.kind || "target"}:${suggestion.target}`}
                      value={suggestion.target}
                    >
                      {label} · {maskDeliveryTarget(suggestion.target)}
                    </option>
                  );
                })}
              </select>
            )}
          </div>
          {deliveryChannel.trim() === "email" && (
            <div className="space-y-1.5 sm:col-span-2">
              <label htmlFor="scheduled-delivery-format" className={labelClass}>
                {t("scheduled.deliveryFormatLabel")}
              </label>
              <select
                id="scheduled-delivery-format"
                value={deliveryFormat}
                onChange={(e) => {
                  const nextFormat = e.target.value as EmailDeliveryFormat;
                  setDeliveryFormat(nextFormat);
                  if (nextFormat !== "pdf") setProtectPdf(false);
                }}
                className={fieldClass}
              >
                <option value="">{t("scheduled.deliveryFormatDefault")}</option>
                <option value="html">{t("scheduled.deliveryFormatHtml")}</option>
                <option value="pdf">{t("scheduled.deliveryFormatPdf")}</option>
              </select>
              <p className={hintClass}>
                {deliveryFormat === "html"
                  ? t("scheduled.deliveryFormatHtmlHint")
                  : deliveryFormat === "pdf"
                    ? t("scheduled.deliveryFormatPdfHint")
                    : t("scheduled.deliveryFormatDefaultHint")}
              </p>
              {deliveryFormat === "pdf" && (
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={protectPdf}
                    disabled={!emailPdfPasswordConfigured && !protectPdf}
                    onChange={(e) => setProtectPdf(e.target.checked)}
                  />
                  <span>{t("scheduled.deliveryProtectPdf")}</span>
                </label>
              )}
              {deliveryFormat === "pdf" && !emailPdfPasswordConfigured && !protectPdf && (
                <p className={hintClass}>{t("scheduled.deliveryProtectPdfUnavailable")}</p>
              )}
            </div>
          )}
        </div>

        <div className="flex flex-wrap gap-2 rounded-lg bg-muted/60 px-3 py-2 text-sm">
          <b>{mode==="time" ? (days==="weekdays"?t("scheduled.daysWeekdays"):t("scheduled.daysEveryDay"))+" "+time:advanced}</b>
          <span>{timezone}</span><span className="ms-auto">{selectedChannel?.display_name || (deliveryChannel?t("scheduled.deliveryUnknownTarget"):t("scheduled.deliveryInApp"))}</span>
        </div>
        {composerError && (
          <p role="alert" className="text-sm text-danger">
            {composerError}
          </p>
        )}

        <div className="flex flex-wrap items-center gap-3">
          <button
            type="submit"
            disabled={saving}
            className="inline-flex items-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {saving ? (
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
            ) : editingId ? (
              <Save className="h-4 w-4" aria-hidden />
            ) : (
              <Plus className="h-4 w-4" aria-hidden />
            )}
            {editingId ? t("scheduled.saveChanges") : t("scheduled.create")}
          </button>
          {editingId && (
            <button
              type="button"
              disabled={saving}
              onClick={resetComposer}
              className="rounded-md border px-3 py-2 text-sm text-muted-foreground transition hover:bg-muted disabled:opacity-60"
            >
              {t("scheduled.cancelEdit")}
            </button>
          )}
          <p className={hintClass}>{t("scheduled.executorHint")}</p>
        </div>
      </form>

      <section id="automation-history" aria-label={t("scheduled.listTitle")} className="scroll-mt-28 sm:scroll-mt-16 rounded-xl border bg-card">
        <h2 className="border-b px-5 py-3 font-semibold">{t("scheduled.listTitle")} · {t("automation.history")} ({runs.length})</h2>
        {loading ? (
          <div className="flex items-center justify-center gap-2 p-8 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
            {t("scheduled.loading")}
          </div>
        ) : listError && runs.length === 0 ? (
          <div className="space-y-2 p-6 text-sm">
            <p className="text-danger">{listError}</p>
            <button
              type="button"
              onClick={() => void refresh()}
              className="rounded-md border px-3 py-1.5 text-sm transition hover:bg-muted"
            >
              {t("scheduled.retry")}
            </button>
          </div>
        ) : runs.length === 0 ? (
          <p className="p-8 text-center text-sm text-muted-foreground">
            <ResearchObject shape="schedule" />
            {t("scheduled.empty")}
          </p>
        ) : (
          <>
          {listError && (
            <p role="alert" className="border-b px-4 py-2 text-xs text-danger">
              {listError}
            </p>
          )}
          <ul className="divide-y">
            {runs.map((run) => {
              const status = statusLabel(run);
              const active = run.status === "running" || run.delivery_status === "sending";
              const latest = run.run_history?.[0];
              const zone = displayZone(run);
              return (
                <li key={run.id} id={run === savedRun ? "saved-schedule" : undefined} ref={run === target ? linkedJob : undefined}
                  tabIndex={run === target ? -1 : undefined}
                  className={cn("flex flex-wrap items-start gap-3 p-4",
                    run === target && "border-s-2 border-primary bg-primary/5")}>
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      {run.title && <span className="font-semibold">{run.title}</span>}
                      <span className="font-medium">{cadenceLabel(run)}</span>
                      <span className={hintClass}>{zone}</span>
                      <StatusPill label={status.label} tone={status.tone} />
                    </div>
                    <p className="line-clamp-2 break-words text-sm text-muted-foreground">{visiblePrompt(run.prompt)}</p>
                    {!run.paused && <p className={hintClass}>
                      {["expired", "failed", "cancelled"].includes(run.status)
                        ? t("scheduled.noFurtherRuns", { defaultValue: "No further runs" })
                        : t("scheduled.nextRun", {
                            when: formatInZone(run.next_run_at, zone, locale),
                          })}
                    </p>}
                    {run.end_at != null && (
                      <p className={hintClass}>
                        {t("scheduled.endsAt", {
                          defaultValue: "Ends {{when}}",
                          when: formatInZone(run.end_at, zone, locale),
                        })}
                      </p>
                    )}
                    {run.project_id && (
                      <p className={cn(hintClass, "flex items-center gap-1")}>
                        <FolderKanban className="h-3.5 w-3.5" aria-hidden />
                        {t("scheduled.projectSummary")}{" "}
                        <Link
                          to={`/projects/${encodeURIComponent(run.project_id)}${run.project_note_id ? `?note=${encodeURIComponent(run.project_note_id)}` : ""}`}
                          className="text-foreground hover:text-primary hover:underline"
                        >
                          {projects.find((project) => project.project_id === run.project_id)?.name ?? t("projects.title")}
                        </Link>
                      </p>
                    )}
                    {latest?.project_attachment_failed && (
                      <p className="text-xs text-warning">{t("scheduled.filing.unattached")}</p>
                    )}
                    {latest?.project_filing && (
                      <p className={cn("text-xs", latest.project_filing === "failed" ? "text-danger"
                        : latest.project_filing === "pending" ? "text-warning" : "text-muted-foreground")}>
                        {t(`scheduled.filing.${latest.project_filing}`)}
                        {latest.project_filing === "pending" && !run.paused && latest.filing_retry_at != null &&
                          <> · {t("scheduled.filing.retry", { when: formatInZone(latest.filing_retry_at, zone, locale) })}</>}
                      </p>
                    )}
                    {run.last_error && (
                      <details className="break-words text-xs text-danger">
                        <summary className="cursor-pointer">{t("projects.col_detail")}</summary>
                        {t("scheduled.lastError", { error: run.last_error })}
                      </details>
                    )}
                    {run.delivery_channel && (
                      <>
                        <p className={hintClass}>
                          {t("scheduled.deliverySummary", {
                            channel:
                              channelStatus[run.delivery_channel]?.display_name ||
                              run.delivery_channel,
                            target:
                              run.delivery_target_label ||
                              run.delivery_target ||
                              t("scheduled.deliveryUnknownTarget"),
                          })}
                        </p>
                        <p
                          className={
                            run.delivery_status === "failed"
                              ? "break-words text-xs text-danger"
                              : hintClass
                          }
                        >
                          {["unknown", "partial", "revoked"].includes(run.delivery_status)
                            ? t(`notices.${run.delivery_status as "unknown" | "partial" | "revoked"}`)
                            : t(`scheduled.delivery_${run.delivery_status}`, {
                            channel:
                              channelStatus[run.delivery_channel]?.display_name ||
                              run.delivery_channel,
                            defaultValue: t("scheduled.delivery_none", {
                              channel:
                                channelStatus[run.delivery_channel]?.display_name ||
                                run.delivery_channel,
                            }),
                          })}
                          {run.delivery_status === "failed" && run.delivery_error
                            ? ` — ${run.delivery_error}`
                            : ""}
                        </p>
                      </>
                    )}
                    {latest?.session_id && <div className="flex flex-wrap items-center gap-2 pt-1 text-sm">
                      <Link className="font-medium text-primary underline underline-offset-4" to={"/?session=" + encodeURIComponent(latest.session_id)}>
                        {t(latest.result === "completed" ? "notices.openResult" : latest.result === "queued" ? "inbox.progress" : "projects.col_detail")}
                      </Link>
                      <time className={hintClass}>{formatInZone(latest.at, zone, locale)}</time>
                    </div>}
                    {(!latest || run.last_verdict) && verdictCell(run)}
                    {!!run.run_history?.length && (
                      <details className={hintClass}>
                        <summary className="cursor-pointer">{t("automation.history")}</summary>
                        {run.run_history.map((entry, index) => (
                          <div key={index} className="mt-2 flex flex-wrap gap-3">
                            {entry.session_id ? (
                              <Link className="underline" to={"/?session=" + encodeURIComponent(entry.session_id)}>
                                {formatInZone(entry.at, zone, locale)}
                              </Link>
                            ) : formatInZone(entry.at, zone, locale)}
                            <span>{entry.result === "queued" ? t("automation.queued") :
                              entry.result === "completed" ? t("scheduled.statusCompleted") : t("scheduled.statusFailed")}</span>
                            {entry.project_attachment_failed && index > 0 && <span>{t("scheduled.filing.unattached")}</span>}
                            {entry.project_filing && index > 0 && <span>{t(`scheduled.filing.${entry.project_filing}`)}</span>}
                            {entry.project_filing === "filed" && entry.filed_project_id && entry.project_revision && (
                              <Link className="text-primary underline"
                                to={`/projects/${encodeURIComponent(entry.filed_project_id)}?note=${encodeURIComponent(entry.project_revision)}`}>
                                {t("projects.filedReview")}
                              </Link>
                            )}
                            {entry.tokens != null && <span>{entry.tokens.toLocaleString()} {t("agent.tokenUsage.live")}</span>}
                          </div>
                        ))}
                      </details>
                    )}
                  </div>
                  {run.source_type!=="system"&&<div className="flex flex-wrap items-center gap-1.5">
                    {!active && !["expired", "cancelled"].includes(run.status) && <ResearchControls id={run.id} revision={run.revision} paused={run.paused} failed={run.status==="failed"} refresh={refresh} />}
                    <button
                      type="button"
                      onClick={() => beginEdit(run)}
                      disabled={active}
                      aria-label={t("scheduled.editAria", { prompt: visiblePrompt(run.prompt) })}
                      title={
                        active
                          ? t("scheduled.editRunningDisabled")
                          : undefined
                      }
                      className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs text-muted-foreground transition hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <Pencil className="h-3.5 w-3.5" aria-hidden />
                      {t("scheduled.edit")}
                    </button>
                    {pendingDelete?.id === run.id && pendingDelete.revision === run.revision ? (
                      <>
                        {/* Cancel first so an accidental double-click disarms instead of destroying. */}
                        <button
                          type="button"
                          onClick={() => setPendingDelete(null)}
                          className="rounded-md border px-2.5 py-1.5 text-xs text-muted-foreground transition hover:bg-muted"
                        >
                          {t("layout.cancel")}
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleConfirmedDelete(pendingDelete)}
                          aria-label={t("scheduled.confirmDeleteAria", { prompt: visiblePrompt(run.prompt) })}
                          className="inline-flex items-center gap-1.5 rounded-md border border-danger bg-danger/10 px-2.5 py-1.5 text-xs text-danger transition"
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden />
                          {t("scheduled.confirmDelete")}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setPendingDelete(run)}
                        aria-label={t("scheduled.deleteAria", { prompt: visiblePrompt(run.prompt) })}
                        className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs text-muted-foreground transition hover:bg-muted"
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden />
                        {t("scheduled.delete")}
                      </button>
                    )}
                  </div>}
                </li>
              );
            })}
          </ul>
          </>
        )}
      </section>
      </div>
    </div>
  );
}
