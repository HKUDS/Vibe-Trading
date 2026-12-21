import { CircleAlert, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { SessionItem } from "@/lib/api";

/** Only attempts that are active or need attention carry a mark. */
function SessionStatusMark({ status }: { status?: string | null }) {
  const { t } = useTranslation();
  const kind = status === "running" || status === "pending" ? "running"
    : status === "failed" ? "failed" : status === "waiting_user" ? "waiting" : null;
  if (!kind) return null;
  return <span role="img" aria-label={t(`shell.status.${kind}`)} title={t(`shell.status.${kind}`)} className="flex h-3 w-3 shrink-0 items-center justify-center">
    {kind === "running"
      ? <Loader2 className="h-3 w-3 animate-spin text-muted-foreground motion-reduce:animate-none" aria-hidden="true" />
      : kind === "failed" ? <CircleAlert className="h-3 w-3 text-danger" aria-hidden="true" />
      : <span className="h-1.5 w-1.5 rounded-full bg-primary" aria-hidden="true" />}
  </span>;
}

export function sessionDate(session: SessionItem) {
  return new Date(session.updated_at || session.created_at || "");
}

function dateFormats(language: string) {
  return {
    language,
    time: new Intl.DateTimeFormat(language, { hour: "numeric", minute: "2-digit" }),
    day: new Intl.DateTimeFormat(language, { month: "short", day: "numeric" }),
    full: new Intl.DateTimeFormat(language, { month: "short", day: "numeric", year: "numeric" }),
  };
}

let formats: ReturnType<typeof dateFormats> | undefined;

export function SessionRow({ session, streamingSessionId, title }: {
  session: SessionItem;
  streamingSessionId: string | null;
  title: string;
}) {
  const { i18n } = useTranslation();
  const date = sessionDate(session);
  const now = new Date();
  if (!formats || formats.language !== i18n.language) formats = dateFormats(i18n.language);
  const today = date.toDateString() === now.toDateString();
  // A touch row gives the title two lines and keeps the full text in its actions.
  return <span className="flex min-w-0 items-center gap-2">
    <span className="session-title min-w-0 flex-1 truncate" title={title}>
      {title}
    </span>
    <SessionStatusMark status={session.session_id === streamingSessionId ? "running" : null} />
    <span className="session-recency shrink-0 text-end">
      {Number.isFinite(date.getTime()) && <time dateTime={date.toISOString()} className="text-[11px] font-normal tabular-nums text-muted-foreground">
        {(today ? formats.time : date.getFullYear() === now.getFullYear() ? formats.day : formats.full).format(date)}
      </time>}
    </span>
  </span>;
}
