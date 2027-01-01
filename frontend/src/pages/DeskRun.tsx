import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";
import { useTranslation } from "react-i18next";
import { DeskDashboard } from "@/components/chat/DeskDashboard";
import { DeskReport } from "@/components/desk/DeskReport";
import { leadStatusKeys, RequiredProgress } from "@/components/desk/DeskLeadCard";
import type { DeskDebate, DeskKind, DeskLeadRun, DeskStepLabel } from "@/components/desk/types";
import { deskButton, deskDefinitionIdClass, deskErrorKey, deskPage, deskTemplateCopy, type DeskErrorKey } from "@/components/desk/ui";
import { deskDisplayName, deskRoleName } from "@/components/desk/labels";
import { useDeskOperation } from "@/components/desk/useDeskOperation";
import { deskDefinitionRef, useDeskDisplayName } from "@/components/desk/useDeskDisplayNames";
import { api } from "@/lib/api";
import { STATUS_TRANSLATION_KEYS } from "@/lib/deskRunI18n";
import { buildDeskStatusFromRunDetail, mergeDeskRunRoster } from "@/lib/deskRunStatus";
import type { DeskRunStatus } from "@/types/agent";

const terminalRetryDelays = [500, 1000, 2000, 4000, 8000];
const streamReconnectDelay = 1800;

function isActive(status: DeskRunStatus) {
  return status.status === "pending" || status.status === "running";
}

const stepKindLabels = {
  collect: "desk.collect",
  role: "desk.stepKinds.role",
  debate: "desk.stepKinds.debate",
  review: "desk.stepKinds.review",
  chair: "desk.stepKinds.chair",
  report: "desk.report",
} as const satisfies Record<DeskKind, string>;

