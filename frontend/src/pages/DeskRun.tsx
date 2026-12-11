import { useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { useTranslation } from "react-i18next";
import { SwarmDashboard } from "@/components/chat/SwarmDashboard";
import { DeskReport } from "@/components/desk/DeskReport";
import type { DeskDebate, DeskKind, DeskStepLabel } from "@/components/desk/types";
import { deskButton, deskPage, deskTemplateCopy } from "@/components/desk/ui";
import { api } from "@/lib/api";
import { STATUS_TRANSLATION_KEYS } from "@/lib/swarmI18n";
import { buildSwarmStatusFromRunDetail, mergeSwarmRunRoster } from "@/lib/swarmStatus";
import type { SwarmRunStatus } from "@/types/agent";

function isActive(status: SwarmRunStatus) {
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

function Run({ id }: { id: string }) {
  const { t, i18n } = useTranslation();
  const [status, setStatus] = useState<SwarmRunStatus>();
  const [steps, setSteps] = useState<Record<string, DeskStepLabel>>();
  const [debates, setDebates] = useState<DeskDebate[]>([]);
  const [error, setError] = useState("");
  const [debateError, setDebateError] = useState("");
  const [cancelError, setCancelError] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const encodedId = encodeURIComponent(id);
  const running = status !== undefined && isActive(status);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const run = await api.getSwarmRun(encodedId);
        if (!active) return;
        if (run.kind !== "desk") {
          setError(t("desk.notDesk"));
          return;
        }
        const next = buildSwarmStatusFromRunDetail(run, id);
        if (!next) return;
        setError("");
        setStatus(mergeSwarmRunRoster(next, run));
        setSteps(run.desk_steps as Record<string, DeskStepLabel> | undefined);
        if (!isActive(next) && next.finalReport) {
          try {
            const data = await api.desk.debates(id);
            if (active) {
              setDebates(data);
              setDebateError("");
            }
          } catch (error) {
            if (active) setDebateError((error as Error).message);
          }
        }
      } catch (error) {
        if (active) setError((error as Error).message);
      }
    }
    void load();
    return () => { active = false; };
  }, [encodedId, id, refresh, t]);

  useEffect(() => {
    if (!running) return;
    let active = true;
    let stream: EventSource | undefined;
    let retry: ReturnType<typeof setTimeout>;
    let lastIndex = 0;
    const reload = () => { if (active) setRefresh((value) => value + 1); };
    const update = (event: MessageEvent) => {
      lastIndex = Number(event.lastEventId) || lastIndex;
      reload();
    };
    const reconnect = () => {
      if (!active) return;
      stream?.close();
      stream = undefined;
      clearTimeout(retry);
      retry = setTimeout(() => {
        reload();
        void connect();
      }, 1800);
    };
    async function connect() {
      try {
        const url = await api.swarmSseUrl(encodedId, lastIndex);
        if (!active) return;
        stream = new EventSource(url);
        for (const name of ["run_started", "task_started", "task_completed", "task_failed", "task_cancelled"]) {
          stream.addEventListener(name, update);
        }
        stream.addEventListener("done", () => {
          // The backend emits done after it can read the terminal snapshot.
          stream?.close();
          reload();
        });
        stream.onerror = reconnect;
      } catch {
        if (active) reconnect();
      }
    }
    void connect();
    return () => { active = false; stream?.close(); clearTimeout(retry); };
  }, [encodedId, running]);

  async function cancel() {
    setCancelling(true);
    setCancelError("");
    try {
      await api.cancelSwarmRun(encodedId);
      setRefresh((value) => value + 1);
    } catch (error) {
      setCancelError((error as Error).message);
      setCancelling(false);
    }
  }

  const stepLabels = new Map(status?.agents.flatMap((agent) => {
    const step = steps && Object.prototype.hasOwnProperty.call(steps, agent.agentId) ? steps[agent.agentId] : undefined;
    const roleName = i18n.language.startsWith("zh") ? step?.name_zh || step?.name_en : step?.name_en;
    const label = roleName ?? (step ? t(stepKindLabels[step.kind]) : agent.role);
    return label ? [[agent.agentId, label] as const] : [];
  }));

  return <div className={deskPage}>
    <header className="space-y-2 border-b pb-4">
      <Link to="/desk" className="text-sm text-primary underline underline-offset-4">{t("desk.back")}</Link>
      <h1 className="text-2xl font-semibold tracking-tight">{t("desk.runTitle")}</h1>
      {status && <p className="break-words text-sm text-muted-foreground">
        <bdi>{deskTemplateCopy(status.preset, t)?.title ?? status.preset}</bdi>
      </p>}
    </header>
    {!status && !error && <p role="status">{t("desk.loading")}</p>}
    {error && <div className="flex flex-wrap items-center gap-3">
      <p role="alert" className="text-sm text-destructive">{error}</p>
      <button type="button" className={deskButton} onClick={() => setRefresh((value) => value + 1)}>{t("desk.retry")}</button>
    </div>}
    {status && <section className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">{t("desk.progress")}</h2>
        <span className="text-sm text-muted-foreground" role="status">{t(STATUS_TRANSLATION_KEYS[status.status])}</span>
        {isActive(status) && <button type="button" className={deskButton} onClick={cancel} disabled={cancelling}>{t("desk.cancel")}</button>}
      </div>
      {cancelError && <p className="text-sm text-destructive" role="alert">{cancelError}</p>}
      <SwarmDashboard agents={status.agents} isActive={isActive(status)}
        identityColumn={t("desk.step")} stepLabels={stepLabels} />
      {!isActive(status) && !status.finalReport && <p className="text-sm text-muted-foreground">{t("desk.noReport")}</p>}
    </section>}
    {debateError && <p className="text-sm text-destructive" role="alert">{debateError}</p>}
    {status?.finalReport && <DeskReport runId={id} markdown={status.finalReport} debates={debates} />}
  </div>;
}

export function DeskRun() {
  const { runId = "" } = useParams();
  return <Run key={runId} id={runId} />;
}
