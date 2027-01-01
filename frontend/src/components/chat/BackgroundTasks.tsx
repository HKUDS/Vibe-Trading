import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { LoaderCircle } from "lucide-react";
import { api, type BackgroundTask } from "@/lib/api";

function Elapsed({ since }: { since: number }) {
  const { t } = useTranslation();
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    let tick: number | undefined;
    const sync = () => {
      window.clearInterval(tick);
      if (document.hidden) return;
      setNow(Date.now());
      tick = window.setInterval(() => setNow(Date.now()), 1000);
    };
    sync();
    document.addEventListener("visibilitychange", sync);
    return () => {
      window.clearInterval(tick);
      document.removeEventListener("visibilitychange", sync);
    };
  }, []);
  if (!Number.isFinite(since)) return null;
  const seconds = Math.max(0, Math.floor(now / 1000 - since));
  return (
    <span className="shrink-0 tabular-nums text-muted-foreground">
      {seconds < 60
        ? t("deskRun.elapsed.seconds", { value: seconds })
        : t("deskRun.elapsed.minutesSeconds", {
            minutes: Math.floor(seconds / 60),
            seconds: seconds % 60,
          })}
    </span>
  );
}

export function BackgroundTasks({
  sid,
  revision,
}: {
  sid: string;
  revision: number;
}) {
  const { t } = useTranslation();
  const [tasks, setTasks] = useState<BackgroundTask[]>([]);
  const [retry, refresh] = useState(0);
  const [failed, setFailed] = useState(false);
  const [stopping, setStopping] = useState("");
  useEffect(() => {
    let current = true;
    async function load() {
      try {
        const response = await api.backgroundTasks(sid);
        if (!current) return;
        setTasks(response.tasks);
        setFailed(false);
      } catch {
        if (current) setFailed(true);
      }
    }
    void load();
    return () => {
      current = false;
    };
  }, [sid, revision, retry]);

  async function stop(id: string) {
    setStopping(id);
    try {
      await api.stopBackground(sid, id);
      refresh((n) => n + 1);
    } catch {
      setFailed(true);
    } finally {
      setStopping("");
    }
  }

  if (!tasks.length && !failed) return null;
  return (
    <section
      aria-live="polite"
      className="mx-auto mb-3 max-h-[min(20dvh,10rem)] max-w-3xl overflow-y-auto overscroll-contain sm:max-h-40 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs"
    >
      {tasks.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <LoaderCircle
            aria-hidden
            className="size-3.5 motion-safe:animate-spin"
          />
          <strong>{t("agent.taskRunning")}</strong>
          <span className="text-muted-foreground">{t("agent.taskHint")}</span>
        </div>
      )}
      {tasks.map((task) => (
        <div
          key={task.task_id}
          className="mt-1 flex items-center justify-between gap-2"
        >
          <bdi className="min-w-0 flex-1 truncate font-mono">
            {task.tool} · {task.task_id}
          </bdi>
          <Elapsed since={task.started_at} />
          <button
            type="button"
            className="min-h-11 shrink-0 rounded px-2 py-1 sm:min-h-0 hover:bg-muted disabled:opacity-60"
            disabled={!!stopping || task.status === "cancelling"}
            onClick={() => void stop(task.task_id)}
          >
            {t(
              task.status === "cancelling" || stopping === task.task_id
                ? "agent.taskStopping"
                : "agent.taskStop",
            )}
          </button>
        </div>
      ))}
      {failed && (
        <button
          type="button"
          className="min-h-11 underline sm:min-h-0"
          onClick={() => refresh((n) => n + 1)}
        >
          {t("agent.taskRetry")}
        </button>
      )}
    </section>
  );
}
