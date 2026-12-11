import { useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { useTranslation } from "react-i18next";
import { SwarmDashboard } from "@/components/chat/SwarmDashboard";
import { DeskReport } from "@/components/desk/DeskReport";
import type { DeskDebate } from "@/components/desk/types";
import { deskButton, deskPage, deskTemplateCopy } from "@/components/desk/ui";
import { api } from "@/lib/api";
import { STATUS_TRANSLATION_KEYS } from "@/lib/swarmI18n";
import { buildSwarmStatusFromRunDetail, mergeSwarmRunRoster } from "@/lib/swarmStatus";
import type { SwarmRunStatus } from "@/types/agent";

function isActive(status: SwarmRunStatus) {
  return status.status === "pending" || status.status === "running";
}

function Run({ id }: { id: string }) {
  const { t } = useTranslation();
  const [status, setStatus] = useState<SwarmRunStatus>();
  const [debates, setDebates] = useState<DeskDebate[]>([]);
  const [error, setError] = useState("");
  const [debateError, setDebateError] = useState("");
  const [cancelError, setCancelError] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const encodedId = encodeURIComponent(id);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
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
        if (isActive(next)) {
          timer = setTimeout(poll, 1800);
        } else if (next.finalReport) {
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
    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, [encodedId, id, refresh, t]);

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
      <SwarmDashboard agents={status.agents} isActive={isActive(status)} />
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
