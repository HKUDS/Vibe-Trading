import { useMemo } from "react";
import { useSessionsStore } from "@/stores/sessions";

export function useSessionSearch(query: string) {
  const sessions = useSessionsStore(state => state.sessions);
  const term = query.trim().toLocaleLowerCase();
  return useMemo(() => sessions.filter(session => (session.title || session.session_id).toLocaleLowerCase().includes(term)), [sessions, term]);
}
