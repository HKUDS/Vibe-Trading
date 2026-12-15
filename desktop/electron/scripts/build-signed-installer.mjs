import { readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { electronRoot, findArtifacts, resolveSignaturePowerShell, run, writeChecksum } from "./installer-common.mjs";

const packageInfo = JSON.parse(await readFile(path.join(electronRoot, "package.json"), "utf8"));
const updateArtifactUrl = process.env.VIBE_TRADING_DESKTOP_UPDATE_ARTIFACT_URL;
if (packageInfo.desktopUpdates?.feedUrl && !updateArtifactUrl) {
  throw new Error("An update-enabled build requires VIBE_TRADING_DESKTOP_UPDATE_ARTIFACT_URL for its release manifest");
}
const signaturePowerShell = resolveSignaturePowerShell();
const certificate = (process.env.WIN_CSC_LINK ?? process.env.CSC_LINK)?.trim();
const password = process.env.WIN_CSC_KEY_PASSWORD ?? process.env.CSC_KEY_PASSWORD;

if (!certificate || password === undefined) {
  throw new Error(
    "Signed packaging requires WIN_CSC_LINK/WIN_CSC_KEY_PASSWORD " +
      "(or their CSC_LINK/CSC_KEY_PASSWORD fallbacks). " +
      "Use installer:win:review for a local, non-publishable unsigned artifact.",
  );
}

const npmCli = process.env.npm_execpath;
if (!npmCli) {
  throw new Error("Signed packaging must be launched through npm.");
}
run(process.execPath, [npmCli, "run", "build"]);
run(process.execPath, [npmCli, "run", "prepare:electron"]);
run(
  process.execPath,
  [
    path.join(electronRoot, "node_modules", "electron-builder", "cli.js"),
    "--publish",
    "never",
    "--win",
    "nsis",
    "--config.win.forceCodeSigning=true",
  ],
  {
    env: {
      ...process.env,
      CSC_IDENTITY_AUTO_DISCOVERY: "true",
      ELECTRON_BUILDER_COMPRESSION_LEVEL: "7",
    },
  },
);

const releaseDirectory = path.join(electronRoot, "release");
const { installer, application } = await findArtifacts(releaseDirectory);
for (const artifact of [application, installer]) {
  console.log(`Authenticode signature verified: ${verifySignature(artifact)}`);
}
const installerHash = await writeChecksum(installer);
if (updateArtifactUrl) {
  const { verifyWindowsUpdateCandidate } = await import("../dist/update-verification.js");
  const verified = await verifyWindowsUpdateCandidate({
    artifactPath: installer, version: packageInfo.version, expectedSha256: installerHash,
  }, {
    currentVersion: "0.0.0",
    allowedPublisherCertificateSha256: packageInfo.desktopUpdates.allowedPublisherCertificateSha256,
  });
  if (!verified.accepted) throw new Error(verified.detail);
  for (const value of [updateArtifactUrl, packageInfo.desktopUpdates.feedUrl]) {
    const url = new URL(value);
    if (url.protocol !== "https:" || url.username || url.password) throw new Error("Update URLs must use HTTPS without credentials");
  }
  await writeFile(path.join(releaseDirectory, "desktop-update.json"), JSON.stringify({
    version: packageInfo.version, url: updateArtifactUrl, sha256: installerHash,
  }, null, 2) + "\n");
}
console.log(`Signed installer ready: ${installer}`);
console.log(`SHA-256: ${installerHash}`);

function verifySignature(artifact) {
  const signatureCheck = spawnSync(
    signaturePowerShell,
    [
      "-NoProfile",
      "-NonInteractive",
      "-Command",
      [
        "$signature = Get-AuthenticodeSignature -LiteralPath $env:VIBE_SIGNED_ARTIFACT_PATH",
        "if ($signature.Status -ne 'Valid') {",
        "  throw \"Artifact signature is $($signature.Status): $($signature.StatusMessage)\"",
        "}",
        "$signature.SignerCertificate.Subject",
      ].join("; "),
    ],
    {
      cwd: electronRoot,
      env: {
        ...process.env,
        VIBE_SIGNED_ARTIFACT_PATH: artifact,
      },
      encoding: "utf8",
    },
  );
  if (signatureCheck.status !== 0) {
    throw new Error(signatureCheck.stderr.trim() || signatureCheck.stdout.trim());
  }
  return `${path.basename(artifact)} — ${signatureCheck.stdout.trim()}`;
}
