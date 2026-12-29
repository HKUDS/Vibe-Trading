import { sessionTitle } from "@/lib/presentation/sessionTitle";
import { useState } from "react";
import { Link } from "react-router";
import { Search } from "lucide-react";
import { useTranslation } from "react-i18next";
import { SessionRow } from "./SessionRow";
import { useAgentStore } from "@/stores/agent";
import { useSessionSearch } from "@/components/command/useSessionSearch";

export function SessionSearch({ onNavigate }: { onNavigate: () => void }) {
  const { t } = useTranslation();
  const streamingSessionId = useAgentStore(state => state.streamingSessionId);
  const [query, setQuery] = useState("");
  const { results, loading, failed } = useSessionSearch(query);
  return <div>
    <label className="flex items-center gap-2 rounded-md bg-foreground/[0.04] px-3 focus-within:ring-2 focus-within:ring-primary/40">
      <Search className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
      <input type="search" aria-label={t("shell.searchSessions")} placeholder={t("shell.searchSessions")} value={query}
        onKeyDown={event => {
          if (query && event.key === "Escape" && !event.nativeEvent.isComposing && event.keyCode !== 229) {
            event.preventDefault();
            event.stopPropagation();
            setQuery("");
          }
        }}
        onChange={event => setQuery(event.target.value)} className="min-h-9 min-w-0 flex-1 bg-transparent text-sm [@media(hover:none)]:min-h-11 [@media(hover:none)]:text-base outline-none" />
    </label>
    {query.trim() && <div className="sidebar-scroll mt-2 max-h-[25vh] overflow-auto" role="region" aria-label={t("shell.searchSessions")}>
      <p role="status" className="text-xs text-muted-foreground">{loading ? t("shell.searching") : failed ? t("shell.searchFailed") : results.length === 0 ? t("shell.noResults") : null}</p>
      {results.map(result => <Link key={result.session_id} to={`/agent?session=${encodeURIComponent(result.session_id)}`} onClick={() => { setQuery(""); onNavigate(); }} className="block truncate [@media(hover:none)]:min-h-11 rounded-md px-2 py-2 text-sm hover:bg-muted">
        <SessionRow session={result} streamingSessionId={streamingSessionId} title={sessionTitle(result.title, t("scheduled.listTitle")) || t("shell.untitled")} />
      </Link>)}
    </div>}
  </div>;
}
