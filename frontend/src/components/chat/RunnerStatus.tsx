import { formatUsd } from "@/lib/formatters";
import i18n from '@/i18n';
import { RunnerBudgetControls } from "./RunnerBudgetControls";
import { memo, useRef, useCallback, useEffect, useState } from "react";
import {
  Activity,
  Power,
  PlugZap,
  ShieldCheck,
  Clock,
  Loader2,
  ChevronDown,
  CircleDot,
  CircleSlash,
  OctagonX,
} from "lucide-react";
import { toast } from "sonner";
import {
  api,
  type LiveStatus,
  type LiveBrokerStatus,
  type LiveBrokerAuthStatus,
  type LiveMandateLimits,
  type LiveAuthorizeResponse,
} from "@/lib/api";

interface Props {
  idle?: boolean;
  controls?: React.ReactNode;
  /** Shared `GET /live/status` snapshot, polled once by the parent (Agent.tsx).
   * `null` until the first poll resolves. */
  status: LiveStatus | null;
  /** When true, every broker's halted banner reflects the global kill switch. */
  halted?: boolean;
  /** Forces the parent to re-poll immediately (e.g. after a runner start/stop). */
  onRefresh: () => void;
}

function formatRelative(value: string | number | null | undefined): string {
  if (value == null || value === "") return i18n.t("runnerStatus.never");
  const then = typeof value === "number"
    ? (value < 1_000_000_000_000 ? value * 1000 : value)
    : new Date(value).getTime();
  if (!Number.isFinite(then)) return i18n.t("runnerStatus.unknown");
  const deltaSec = Math.round((Date.now() - then) / 1000);
  if (deltaSec < 0) return i18n.t("runnerStatus.justNow");
  if (deltaSec < 60) return i18n.t("runnerStatus.secondsAgo", { n: deltaSec });
  if (deltaSec < 3600) return i18n.t("runnerStatus.minutesAgo", { n: Math.floor(deltaSec / 60) });
  if (deltaSec < 86_400) return i18n.t("runnerStatus.hoursAgo", { n: Math.floor(deltaSec / 3600) });
  return i18n.t("runnerStatus.daysAgo", { n: Math.floor(deltaSec / 86_400) });
}

function formatCountdown(iso: string | undefined): { label: string; expired: boolean; soon: boolean } {
  if (!iso) return { label: "—", expired: false, soon: false };
  const target = new Date(iso).getTime();
  if (!Number.isFinite(target)) return { label: i18n.t("runnerStatus.unknown"), expired: false, soon: false };
  const deltaSec = Math.round((target - Date.now()) / 1000);
  if (deltaSec <= 0) return { label: i18n.t("runnerStatus.expired"), expired: true, soon: false };
  const days = Math.floor(deltaSec / 86_400);
  const hours = Math.floor((deltaSec % 86_400) / 3600);
  const minutes = Math.floor((deltaSec % 3600) / 60);
  const soon = deltaSec < 86_400;
  if (days > 0) return { label: `${days}d ${hours}h`, expired: false, soon };
  if (hours > 0) return { label: `${hours}h ${minutes}m`, expired: false, soon };
  return { label: `${minutes}m`, expired: false, soon };
}

function summarizeLimits(limits: LiveMandateLimits | undefined): string {
  if (!limits) return "";
  const parts: string[] = [];
  if (limits.max_order_notional_usd != null) parts.push(`≤${formatUsd(limits.max_order_notional_usd)}/order`);
  if (limits.max_trades_per_day != null) parts.push(`${limits.max_trades_per_day}/day`);
  if (limits.max_leverage != null) parts.push(limits.max_leverage <= 1 ? "no leverage" : `${limits.max_leverage}×`);
  return parts.join(" · ");
}

function fallbackAuthorizeInstruction(): string {
  return i18n.t("runnerStatus.fallbackInstruction");
}

function isSdkBroker(auth: LiveBrokerAuthStatus): boolean {
  return auth.transport === "broker_sdk";
}

function isOAuthLiveBroker(auth: LiveBrokerAuthStatus): boolean {
  return auth.is_live_broker === true && !isSdkBroker(auth);
}

function isSdkConnectionReady(auth: LiveBrokerAuthStatus): boolean {
  return auth.connection_state === "connected" || auth.connection_state === "ready";
}

function isConnectorOperational(auth: LiveBrokerAuthStatus): boolean {
  if (auth.oauth_token_present) return true;
  if (isSdkBroker(auth)) return isSdkConnectionReady(auth);
  return false;
}

