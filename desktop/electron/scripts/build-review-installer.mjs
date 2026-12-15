import path from "node:path";
import { spawnSync } from "node:child_process";
import { electronRoot, findArtifacts, resolveSignaturePowerShell, run, writeChecksum } from "./installer-common.mjs";

const signaturePowerShell = resolveSignaturePowerShell();
const unsignedEnvironment = { ...process.env };
for (const name of [
  "CSC_LINK",
  "CSC_KEY_PASSWORD",
  "WIN_CSC_LINK",
  "WIN_CSC_KEY_PASSWORD",
  "AZURE_TENANT_ID",
  "AZURE_CLIENT_ID",
  "AZURE_CLIENT_SECRET",
]) {
  delete unsignedEnvironment[name];
}
unsignedEnvironment.CSC_IDENTITY_AUTO_DISCOVERY = "false";
unsignedEnvironment.ELECTRON_BUILDER_COMPRESSION_LEVEL = "7";

run(
  process.execPath,
  [
    path.join(electronRoot, "node_modules", "electron-builder", "cli.js"),
    "--publish",
    "never",
    "--win",
    "nsis",
  ],
  { env: unsignedEnvironment },
);

const releaseDirectory = path.join(electronRoot, "release");
const { installer, application } = await findArtifacts(releaseDirectory);
for (const artifact of [application, installer]) {
  const status = signatureStatus(artifact);
  if (status !== "NotSigned") {
    throw new Error(
      `Review artifact unexpectedly has Authenticode status '${status}': ${artifact}`,
    );
  }
  console.log(`Unsigned review boundary verified: ${path.basename(artifact)}`);
}

const installerHash = await writeChecksum(installer);
console.log(`Unsigned review installer ready; do not publish: ${installer}`);
console.log(`SHA-256: ${installerHash}`);

function signatureStatus(artifact) {
  const result = spawnSync(
    signaturePowerShell,
    [
      "-NoProfile",
      "-NonInteractive",
      "-Command",
      "(Get-AuthenticodeSignature -LiteralPath $env:VIBE_REVIEW_ARTIFACT_PATH).Status",
    ],
    {
      cwd: electronRoot,
      env: {
        ...process.env,
        VIBE_REVIEW_ARTIFACT_PATH: artifact,
      },
      encoding: "utf8",
    },
  );
  if (result.status !== 0) {
    throw new Error(result.stderr.trim() || result.stdout.trim());
  }
  return result.stdout.trim();
}
