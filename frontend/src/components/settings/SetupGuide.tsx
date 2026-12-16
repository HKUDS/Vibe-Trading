import { useEffect, useId, useState, type MouseEvent } from "react";
import { AlertCircle, ArrowUpRight, RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";
import { isAuthRequiredError, request } from "@/lib/api";

type Capability = "model" | "data" | "broker" | "notifications";
type Check = {
  capability: Capability;
  state: "configured" | "verified" | "unavailable" | "optional" | "missing" | "incomplete" | "dependency";
  reason_code?: string;
  checked_at: number;
  action: Capability;
};
const actions = {
  model_required: "model", provider_unknown: "model", credentials_required: "credentials",
  login_not_checked: "credentials", invalid_market_order: "order", portfolio_reads_unavailable: "reads",
  select_account: "account", target_not_ready: "target", mail_credentials_or_consent_required: "mail",
  channel_token_required: "channel", channel_credentials_required: "channel",
  sender_errors: "sender", sender_not_observed: "sender", test_required: "test", check_failed: "retry",
} as const;

function nextAction(reason?: string) {
  if (reason && Object.prototype.hasOwnProperty.call(actions, reason)) {
    return actions[reason as keyof typeof actions];
  }
}

const links = {model: "#model", data: "#data", broker: "/portfolio#connections", notifications: "#notifications"};
const needsAttention = (row: Check) => ["missing", "incomplete", "dependency", "unavailable"].includes(row.state);
const focusClass = "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-background";

function focusDestination(event: MouseEvent<HTMLAnchorElement>) {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const href = event.currentTarget.getAttribute("href");
  if (!href?.startsWith("#")) return;
  const target = document.getElementById(href.slice(1));
  if (!target) return;
  // The native fragment still handles scrolling and history. Make its section
  // focusable so keyboard navigation continues at the destination, not here.
  target.tabIndex = -1;
  target.focus({ preventScroll: true });
}

export function SetupGuide({ revision }: {revision: number}) {
  const { t } = useTranslation();
  const titleId = useId();
  const [checks, setChecks] = useState<Check[]>([]);
  const [retry, setRetry] = useState(0);
  const [state, setState] = useState<"loading" | "error" | "ready">("loading");
  const [authRequired, setAuthRequired] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setState("loading");
    request<{ checks: Check[] }>("/api/setup/status", { signal: controller.signal })
      .then((value) => {
        if (controller.signal.aborted) return;
        if (!value.checks.length) throw new Error("No setup checks returned");
        setChecks(value.checks);
        setAuthRequired(false);
        setState("ready");
      }).catch(error => {
        if (controller.signal.aborted) return;
        if (isAuthRequiredError(error)) {
          setChecks([]);
          setAuthRequired(true);
        }
        setState("error");
      });
    return () => controller.abort();
  }, [retry, revision]);

  const next = checks.find(row => row.capability === "model" && needsAttention(row))
    ?? checks.find(needsAttention);
  const remaining = checks.filter(row => row !== next);
  const groups = [
    { key: "attention", rows: remaining.filter(needsAttention) },
    { key: "optional", rows: remaining.filter(row => row.state === "optional") },
    { key: "available", rows: remaining.filter(row => row.state === "configured" || row.state === "verified") },
  ] as const;

  function checkRow(row: Check, featured = false) {
    const action = nextAction(row.reason_code);
    const isRequired = row.capability === "model";
    const isIssue = needsAttention(row);
    const ActionIcon = row.reason_code === "check_failed" ? RefreshCw : ArrowUpRight;
    const content = <>
      {isIssue && <AlertCircle aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-primary" />}
      <span className="min-w-0 flex-1 break-words">
        <span className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <span className="font-medium">{t(`setup.${row.capability}`)}</span>{" "}
          {isRequired && <span className="text-xs text-muted-foreground">{t("setup.required")}</span>}
        </span>{" "}
        <span className="mt-1 block text-xs leading-relaxed text-muted-foreground">{t(`setup.${row.state}`)}</span>{" "}
        {action && <span className={`mt-1 block text-sm leading-relaxed ${featured ? "font-medium text-primary" : "text-muted-foreground"}`}>
          {t(`setup.next.${action}`)}
        </span>}
      </span>
      <ActionIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-muted-foreground rtl:-scale-x-100" />
    </>;
    const className = `group flex min-h-11 w-full items-start gap-3 rounded-md p-3 text-start text-sm transition-colors hover:bg-muted/60 ${focusClass}`;
    return row.reason_code === "check_failed"
      ? <button type="button" onClick={() => setRetry(n => n + 1)} disabled={state === "loading"}
          className={`${className} disabled:cursor-wait disabled:opacity-60`}>{content}</button>
      : <a href={links[row.action]} onClick={focusDestination} className={className}>{content}</a>;
  }

  return <section id="setup" aria-labelledby={titleId} aria-busy={state === "loading"} className="scroll-mt-6 border-y py-4">
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
      <h2 id={titleId} className="font-semibold">{t("setup.title")}</h2>
      <button type="button" onClick={() => setRetry(n => n + 1)} disabled={state === "loading"}
        className={`inline-flex min-h-10 items-center gap-2 rounded-md px-2 text-xs font-medium text-primary hover:bg-muted/60 disabled:cursor-wait disabled:opacity-60 ${focusClass}`}>
        <RefreshCw aria-hidden="true" className={`size-3.5 ${state === "loading" ? "motion-safe:animate-spin" : ""}`} />{t("setup.check")}
      </button>
    </div>
    <p className="mb-3 mt-1 max-w-3xl text-sm leading-relaxed text-muted-foreground">{t("setup.overview")}</p>
    <p className="sr-only" role="status">{state === "loading" ? t("settings.loading") : ""}</p>
    {state === "error" && <p role="alert" className="mb-3 text-sm text-destructive">
      {t(authRequired ? "agent.authRequired" : checks.length ? "setup.refreshError" : "setup.loadError")}
    </p>}
    {checks.length ? <div className="space-y-4">
      {next && <div className="rounded-lg border border-primary/25 bg-primary/5 p-1">
        <h3 className="px-3 pt-2 text-xs font-medium text-primary">{t("setup.nextStep")}</h3>
        {checkRow(next, true)}
      </div>}
      {groups.filter(group => group.rows.length).map(group => <div key={group.key}>
        <h3 className="mb-1 px-3 text-xs font-medium text-muted-foreground">{t(`setup.${group.key}`)}</h3>
        <ul className="grid gap-x-4 sm:grid-cols-2">
          {group.rows.map(row => <li key={row.capability}>{checkRow(row)}</li>)}
        </ul>
      </div>)}
    </div> : state === "loading" && <p aria-hidden="true" className="py-3 text-sm text-muted-foreground">{t("settings.loading")}</p>}
  </section>;
}