function Run({ id, version }: { id: string; version?: string }) {
  const { t, i18n } = useTranslation();
  const { key: locationKey } = useLocation();
  const startOperation = useDeskOperation(id);
  const navigate = useNavigate();
  const [retrying, setRetrying] = useState(false);
  const [capabilities, setCapabilities] = useState({ resume: true, retry: true });
  const [retryError, setRetryError] = useState<DeskErrorKey>();
  const [status, setStatus] = useState<DeskRunStatus>();
  const [lead, setLead] = useState<DeskLeadRun>();
  const definitionId = status?.definition_id ?? status?.preset;
  const currentName = useDeskDisplayName(status?.revision === undefined ? definitionId : undefined);
  const displayName = lead?.title ?? (status && deskDisplayName(status)) ?? currentName;
  const [steps, setSteps] = useState<Record<string, DeskStepLabel>>();
  const [debates, setDebates] = useState<DeskDebate[]>([]);
  const [error, setError] = useState<DeskErrorKey | "desk.notDesk" | "desk.awaitingTerminal" | "reports.loadError">();
  const [debateError, setDebateError] = useState<DeskErrorKey>();
  const [cancelError, setCancelError] = useState<DeskErrorKey>();
  const [cancelling, setCancelling] = useState(false);
  const reload = useRef<() => void>(null);
  const encodedId = encodeURIComponent(id);

  useLayoutEffect(() => { setCancelling(false); }, [locationKey]);

  useEffect(() => {
    let active = true;
    let reading = false;
    let queued = false;
    let done = false;
    let terminal = false;
    let connecting = false;
    let highWater = 0;
    let terminalRetries = 0;
    let stream: EventSource | undefined;
    let reconnectTimer: ReturnType<typeof setTimeout> | undefined;
    let detailTimer: ReturnType<typeof setTimeout> | undefined;

    function closeStream() {
      stream?.close();
      stream = undefined;
      clearTimeout(reconnectTimer);
      reconnectTimer = undefined;
    }

    function requestDetails() {
      if (!active) return;
      clearTimeout(detailTimer);
      if (reading) queued = true;
      else void loadDetails();
    }

    async function loadDebates() {
      try {
        const data = await api.desk.debates(id);
        if (active) setDebates(data);
      } catch (error) {
        if (active) setDebateError(deskErrorKey(error));
      }
    }

    async function loadDetails() {
      reading = true;
      try {
        // A catalog link may only show the Markdown that the user selected.
        const published = version === undefined ? undefined : await api.desk.published(id, version);
        if (!active) return;
        const run = await api.getDeskRun(encodedId);
        if (!active) return;
        if (run.kind !== "desk") {
          terminal = true;
          closeStream();
          setError("desk.notDesk");
          return;
        }
        setCapabilities({ resume: run.can_resume !== false, retry: run.can_retry !== false });
        const leadRun = run.lead as DeskLeadRun | undefined;
        const next = buildDeskStatusFromRunDetail(run, id);
        if (version !== undefined && (!next || isActive(next) ||
            !published || published !== (leadRun ? leadRun.report_markdown : next.finalReport))) {
          setError("reports.loadError");
          return;
        }
        setLead(leadRun);
        if (!next) return;
        terminal = next.status === "completed" || next.status === "failed" || next.status === "cancelled";
        setStatus(mergeDeskRunRoster(next, run));
        setSteps(run.desk_steps as Record<string, DeskStepLabel> | undefined);
        setError(done && !terminal ? "desk.awaitingTerminal" : undefined);
        if (terminal) {
          closeStream();
          if (!leadRun && next.finalReport) void loadDebates();
        } else if (isActive(next) && !stream && !connecting && !reconnectTimer && !done) {
          void connect();
        }
      } catch (error) {
        if (active) setError(version === undefined ? deskErrorKey(error) : "reports.loadError");
      } finally {
        reading = false;
        if (active && !terminal && queued) {
          // Events during a read request at most one trailing snapshot.
          queued = false;
          requestDetails();
        } else if (active && done && !terminal && terminalRetries < terminalRetryDelays.length) {
          detailTimer = setTimeout(requestDetails, terminalRetryDelays[terminalRetries++]);
        }
      }
    }

    function scheduleReconnect() {
      closeStream();
      reconnectTimer = setTimeout(() => {
        reconnectTimer = undefined;
        void connect();
        requestDetails();
      }, streamReconnectDelay);
    }

    async function connect() {
      connecting = true;
      try {
        const url = await api.deskSseUrl(encodedId, highWater);
        if (!active || done || terminal) return;
        const source = new EventSource(url);
        stream = source;
        function progress(event: MessageEvent) {
          const index = Number(event.lastEventId);
          if (source !== stream || !Number.isSafeInteger(index) || index <= highWater) return;
          highWater = index;
          requestDetails();
        }
        for (const event of [
          "run_started", "task_started", "task_completed", "task_failed", "task_cancelled",
          "desk.started", "desk.step.started", "desk.step.finished", "desk.subagent.usage", "desk.finished",
          "desk.workflow.changed", "desk.report.author",
        ]) {
          source.addEventListener(event, progress);
        }
        source.addEventListener("done", () => {
          if (source !== stream) return;
          done = true;
          closeStream();
          requestDetails();
        });
        source.onerror = () => {
          if (source === stream) scheduleReconnect();
        };
      } catch {
        if (active && !terminal && !done) scheduleReconnect();
      } finally {
        connecting = false;
      }
    }

    reload.current = requestDetails;
    requestDetails();
    return () => {
      active = false;
      closeStream();
      clearTimeout(detailTimer);
      reload.current = null;
    };
  }, [encodedId, id, version]);

  async function cancel() {
    const isCurrent = startOperation();
    setCancelling(true);
    setCancelError(undefined);
    try {
      await api.cancelDeskRun(encodedId);
      if (isCurrent()) reload.current?.();
    } catch (error) {
      if (isCurrent()) {
        setCancelError(deskErrorKey(error));
        setCancelling(false);
      }
    }
  }

  async function retry(resume: boolean) {
    const isCurrent = startOperation();
    setRetrying(true);
    setRetryError(undefined);
    try {
      const next = await api.retryDeskRun(encodedId, resume);
      if (isCurrent()) void navigate(`/desk/runs/${encodeURIComponent(next.id)}`);
    } catch (error) {
      if (isCurrent()) setRetryError(deskErrorKey(error));
    } finally {
      if (isCurrent()) setRetrying(false);
    }
  }

  const stepLabels = new Map(status?.agents.flatMap((agent) => {
    const step = steps && Object.prototype.hasOwnProperty.call(steps, agent.agentId) ? steps[agent.agentId] : undefined;
    const roleName = step ? deskRoleName(step, t, i18n.language) : undefined;
    const label = roleName ?? (step ? t(stepKindLabels[step.kind]) : agent.role);
    return label ? [[agent.agentId, label] as const] : [];
  }));
  for (const task of lead?.subtasks ?? []) {
    if (task.role_id?.startsWith("builtin/")) {
      const role = deskRoleName({}, t, i18n.language, task.role_id.slice("builtin/".length));
      if (role) stepLabels.set(task.step_id, role);
    }
  }
  const report = lead ? lead.report_markdown : status?.finalReport;
  const format = new Intl.NumberFormat(i18n.resolvedLanguage);
  const seconds = new Intl.NumberFormat(i18n.resolvedLanguage, {
    style: "unit", unit: "second", maximumFractionDigits: 1,
  });

  return <div className={deskPage}>
    <header className="space-y-2 border-b pb-4">
      <Link to={version === undefined ? "/desk" : "/reports"} className="text-sm text-primary underline underline-offset-4">
        {t(version === undefined ? "desk.back" : "reports.title")}
      </Link>
      <h1 className="break-words text-2xl font-semibold tracking-tight">
        {displayName ? <bdi>{displayName}</bdi> : t("desk.runTitle")}
      </h1>
      {definitionId && (displayName ? <bdi className={deskDefinitionIdClass+" sr-only"}>{deskDefinitionRef(definitionId)}</bdi>
        : <p className="break-words text-sm text-muted-foreground">
          <bdi>{deskTemplateCopy(definitionId, t)?.title ?? definitionId}</bdi>
        </p>)}
    </header>
    {!status && !error && <p role="status">{t("desk.loading")}</p>}
    {error && <div className="flex flex-wrap items-center gap-3">
      <p role="alert" className="text-sm text-destructive">{t(error)}</p>
      <button type="button" className={deskButton} onClick={() => reload.current?.()}>{t("desk.retry")}</button>
    </div>}
    {status && <section className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">{t("desk.progress")}</h2>
        <span className="text-sm text-muted-foreground" role="status">
          {lead?.status === "running" && lead.required_progress && lead.required_progress.total > 0 &&
           lead.required_progress.completed === lead.required_progress.total
            ? t("desk.waitingReport")
            : t(lead ? leadStatusKeys[lead.status] : STATUS_TRANSLATION_KEYS[status.status])}
        </span>
        {isActive(status) && <button type="button" className={deskButton} onClick={cancel} disabled={cancelling}>{t("desk.cancel")}</button>}
      </div>
      {!isActive(status) && (["failed", "cancelled"].includes(status.status) || lead?.status === "partial" || status.reportIsPartial) &&
        <div className="space-y-2">
          {capabilities.resume && <p className="text-sm text-muted-foreground">{t("desk.resumeHint")}</p>}
          <div className="flex flex-wrap gap-2">
            {capabilities.resume && <button type="button" className={deskButton} disabled={retrying} onClick={() => void retry(true)}>{t("desk.resumeRun")}</button>}
            {capabilities.retry && <button type="button" className={deskButton} disabled={retrying} onClick={() => void retry(false)}>{t("desk.restartRun")}</button>}
          </div>
        </div>}
      {retryError && <p className="text-sm text-destructive" role="alert">{t(retryError)}</p>}
      {cancelError && <p className="text-sm text-destructive" role="alert">{t(cancelError)}</p>}
      {lead ? <>
        <div className="space-y-2 text-sm">
          <div className="flex flex-wrap gap-x-5 gap-y-1 tabular-nums">
            <span>{t("desk.attempts")} · {format.format(lead.subtasks.length)}</span>
            <span>{t("desk.evidence")} · {format.format(lead.evidence_ids.length)}</span>
          </div>
          <RequiredProgress progress={lead.required_progress} />
          {!!lead.missing_steps?.length && <details open={lead.status !== "running" && lead.status !== "pending"}>
            <summary className="cursor-pointer py-1">{t("desk.outstanding")} ({lead.missing_steps.length})</summary>
            <ul className="flex flex-wrap gap-2">
              {lead.missing_steps.map(id => <li key={id} className="break-all rounded border px-2 py-1">
                <bdi>{stepLabels.get(id) ?? id}</bdi>
              </li>)}
            </ul>
          </details>}
        </div>
        <details className="space-y-2 text-sm">
          <summary className="cursor-pointer text-muted-foreground">{t("desk.runDetails")}</summary>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-3 border-y py-3 text-sm md:grid-cols-4">
          {([
            ["desk.leadTotalTokens", lead.usage.tokens_used],
            ["desk.leadTokenLimit", lead.usage.token_budget],
            ["desk.leadRequests", lead.usage.requests],
            ["desk.leadUnknownUsage", lead.usage.unavailable_requests],
          ] as const).map(([label, value]) => <div key={label} className="min-w-0">
            <dt className="break-words text-muted-foreground">{t(label)}</dt>
            <dd className="font-medium tabular-nums"><bdi>{value == null ? "—" : format.format(value)}</bdi></dd>
          </div>)}
        </dl>
        {lead.deliver_by && <p className="text-sm">{t("desk.author")} · <bdi>{stepLabels.get(lead.deliver_by) ?? lead.deliver_by}</bdi></p>}
        {!!lead.workflow_changes?.length && <details className="rounded-lg border p-3 text-sm">
          <summary className="cursor-pointer font-medium">{t("desk.changes")} ({lead.workflow_changes.length})</summary>
          <ol className="mt-2 space-y-2 break-words">
            {lead.workflow_changes.map((change, i) => <li key={i}>
              <bdi>{change.caller}</bdi> · {t(`desk.${change.action}`)} · <bdi>{change.consulted || change.role}</bdi>
              <span dir="ltr" className="ms-2 text-muted-foreground">
                {change.after.length > 0 && change.after.join(", ") + " → "}{change.step_id}
              </span>
            </li>)}
          </ol>
        </details>}
        {lead.subtasks.length > 0 && <div className="overflow-x-auto rounded-lg border">
          <table className="w-full text-start text-sm">
            <thead className="border-b bg-muted/40 text-muted-foreground">
              <tr>
                <th scope="col" className="px-3 py-2 text-start">{t("desk.step")}</th>
                <th scope="col" className="px-3 py-2 text-start">{t("desk.leadStatus")}</th>
                <th scope="col" className="px-3 py-2 text-end">{t("desk.leadTokens")}</th>
                <th scope="col" className="px-3 py-2 text-end">{t("desk.leadElapsed")}</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {lead.subtasks.map((task) => <tr key={task.attempt_id}>
                <th scope="row" className="break-words px-3 py-2 text-start font-medium"><bdi>{stepLabels.get(task.step_id) ?? task.step_id}</bdi></th>
                <td className="px-3 py-2">{t(leadStatusKeys[task.status])}</td>
                <td className="px-3 py-2 text-end tabular-nums">{task.tokens_used == null ? "—" : format.format(task.tokens_used)}</td>
                <td className="px-3 py-2 text-end tabular-nums">{task.elapsed_seconds == null ? "—" : seconds.format(task.elapsed_seconds)}</td>
              </tr>)}
            </tbody>
          </table>
        </div>}
        </details>
        {lead.unverified_count > 0 && <p className="text-sm font-medium">
          {t("desk.leadUnverified", { count: lead.unverified_count })}
        </p>}
        {lead.error && <p className="break-words text-sm text-muted-foreground" dir="auto">{lead.error}</p>}
      </> : <DeskDashboard agents={status.agents} isActive={isActive(status)}
        identityColumn={t("desk.step")} stepLabels={stepLabels} />}
      {!isActive(status) && !report && <p className="text-sm text-muted-foreground">{t("desk.noReport")}</p>}
    </section>}
    {report && <DeskReport runId={id} version={version} markdown={report}
      partial={status?.reportIsPartial || lead?.status === "partial"}
      debates={debates} debateError={debateError} leadEvidence={lead?.evidence_ids} />}
  </div>;
}

export function DeskRun() {
  const { runId = "" } = useParams();
  const version = new URLSearchParams(useLocation().search).get("version") ?? undefined;
  return <Run key={JSON.stringify([runId, version])} id={runId} version={version} />;
}