function sdkDiagnosticMessage(auth: LiveBrokerAuthStatus): string {
  switch (auth.error_code) {
    case "credentials_missing":
    case "credentials_partial":
      return i18n.t("runnerStatus.sdkCredentialsRequired");
    case "credentials_conflict":
      return i18n.t("runtime.diagnosticCredentialsConflict");
    case "sdk_missing":
      return i18n.t("runtime.diagnosticSdkMissing");
    case "authentication_failed":
      return i18n.t("runtime.diagnosticAuthenticationFailed");
    case "network_unreachable":
      return i18n.t("runtime.diagnosticNetworkUnreachable");
    default:
      return auth.error?.trim() || i18n.t("runnerStatus.sdkConnectionError");
  }
}

function BrokerRow({
  broker,
  halted,
  onRefresh,
}: {
  broker: LiveBrokerStatus;
  halted: boolean;
  onRefresh: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [authorizeHint, setAuthorizeHint] = useState<LiveAuthorizeResponse | null>(null);
  const [authorizeFailed, setAuthorizeFailed] = useState(false);
  const auth = broker.auth;
  const brokerKey = auth.broker;
  const oauthAuthorized = auth.oauth_token_present;
  const sdkReady = isSdkBroker(auth) && isSdkConnectionReady(auth);
  const operational = isConnectorOperational(auth);
  const showOAuthOnRamp = isOAuthLiveBroker(auth) && !oauthAuthorized;
  const runnerAlive = broker.runner?.alive ?? false;
  const mandate = broker.mandate ?? null;
  const countdown = formatCountdown(mandate?.expires_at);
  const authorizeInstruction = authorizeHint?.instruction
    ?? (authorizeFailed ? fallbackAuthorizeInstruction() : i18n.t("runnerStatus.loadingInstructions"));
  const authorizeNote = i18n.t("runnerStatus.authorizeNote");

  useEffect(() => {
    let cancelled = false;
    setAuthorizeHint(null);
    setAuthorizeFailed(false);
    if (!showOAuthOnRamp || !brokerKey) return () => { cancelled = true; };

    api.authorizeLive(brokerKey)
      .then((response) => {
        if (!cancelled) setAuthorizeHint(response);
      })
      .catch(() => {
        if (!cancelled) setAuthorizeFailed(true);
      });

    return () => { cancelled = true; };
  }, [brokerKey, showOAuthOnRamp]);

  const toggleRunner = useCallback(async () => {
    if (busy) return;
    setBusy(true);
    try {
      if (runnerAlive) {
        await api.stopLiveRunner(brokerKey);
        toast.success(i18n.t("runnerStatus.runnerStoppedFor", { broker: brokerKey }));
      } else {
        await api.startLiveRunner(brokerKey);
        toast.success(i18n.t("runnerStatus.runnerStartedFor", { broker: brokerKey }));
      }
      onRefresh();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : i18n.t("runnerStatus.runnerControlFailed"));
    } finally {
      setBusy(false);
    }
  }, [brokerKey, busy, runnerAlive, onRefresh]);

  return (
    <div className="grid gap-2 rounded-lg border bg-muted/20 p-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5">
          <span className="truncate text-xs font-semibold capitalize text-foreground">{brokerKey}</span>
          {oauthAuthorized ? (
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-600 dark:text-emerald-400">
              <ShieldCheck className="h-2.5 w-2.5" />
              {i18n.t("runnerStatus.authorized")}
            </span>
          ) : sdkReady ? (
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-600 dark:text-emerald-400">
              <CircleDot className="h-2.5 w-2.5" />
              {i18n.t("runnerStatus.sdkConnected")}
            </span>
          ) : (
            <span className="inline-flex items-center gap-1 rounded-full bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">
              <CircleSlash className="h-2.5 w-2.5" />
              {i18n.t("runnerStatus.notConnected")}
            </span>
          )}
        </div>
      </div>

      {/* OAuth on-ramp for mandate live brokers only — SDK key brokers use file/env credentials. */}
      {showOAuthOnRamp ? (
        <div className="grid gap-1.5 rounded-md border border-dashed border-primary/30 bg-primary/5 p-2">
          <div className="flex items-center gap-1.5 text-[11px] font-medium text-primary">
            <PlugZap className="h-3 w-3 shrink-0" />
            {i18n.t("runnerStatus.connectProfile")}
          </div>
          <p className="text-[10px] leading-relaxed text-muted-foreground">
            {authorizeInstruction}
          </p>
          {authorizeNote && (
            <p className="text-[10px] leading-relaxed text-muted-foreground">
              {authorizeNote}
            </p>
          )}
        </div>
      ) : isSdkBroker(auth) && !operational ? (
        <div className="grid gap-1.5 rounded-md border border-dashed border-border/60 bg-muted/30 p-2">
          <p className="text-[10px] leading-relaxed text-muted-foreground">
            {sdkDiagnosticMessage(auth)}
          </p>
        </div>
      ) : operational ? (
        <>
          {sdkReady && auth.readonly === true ? (
            <p className="text-[10px] leading-relaxed text-muted-foreground">
              {i18n.t("runnerStatus.sdkReadOnlyNote")}
            </p>
          ) : null}
          <div className="grid grid-cols-2 gap-2">
            <div className="rounded-md border bg-background/60 p-2">
              <div className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                <CircleDot className={["h-2.5 w-2.5", runnerAlive ? "text-emerald-500" : "text-muted-foreground"].join(" ")} />
                {i18n.t("runnerStatus.runner")}
              </div>
              <div className={["mt-0.5 text-xs font-semibold", runnerAlive ? "text-emerald-600 dark:text-emerald-400" : "text-muted-foreground"].join(" ")}>
                {runnerAlive ? i18n.t("runnerStatus.runnerRunning") : i18n.t("runnerStatus.runnerStopped")}
              </div>
            </div>
            <div className="rounded-md border bg-background/60 p-2">
              <div className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                <Activity className="h-2.5 w-2.5" />
                {i18n.t("runnerStatus.lastTick")}
              </div>
              <div className="mt-0.5 text-xs font-medium text-foreground">
                {formatRelative(broker.runner?.last_tick)}
              </div>
            </div>
          </div>

          {mandate ? (
            <div className="rounded-md border bg-background/60 p-2">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                  <ShieldCheck className="h-2.5 w-2.5" />
                  {i18n.t("runnerStatus.activeMandate")}
                </div>
                {mandate.expires_at && (
                  <span
                    className={[
                      "inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px] font-medium",
                      countdown.expired
                        ? "bg-destructive/10 text-destructive"
                        : countdown.soon
                          ? "bg-amber-500/10 text-amber-600 dark:text-amber-400"
                          : "bg-muted text-muted-foreground",
                    ].join(" ")}
                    title={i18n.t("runnerStatus.expiresAt", { time: new Date(mandate.expires_at).toLocaleString() })}
                  >
                    <Clock className="h-2.5 w-2.5" />
                    {countdown.expired ? i18n.t("runnerStatus.expired") : i18n.t("runnerStatus.expiresIn", { time: countdown.label })}
                  </span>
                )}
              </div>
              <div className="mt-0.5 font-mono text-[11px] text-foreground">
                {summarizeLimits(mandate.limits) || i18n.t("runnerStatus.limitsUnavailable")}
              </div>
            </div>
          ) : (
            <div className="rounded-md border border-dashed bg-background/40 p-2 text-[10px] text-muted-foreground">
              {i18n.t("runnerStatus.noActiveMandate")}
            </div>
          )}

          <div className="flex items-center justify-between gap-2">
            {halted ? (
              <span className="inline-flex items-center gap-1 text-[10px] font-medium text-destructive">
                <OctagonX className="h-3 w-3" />
                {i18n.t("runnerStatus.haltedControlsDisabled")}
              </span>
            ) : (
              <span className="text-[10px] text-muted-foreground">
                {runnerAlive ? i18n.t("runnerStatus.runtimeActive") : i18n.t("runnerStatus.idle")}
              </span>
            )}
            <button
              type="button"
              onClick={toggleRunner}
              disabled={busy || (!runnerAlive && (halted || !mandate || countdown.expired || !!broker.decision_budget?.error))}
              className={[
                "inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors disabled:opacity-40",
                runnerAlive
                  ? "border-destructive/40 text-destructive hover:bg-destructive/10"
                  : "border-primary/40 text-primary hover:bg-primary/10",
              ].join(" ")}
              title={runnerAlive ? i18n.t("runnerStatus.stopRunnerTitle") : i18n.t("runnerStatus.startRunnerTitle")}
            >
              {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Power className="h-3 w-3" />}
              {runnerAlive ? i18n.t("runnerStatus.stopRunner") : i18n.t("runnerStatus.startRunner")}
            </button>
          </div>
        </>
      ) : null}
      {isOAuthLiveBroker(auth) && <RunnerBudgetControls broker={brokerKey} budget={broker.decision_budget} running={runnerAlive} onRefresh={onRefresh} />}
    </div>
  );
}

