import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { readdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

export const electronRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export function run(command, args, options = {}) {
  const result = spawnSync(command, args, {
    cwd: electronRoot,
    stdio: "inherit",
    ...options,
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(`${path.basename(command)} exited with code ${result.status}`);
  }
}

export function resolveSignaturePowerShell() {
  const candidates = [
    process.env.ProgramFiles
      ? path.join(process.env.ProgramFiles, "PowerShell", "7", "pwsh.exe")
      : undefined,
    "pwsh.exe",
    "powershell.exe",
  ].filter(Boolean);
  const failures = [];
  for (const candidate of new Set(candidates)) {
    const probe = spawnSync(
      candidate,
      [
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "Get-Command Get-AuthenticodeSignature -ErrorAction Stop | Out-Null",
      ],
      { encoding: "utf8", windowsHide: true },
    );
    if (!probe.error && probe.status === 0) return candidate;
    failures.push(`${candidate}: ${probe.error?.message ?? probe.stderr.trim()}`);
  }
  throw new Error(`No PowerShell host can load Get-AuthenticodeSignature.\n${failures.join("\n")}`);
}

async function sha256(file) {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest("hex");
}

export async function findArtifacts(releaseDirectory) {
  const installers = (await readdir(releaseDirectory, { withFileTypes: true }))
    .filter(
      (entry) =>
        entry.isFile() &&
        /^Vibe-Trading-Desktop-Unofficial-.*-x64\.exe$/u.test(entry.name),
    )
    .map((entry) => path.join(releaseDirectory, entry.name));
  const unpackedDirectory = path.join(releaseDirectory, "win-unpacked");
  const applicationExecutables = (await readdir(unpackedDirectory, { withFileTypes: true }))
    .filter((entry) => entry.isFile() && entry.name.toLowerCase().endsWith(".exe"))
    .map((entry) => path.join(unpackedDirectory, entry.name));

  if (installers.length !== 1 || applicationExecutables.length !== 1) {
    throw new Error(
      `Expected one installer and one top-level application executable; found ` +
        `${installers.length} and ${applicationExecutables.length}.`,
    );
  }

  return { installer: installers[0], application: applicationExecutables[0] };
}

export async function writeChecksum(installer) {
  const installerHash = await sha256(installer);
  await writeFile(
    path.join(path.dirname(installer), "SHA256SUMS.txt"),
    `${installerHash}  ${path.basename(installer)}\n`,
    "ascii",
  );
  return installerHash;
}
