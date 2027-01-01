import { apiNetworkAvailable } from "@/lib/apiTransport";
import {
  createContext,
  forwardRef,
  memo,
  useCallback,
  useContext,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import { Activity, Ban, CheckCircle2, Loader2, OctagonX, RotateCcw } from "lucide-react";
import { toast } from "sonner";
import {
  ApiError,
  api,
  type LiveAction,
  type LiveHalted,
  type LiveStatus,
} from "@/lib/api";
import { AgentAvatar } from "@/components/chat/AgentAvatar";
import { RunnerStatus } from "@/components/chat/RunnerStatus";

const LIVE_STATUS_POLL_INTERVAL_MS = 15_000;

function normalizeBrokerScope(broker: string | null | undefined): string | null {
  const normalized = broker?.trim().toLowerCase();
  return normalized || null;
}

function isGlobalLiveHalt(halt: LiveHalted | null): boolean {
  return halt != null && normalizeBrokerScope(halt.broker) == null;
}

function haltScopeStillActive(halt: LiveHalted, status: LiveStatus): boolean {
  const broker = normalizeBrokerScope(halt.broker);
  if (!broker) return status.global_halted;
  return status.global_halted || status.brokers.some((item) => (
    normalizeBrokerScope(item.auth.broker) === broker && item.halted
  ));
}

function liveActionStyle(kind: string): { icon: typeof Activity; tone: string } {
  switch (kind) {
    case "order_submit_unconfirmed":
    case "order_cancel_unconfirmed":
    case "order_rejected":
    case "breach":
      return { icon: Ban, tone: "border-amber-500/40 bg-amber-500/5 text-amber-600 dark:text-amber-400" };
    case "halt_tripped":
      return { icon: OctagonX, tone: "border-destructive/40 bg-destructive/5 text-destructive" };
    case "mandate_committed":
    case "halt_cleared":
      return { icon: CheckCircle2, tone: "border-emerald-500/40 bg-emerald-500/5 text-emerald-600 dark:text-emerald-400" };
    default:
      return { icon: Activity, tone: "border-sky-500/40 bg-sky-500/5 text-sky-600 dark:text-sky-400" };
  }
}

export const LiveActionChip = memo(function LiveActionChip({ action }: { action: LiveAction }) {
  const { t } = useTranslation();
  const { icon: Icon, tone } = liveActionStyle(action.kind);
  const label = action.kind === "order_submit_unconfirmed"
    ? t("agent.submitUnconfirmed")
    : action.kind === "order_cancel_unconfirmed"
      ? t("agent.cancelUnconfirmed")
      : action.kind.replace(/_/g, " ");
  return (
    <div className="flex gap-3">
      <AgentAvatar />
      <div className="flex-1 min-w-0">
        <div className={["inline-flex max-w-full flex-wrap items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs", tone].join(" ")}>
          <Icon className="h-3 w-3 shrink-0" />
          <span className="shrink-0 font-medium uppercase tracking-wide text-[10px]">{t("agent.runtimeBadge")}</span>
          <span className="shrink-0 font-medium">{label}</span>
          {action.intent_normalized && (
            <span className="truncate text-foreground/80">· {action.intent_normalized}</span>
          )}
          {action.outcome && (
            <span className="shrink-0 font-mono text-[10px] text-muted-foreground">· {action.outcome}</span>
          )}
          {action.remote_tool && (
            <span className="shrink-0 font-mono text-[10px] text-muted-foreground">· {action.remote_tool}</span>
          )}
          {action.error && <span className="truncate text-destructive">· {action.error}</span>}
        </div>
      </div>
    </div>
  );
});

export interface LiveRuntimePanelHandle {
  resetSession(): void;
  handleMandateCommitted(): void;
  handleHalted(halted: LiveHalted): void;
  handleResumed(): void;
  handleLiveAction(action: LiveAction): void;
}

interface RuntimeContextValue {
  liveStatus: LiveStatus | null;
  statusReadFailed: boolean;
  liveActive: boolean;
  showControls: boolean;
  liveIsHalted: boolean;
  halting: boolean;
  resuming: boolean;
  refreshLiveStatus: () => Promise<void>;
  haltLive: () => Promise<void>;
  resumeLive: () => Promise<void>;
}

const RuntimeContext = createContext<RuntimeContextValue | null>(null);

interface Props {
  sessionId: string | null;
  hasLiveItems: boolean;
  children: ReactNode;
}

export const LiveRuntimePanel = memo(forwardRef<LiveRuntimePanelHandle, Props>(
  function LiveRuntimePanel({ sessionId, hasLiveItems, children }, ref) {
    const { t } = useTranslation();
    const [hasCommittedMandate, setHasCommittedMandate] = useState(false);
    const [liveHalted, setLiveHalted] = useState<LiveHalted | null>(null);
    const [halting, setHalting] = useState(false);
    const [resuming, setResuming] = useState(false);
    const [liveStatus, setLiveStatus] = useState<LiveStatus | null>(null);

    const currentRead = useRef<AbortController | null>(null);
    const [statusReadFailed, setStatusReadFailed] = useState(false);
    const refreshLiveStatus = useCallback(async () => {
      currentRead.current?.abort();
      const controller = new AbortController();
      currentRead.current = controller;
      try {
        const next = await api.getLiveStatus(controller.signal);
        if (controller.signal.aborted) return;
        setStatusReadFailed(false);
        setLiveStatus(next);
        // An event bridges the gap until the next authoritative snapshot.
        setHasCommittedMandate(false);
        setLiveHalted((current) => (
          current && !haltScopeStillActive(current, next) ? null : current
        ));
      } catch (error) {
        if (controller.signal.aborted) return;
        const unsupported = error instanceof ApiError && (error.status === 404 || error.status === 501);
        setStatusReadFailed(!unsupported);
        if (unsupported) setLiveStatus(null);
      } finally {
        if (currentRead.current === controller) currentRead.current = null;
      }
    }, []);

    useEffect(() => {
      // This timer only updates the status display. Keep event handling,
      // explicit refreshes and server-side mandate checks independent.
      let timer: number | undefined;
      const poll = () => {
        if (!currentRead.current) void refreshLiveStatus();
      };
      const sync = () => {
        window.clearInterval(timer);
        if (document.hidden || !apiNetworkAvailable()) return;
        poll();
        timer = window.setInterval(poll, LIVE_STATUS_POLL_INTERVAL_MS);
      };
      sync();
      document.addEventListener("visibilitychange", sync);
      window.addEventListener("online", sync);
      window.addEventListener("offline", sync);
      return () => {
        document.removeEventListener("visibilitychange", sync);
        window.removeEventListener("online", sync);
        window.removeEventListener("offline", sync);
        window.clearInterval(timer);
        currentRead.current?.abort();
        currentRead.current = null;
      };
    }, [refreshLiveStatus]);

    useImperativeHandle(ref, () => ({
      resetSession() {
        setHasCommittedMandate(false);
        setLiveHalted(null);
        void refreshLiveStatus();
      },
      handleMandateCommitted() {
        setHasCommittedMandate(true);
        void refreshLiveStatus();
      },
      handleHalted(halted: LiveHalted) {
        setLiveHalted(halted);
        void refreshLiveStatus();
      },
      handleResumed() {
        setLiveHalted(null);
        void refreshLiveStatus();
      },
      handleLiveAction(action: LiveAction) {
        if (action.kind === "mandate_committed") setHasCommittedMandate(true);
        if (action.kind === "halt_tripped") {
          setLiveHalted({ broker: action.broker, reason: action.intent_normalized });
        }
        if (action.kind === "halt_cleared") setLiveHalted(null);
        if (["mandate_committed", "halt_tripped", "halt_cleared"].includes(action.kind)) {
          void refreshLiveStatus();
        }
      },
    }), [refreshLiveStatus]);

    const haltLive = useCallback(async () => {
      if (halting) return;
      setHalting(true);
      try {
        await api.haltLive(sessionId ?? undefined);
        setLiveHalted((current) => current ?? {
          broker: null,
          by: "frontend",
          tripped_at: new Date().toISOString(),
        });
        void refreshLiveStatus();
        toast.success(t("agent.connectorHalted"));
      } catch (error) {
        toast.error(error instanceof Error ? error.message : t("agent.failedToHaltConnector"));
      } finally {
        setHalting(false);
      }
    }, [halting, sessionId, t, refreshLiveStatus]);

    const resumeLive = useCallback(async () => {
      if (resuming) return;
      setResuming(true);
      try {
        await api.resumeLive(sessionId ?? undefined);
        setLiveHalted(null);
        void refreshLiveStatus();
        toast.success(t("agent.connectorResumed"));
      } catch (error) {
        toast.error(error instanceof Error ? error.message : t("agent.failedToResumeConnector"));
      } finally {
        setResuming(false);
      }
    }, [resuming, sessionId, t, refreshLiveStatus]);

    // A saved credential alone is not an active trading mandate. Keep the
    // kill switch directly accessible while live or when status goes stale.
    const activeBroker = liveStatus?.brokers.some(broker =>
      broker.runner?.alive || broker.halted || (broker.mandate && !broker.mandate.expired)
    );
    const liveActive = hasLiveItems || hasCommittedMandate || !!liveHalted ||
      !!liveStatus?.global_halted || !!activeBroker ||
      !!liveStatus?.brokers.some(broker => broker.auth.oauth_token_present || broker.mandate);
    const showControls = hasCommittedMandate || !!liveHalted || !!liveStatus?.global_halted ||
      !!activeBroker || (liveActive && (statusReadFailed || !liveStatus));
    const liveIsHalted =
      isGlobalLiveHalt(liveHalted) || (liveStatus?.global_halted ?? false);

    const value = useMemo<RuntimeContextValue>(() => ({
      liveStatus,
      statusReadFailed,
      liveActive,
      showControls,
      liveIsHalted,
      halting,
      resuming,
      refreshLiveStatus,
      haltLive,
      resumeLive,
    }), [
      haltLive,
      halting,
      liveActive,
      showControls,
      liveIsHalted,
      liveStatus,
      statusReadFailed,
      refreshLiveStatus,
      resumeLive,
      resuming,
    ]);

    return (
      <RuntimeContext.Provider value={value}>
        {children}
      </RuntimeContext.Provider>
    );
  },
));

export function LiveRuntimeStatus({ idle = false }: { idle?: boolean }) {
  const { t } = useTranslation();
  const runtime = useContext(RuntimeContext);
  if (!runtime) return null;
  if (idle && (runtime.showControls || runtime.statusReadFailed)) return null;
  if (runtime.statusReadFailed && (runtime.liveActive || runtime.liveStatus)) {
    return <div role="status" className="flex flex-wrap items-center gap-2 text-xs text-warning">
      {t("runtime.statusUnavailable")}
      <button type="button" className="underline" onClick={runtime.refreshLiveStatus}>{t("runtime.retry")}</button>
      {runtime.showControls && <LiveRuntimeControl />}
    </div>;
  }
  if (!idle && !runtime.showControls) return null;
  return (
    <RunnerStatus
      idle={idle}
      controls={<LiveRuntimeControl />}
      status={runtime.liveStatus}
      halted={runtime.liveIsHalted}
      onRefresh={runtime.refreshLiveStatus}
    />
  );
}

export function LiveRuntimeControl() {
  const { t } = useTranslation();
  const runtime = useContext(RuntimeContext);
  if (!runtime?.liveActive) return null;
  return (
    <div className="ms-auto flex flex-wrap items-center gap-2">
      {runtime.liveIsHalted ? (
        <>
          <span className="inline-flex items-center gap-1.5 rounded-lg bg-destructive/10 px-2.5 py-1 text-xs font-medium text-destructive">
            <OctagonX className="h-3 w-3" />
            {t("agent.connectorHalted")}
          </span>
          <button
            type="button"
            onClick={runtime.resumeLive}
            disabled={runtime.resuming}
            className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-40"
            title={t("agent.resumeConnectorTitle")}
          >
            {runtime.resuming
              ? <Loader2 className="h-3 w-3 animate-spin" />
              : <RotateCcw className="h-3 w-3" />}
            {t("agent.resumeConnector")}
          </button>
        </>
      ) : (
        <button
          type="button"
          onClick={runtime.haltLive}
          disabled={runtime.halting}
          className="inline-flex items-center gap-1.5 rounded-lg border border-destructive/40 bg-destructive/5 px-2.5 py-1 text-xs font-medium text-destructive transition-colors hover:bg-destructive/10 disabled:opacity-40"
          title={t("agent.haltConnectorTitle")}
        >
          {runtime.halting
            ? <Loader2 className="h-3 w-3 animate-spin" />
            : <OctagonX className="h-3 w-3" />}
          {t("agent.haltConnector")}
        </button>
      )}
    </div>
  );
}
