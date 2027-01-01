import type { SessionItem, SoftwareUpdate } from "@/lib/api";
export {};

export interface DesktopCredentialStatus {
  available: boolean;
  configured: string[];
  migrated: string[];
}

declare global {
  interface Window {
    vibeDesktop?: {
      isDesktop: boolean;
      devices?: () => Promise<void>;
      insetWindowControls?: boolean;
      onAvailability?: (listener: (online: boolean) => void) => () => void;
      initialHistory?: () => Promise<SessionItem[] | undefined>;
      whenReady?: () => Promise<boolean>;
      checkForUpdates: () => Promise<SoftwareUpdate>;
      installUpdate: () => Promise<void>;
      restartBackend: () => Promise<boolean>;
      getCredentialStatus?: () => Promise<DesktopCredentialStatus>;
      setCredential?: (
        name: string,
        value: string | null,
      ) => Promise<DesktopCredentialStatus>;
    };
  }
}
