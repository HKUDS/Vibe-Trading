import { createContext, useContext, useState, type ReactNode } from "react";
import type { DraftFile } from "./AttachmentTray";

type Snapshot = { input: string; files: DraftFile[]; scope: symbol };
const Drafts = createContext<Map<string, Snapshot> | null>(null);

// Keep unsent work within this mounted workspace, never in browser storage.
// A report handoff has its own history entry, separate from an ordinary new chat.
export function ComposerDrafts({ children }: { children: ReactNode }) {
  const [drafts] = useState(() => new Map<string, Snapshot>());
  return <Drafts.Provider value={drafts}>{children}</Drafts.Provider>;
}

export function useComposerDrafts() {
  const workspace = useContext(Drafts);
  const [local] = useState(() => new Map<string, Snapshot>());
  return workspace ?? local;
}