/**
 * Persistent live-runtime status panel (SPEC §7.5 + audit C2).
 *
 * Renders the shared `GET /live/status` snapshot (polled once by Agent.tsx and passed
 * in as `status`, so the kill switch and this panel share a single poller). Per authorized
 * profile: runner running state, last heartbeat tick, the active mandate's limits, and an
 * expiry countdown. `onRefresh` asks the parent to re-poll after a runner start/stop. Unauthorized
 * profiles get a connector on-ramp so a web user can discover how to enable connector
 * runtime execution. Runner start/stop are privileged surface fetches (`api.startLiveRunner` /
 * `api.stopLiveRunner`), never chat messages. Collapses to a compact toggle.
 */
export function isVisibleRuntimeConnector(broker: LiveBrokerStatus): boolean {
  const auth = broker.auth;
  if (broker.runner?.alive || broker.halted || broker.mandate || auth.oauth_token_present || auth.configured === true) return true;
  return auth.connection_state === "connected" || auth.connection_state === "ready";
}

export const RunnerStatus = memo(function RunnerStatus({ status, halted, onRefresh, idle, controls }: Props) {
  const [open, setOpen] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => {
      if (!panel.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      panel.current?.querySelector("button")?.focus();
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);
  const [, setVisibilityRefresh] = useState(0);
  const visibleBrokers = status?.brokers.filter(isVisibleRuntimeConnector) ?? [];

  useEffect(() => {
    const refreshOnTabRestore = () => {
      if (document.visibilityState !== "visible") return;
      setVisibilityRefresh(Date.now());
      onRefresh();
    };
    document.addEventListener("visibilitychange", refreshOnTabRestore);
    return () => document.removeEventListener("visibilitychange", refreshOnTabRestore);
  }, [onRefresh]);

  if (!status || visibleBrokers.length === 0) return idle ? null : controls ?? null;

  const isHalted = halted ?? status.global_halted;
  const anyRunning = visibleBrokers.some((b) => b.runner?.alive);
  const authorizedCount = visibleBrokers.filter(
    (b) => b.auth.oauth_token_present || b.auth.connection_state === "connected"
  ).length;

  return (
    <div ref={panel} data-runner-status data-idle-connector={idle || undefined} className={idle ? "shrink-0" : "flex flex-wrap items-center gap-2"}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        title={i18n.t("runnerStatus.connectorRuntime")}
        className={idle ? "flex size-9 items-center justify-center rounded-full text-muted-foreground hover:bg-muted hover:text-foreground aria-expanded:bg-muted" : "inline-flex max-w-full items-center gap-1.5 justify-self-start rounded-lg bg-primary/10 px-2.5 py-1 text-left text-xs font-medium text-primary transition-colors hover:bg-primary/15"}
        aria-label={[i18n.t("runnerStatus.connectorRuntime"), isHalted ? i18n.t("runnerStatus.halted") : anyRunning ? i18n.t("runnerStatus.running") : ""].filter(Boolean).join(" · ")}
        aria-expanded={open}
      >
        {idle ? <Activity className="size-4" /> : <>
          <Activity className="h-3 w-3 shrink-0" />
          <span className="shrink-0">{i18n.t("runnerStatus.connectorRuntime")}</span>
          <span className="truncate text-muted-foreground">
            {authorizedCount > 0 ? i18n.t("runnerStatus.connected", { count: authorizedCount }) : i18n.t("runnerStatus.noConnector")}
          </span>
          {anyRunning && !isHalted && (
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-600 dark:text-emerald-400">
              <CircleDot className="h-2.5 w-2.5" />
              {i18n.t("runnerStatus.running")}
            </span>
          )}
          {isHalted && !controls && (
            <span className="inline-flex items-center gap-1 rounded-full bg-destructive/10 px-1.5 py-0.5 text-[10px] font-medium text-destructive">
              <OctagonX className="h-2.5 w-2.5" />
              {i18n.t("runnerStatus.halted")}
            </span>
          )}
          <ChevronDown className={["h-3 w-3 shrink-0 transition-transform", open ? "rotate-180" : ""].join(" ")} aria-hidden="true" />
        </>}
      </button>
      {!idle && controls}

      {open && (
        <div
          role="region"
          aria-label={i18n.t("runnerStatus.configuredProfiles")}
          className={`grid gap-2 overflow-y-auto overscroll-contain rounded-xl border bg-card p-3 shadow-lg ${idle ? "absolute inset-x-0 bottom-full z-40 mb-2 max-h-[38dvh]" : "w-full max-h-[min(70vh,36rem)]"}`}
        >
          {idle && <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium">{i18n.t("runnerStatus.connectorRuntime")}</span>
            {controls}
          </div>}
          {visibleBrokers.map((broker) => (
            <BrokerRow key={broker.auth.broker} broker={broker} halted={isHalted || broker.halted} onRefresh={onRefresh} />
          ))}
        </div>
      )}
    </div>
  );
});
