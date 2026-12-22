import { useEffect, useMemo, useState } from "react";
import { api, type SessionItem } from "@/lib/api";
import { useSessionsStore } from "@/stores/sessions";

export function useSessionSearch(query: string) {
  const [state, setState] = useState<{ query: string; results: Pick<SessionItem, "session_id" | "title">[]; loading: boolean; failed: boolean }>({ query: "", results: [], loading: false, failed: false });
  const sessions = useSessionsStore(state => state.sessions);
  const term = query.trim();
  useEffect(() => {
    if (!term) return;
    const controller = new AbortController();
    setState({ query: term, results: [], loading: true, failed: false });
    const timer = window.setTimeout(() => {
      api.searchSessions(term, controller.signal).then(results => {
        if (!controller.signal.aborted) setState({ query: term, results, loading: false, failed: false });
      }).catch(() => {
        if (!controller.signal.aborted) setState({ query: term, results: [], loading: false, failed: true });
      });
    }, 250);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [term]);
  return useMemo(() => {
    if (!term) return { results: sessions, loading: false, failed: false };
    const folded = term.toLocaleLowerCase();
    const titles = sessions.filter(session => (session.title || session.session_id).toLocaleLowerCase().includes(folded));
    if (state.query !== term) return { results: titles, loading: true, failed: false };
    if (!state.results.length) return { ...state, results: titles };
    const known = new Set(titles.map(session => session.session_id));
    const byId = new Map(sessions.map(session => [session.session_id, session]));
    const contentMatches = state.results.filter(result => !known.has(result.session_id));
    return { ...state, results: [...titles, ...contentMatches.map(result => byId.get(result.session_id) ?? result)] };
  }, [sessions, term, state]);
}
