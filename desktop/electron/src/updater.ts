import { app } from "electron";
import { spawn } from "node:child_process";
import { rm } from "node:fs/promises";
import { appendFileSync, readFileSync } from "node:fs";
import path from "node:path";
import os from "node:os";
import {
  assertDataOutsideInstallation,
  checkDesktopUpdate,
  stageDesktopUpdate,
  DesktopRelease,
  DesktopUpdatePolicy,
} from "./update";
import { UpdateRecoveryJournal, UpdateRecoveryResult } from "./update-recovery";
import { assertVerifiedUpdateArtifactUnchanged, compareSemanticVersions } from "./update-verification";

export function createUpdater() {
  const updateJournal = new UpdateRecoveryJournal(path.join(app.getPath("userData"), "updates"));
  const updatePolicy: DesktopUpdatePolicy = JSON.parse(
    readFileSync(path.join(app.getAppPath(), "package.json"), "utf8"),
  ).desktopUpdates;
  let updateCandidate: DesktopRelease | undefined;
  let updateRecovery: UpdateRecoveryResult | undefined;
  async function recover() {
    const result = await updateJournal.recover(app.getVersion(), false);
    updateRecovery = result.disposition === "none" ? undefined : result;
    if (result.disposition === "manual-intervention-required") throw Error(result.detail);
  }
  async function healthy() {
    updateRecovery ??= await updateJournal.recover(app.getVersion());
  }
  async function check() {
    updateCandidate = undefined;
    const method =
      process.platform !== "win32" || !app.isPackaged
        ? "desktop-manual"
        : !updatePolicy?.feedUrl
          ? "desktop-unconfigured"
          : "desktop";
    if (method === "desktop") updateCandidate = await checkDesktopUpdate(updatePolicy);
    return {
      current_version: app.getVersion(),
      latest_version: updateCandidate?.version ?? null,
      available: Boolean(
        updateCandidate && compareSemanticVersions(updateCandidate.version, app.getVersion()) > 0,
      ),
      method,
      recovery: updateRecovery?.disposition ?? "none",
    };
  }
  async function install(actions: {
    confirm(): Promise<boolean>;
    stop(): Promise<void>;
    resume(): Promise<boolean>;
    quit(): void;
    cancel: string;
  }) {
    if (
      !updateCandidate ||
      !app.isPackaged ||
      process.platform !== "win32" ||
      !updateRecovery ||
      updateRecovery.disposition === "manual-intervention-required"
    ) {
      throw new Error("Check updates after the service is ready; resolve any pending recovery first");
    }

    let artifactPath: string | undefined;
    let attemptStarted = false;
    let stopped = false;
    let launched = false;
    try {
      assertDataOutsideInstallation(path.dirname(app.getPath("exe")), [
        app.getPath("userData"),
        path.join(os.homedir(), ".vibe-trading"),
        ...(process.env.VIBE_TRADING_HOME ? [process.env.VIBE_TRADING_HOME] : []),
      ]);
      // Check again before downloading, but never silently change the reviewed target.
      const release = await checkDesktopUpdate(updatePolicy);
      if (
        release.version !== updateCandidate.version ||
        release.url !== updateCandidate.url ||
        release.sha256 !== updateCandidate.sha256
      ) {
        throw new Error("The release changed. Check updates and review it again");
      }
      const staged = await stageDesktopUpdate(
        release,
        updatePolicy,
        app.getVersion(),
        updateJournal.stagingDirectory,
      );
      artifactPath = staged.artifactPath;
      if (!(await actions.confirm())) throw new Error(actions.cancel);
      const attempt = await updateJournal.begin({
        fromVersion: app.getVersion(),
        toVersion: staged.version,
        artifactFileName: path.basename(artifactPath),
        artifactSha256: staged.sha256,
        publisherCertificateSha256: staged.certificateSha256,
      });
      attemptStarted = true;
      stopped = true;
      await actions.stop();
      await updateJournal.advance(attempt.attemptId, "backend-stopped");
      await assertVerifiedUpdateArtifactUnchanged(artifactPath, staged.sha256);
      // Persist handoff intent first: a crash after spawn must not look safe to retry.
      await updateJournal.advance(attempt.attemptId, "installer-launched");
      try {
        await new Promise<void>((resolve, reject) => {
          const child = spawn(artifactPath!, ["--updated", "/S", "--force-run"], {
            detached: true,
            stdio: "ignore",
            windowsHide: true,
          });
          child.once("error", reject);
          child.once("spawn", () => {
            launched = true;
            child.unref();
            resolve();
          });
        });
      } catch (error) {
        // A rejected spawn is proof no installer started. A crash is not.
        await updateJournal.advance(attempt.attemptId, "backend-stopped");
        throw error;
      }
    } catch (error) {
      appendFileSync(
        path.join(app.getPath("logs"), "updates.log"),
        `${new Date().toISOString()} ${errorText(error)}\n`,
      );
      throw error;
    } finally {
      updateCandidate = undefined;
      if (launched) {
        // Even a journal write failure must not restart a backend under the installer.
        actions.quit();
      } else {
        try {
          if (attemptStarted) updateRecovery = await updateJournal.recover(app.getVersion());
          else if (artifactPath) await rm(artifactPath, { force: true });
        } finally {
          if (stopped) await actions.resume();
        }
      }
    }
  }

  return { recover, healthy, check, install };
}
function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
