import { useEffect, useState } from "react";
import { Archive, ArchiveRestore, ChevronDown } from "lucide-react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { api, type SessionItem } from "@/lib/api";
import { sessionTitle } from "@/lib/presentation/sessionTitle";
import { useSessionsStore } from "@/stores/sessions";

const pageSize = 50;

export function ArchivedChats() {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<SessionItem[]>([]);
  const [pages, setPages] = useState(1);
  const [more, setMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [revision, reload] = useState(0);
  const [restoring, setRestoring] = useState<string>();
  const sessions = useSessionsStore(s => s.sessions);

  useEffect(() => {
    if (!open) return;
    let stale = false;
    setFailed(false);
    setLoading(true);
    // Rebuild all visible pages on a remote change, since a new archive
    // shifts every offset and would otherwise duplicate or skip a chat.
    async function load() {
      const next: SessionItem[] = [];
      let more = false;
      for (let index = 0; index < pages; index++) {
        const page = await api.listArchivedChats(next.length, pageSize + 1);
        if (stale) return;
        if (page.some(row => row.status !== "archived")) throw new Error("Unsupported server");
        next.push(...page.slice(0, pageSize));
        more = page.length > pageSize;
        if (!more) break;
      }
      setRows(next);
      setMore(more);
    }
    void load().catch(() => {
      if (!stale) setFailed(true);
    }).finally(() => {
      if (!stale) setLoading(false);
    });
    return () => { stale = true; };
  }, [open, pages, revision, sessions]);

  async function restore(id: string) {
    setRestoring(id);
    try {
      await useSessionsStore.getState().archive(id, false);
      setRows(current => current.filter(row => row.session_id !== id));
    } catch {
      toast.error(t("settings.archiveError"));
    } finally {
      setRestoring(undefined);
    }
  }

  return <details className="group rounded-lg border bg-card px-5" onToggle={event => {
    setOpen(event.currentTarget.open);
    if (!event.currentTarget.open) { setRows([]); setPages(1); }
  }}>
    <summary className="flex cursor-pointer list-none items-center gap-2 py-4">
      <Archive className="size-4 text-primary" aria-hidden />
      <h2 className="text-base font-semibold">{t("settings.archivedChats")}</h2>
      <ChevronDown className="ms-auto size-4 group-open:rotate-180" aria-hidden />
    </summary>
    {open && <div className="max-h-[50dvh] overflow-auto pb-3 text-sm">
      {rows.map(row => {
        const title = sessionTitle(row.title, t("scheduled.listTitle")) || t("shell.untitled");
        return <div key={row.session_id} className="flex items-center gap-3 border-t py-2">
          <Link to={"/agent?session=" + encodeURIComponent(row.session_id)} className="min-w-0 flex-1 py-1 hover:underline">
            <bdi className="block truncate">{title}</bdi>
            {row.updated_at && <time className="text-xs text-muted-foreground" dateTime={row.updated_at}>
              {new Date(row.updated_at).toLocaleDateString(i18n.language)}
            </time>}
          </Link>
          <button type="button" disabled={!!restoring || loading} onClick={() => void restore(row.session_id)}
            aria-label={t("projects.unarchive") + " · " + title}
            className="flex items-center gap-1.5 rounded-md px-3 py-2 hover:bg-muted disabled:opacity-50">
            <ArchiveRestore className="size-4" />{t("projects.unarchive")}
          </button>
        </div>;
      })}
      {loading ? <p role="status">{t("settings.loading")}</p> : failed ?
        <p role="alert">{t("settings.archiveError")} <button type="button" className="underline" onClick={() => reload(n => n + 1)}>{t("runtime.retry")}</button></p>
        : more ? <button type="button" className="py-2 text-primary" onClick={() => setPages(n => n + 1)}>{t("alphaZoo.loadMore")}</button>
        : !rows.length && <p className="text-muted-foreground">{t("settings.noArchivedChats")}</p>}
    </div>}
  </details>;
}
