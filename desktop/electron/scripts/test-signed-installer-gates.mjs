import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";

const electronRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const scriptsRoot = path.join(electronRoot, "scripts");
const failures = [];

async function check(name, fn) {
  try {
    await fn();
    console.log(`PASS ${name}`);
  } catch (error) {
    failures.push(`${name}: ${error.message}`);
    console.error(`FAIL ${name}: ${error.message}`);
  }
}

async function readText(relativePath) {
  return readFile(path.join(electronRoot, relativePath), "utf8");
}

async function loadModule(relativePath, exportName) {
  const modulePath = path.join(scriptsRoot, relativePath);
  try {
    const imported = await import(pathToFileURL(modulePath).href);
    assert.equal(typeof imported[exportName], "function", `missing export ${exportName}`);
    return imported;
  } catch (error) {
    throw new Error(`${relativePath} does not provide ${exportName}: ${error.message}`);
  }
}

await check("signed build runs runtime:win -- -Clean before electron-builder", async () => {
  const source = await readText("scripts/build-signed-installer.mjs");
  const clean = source.indexOf('"runtime:win"');
  const builder = source.indexOf('"electron-builder"');
  const cleanFlag = source.indexOf('"-Clean"');
  assert.ok(clean >= 0 && cleanFlag >= 0 && builder >= 0,
    "build-signed-installer.mjs must invoke runtime:win -- -Clean before electron-builder");
  assert.ok(clean < builder && cleanFlag < builder,
    "runtime:win -- -Clean must precede electron-builder so the packaged runtime is rebuilt cleanly");
});

await check("signed build exposes ordered build commands", async () => {
  const { signedInstallerBuildCommands } = await loadModule("build-signed-installer.mjs", "signedInstallerBuildCommands");
  const commands = signedInstallerBuildCommands("/usr/bin/npm");
  const flat = commands.map((step) => step.args.join(" ")).join("\n");
  const cleanIndex = commands.findIndex((step) => step.args.includes("runtime:win") && step.args.includes("-Clean"));
  const builderIndex = commands.findIndex((step) => step.args.some((arg) => arg.includes("electron-builder")));
  assert.ok(cleanIndex >= 0, `missing clean runtime step in ${flat}`);
  assert.ok(builderIndex >= 0 && cleanIndex < builderIndex,
    `clean runtime step must precede electron-builder in ${flat}`);
});

await check("Authenticode inspection requires timestamp and signer certificate SHA-256", async () => {
  const verification = await loadModule("signed-installer-verification.mjs", "signatureInspectionCommand");
  const command = verification.signatureInspectionCommand();
  assert.match(command, /\$null -eq \$signature\.TimeStamperCertificate/u,
    "timestamp counter-signature must be mandatory");
  assert.match(command, /ComputeHash\(\$signature\.SignerCertificate\.RawData\)/u,
    "signer certificate SHA-256 must be computed");
  assert.match(command, /ConvertTo-Json -Compress/u,
    "inspection result must be structured JSON");
});

await check("publisher pins are enforced whenever configured", async () => {
  const { parseSignatureInspection, assertPublisherPin, normalizeCertificatePins } =
    await import(pathToFileURL(path.join(scriptsRoot, "signed-installer-verification.mjs")).href);
  const pins = normalizeCertificatePins(["AB".repeat(32)]);
  const inspection = parseSignatureInspection(JSON.stringify({
    signerSubject: "CN=Test Publisher",
    certificateSha256: "ab".repeat(32),
    timeStamperSubject: "CN=Test RFC-3161 TSA",
  }), "Vibe-Trading-Desktop-test-x64.exe");
  assert.equal(assertPublisherPin(inspection, pins, "installer.exe"), "ab".repeat(32));
  assert.throws(
    () => assertPublisherPin(inspection, normalizeCertificatePins(["cd".repeat(32)]), "installer.exe"),
    /publisher certificate SHA-256 is not in configured pins/u,
  );
  assert.equal(assertPublisherPin(inspection, [], "installer.exe"), null);
  assert.throws(
    () => parseSignatureInspection(JSON.stringify({
      signerSubject: "CN=Test Publisher",
      certificateSha256: "ab".repeat(32),
    }), "installer.exe"),
    /timestamp/u,
  );
  assert.throws(
    () => parseSignatureInspection("not-json", "installer.exe"),
    /Authenticode inspection/u,
  );
  const source = await readText("scripts/build-signed-installer.mjs");
  assert.match(source, /assertPublisherPin\(/u,
    "signed installer must enforce publisher pins for both application and installer artifacts");
  assert.ok(source.indexOf("assertPublisherPin(") > source.indexOf("verifySignature("),
    "publisher pin check must consume the Authenticode inspection result");
});

await check("GTK runtime hashes cover every pinned DLL", async () => {
  const backend = await readText("scripts/build-backend.ps1");
  const listMatch = /\$gtkRuntimeDlls = @\(([\s\S]*?)\)/u.exec(backend);
  assert.ok(listMatch, "cannot locate $gtkRuntimeDlls in build-backend.ps1");
  const dlls = [...listMatch[1].matchAll(/'([^']+\.dll)'/gu)].map((m) => m[1]);
  assert.ok(dlls.length >= 20, `unexpected GTK DLL list size ${dlls.length}`);
  const pins = JSON.parse(await readText("scripts/gtk-runtime-hashes.json"));
  assert.deepEqual(Object.keys(pins).sort(), [...dlls].sort(),
    "GTK hash pins must exactly match the pinned runtime DLL list");
  for (const [name, hash] of Object.entries(pins)) {
    assert.match(hash, /^[a-f0-9]{64}$/u, `invalid SHA-256 pin for ${name}`);
  }
});

await check("GTK cache hit re-verifies extracted DLL hashes", async () => {
  const backend = await readText("scripts/build-backend.ps1");
  const match = /Assert-GtkRuntimeHashes -BinDirectory \$gtkArchiveBin/u.exec(backend);
  assert.ok(match, "build-backend.ps1 must re-verify GTK DLL hashes after cache hit or extraction");
  const guard = /if \(Test-Path -LiteralPath \$gtkExtractRoot\)/u.exec(backend);
  assert.ok(guard && guard.index < backend.length, "cache-hit branch must remain guarded");
  assert.ok(match.index > guard.index,
    "hash verification must run after the cache-hit/extraction decision, before copying runtime DLLs");
});

await check("GTK hash verifier rejects tampered and missing DLLs", async () => {
  const { verifyGtkRuntimeDirectory } = await loadModule("verify-gtk-runtime.mjs", "verifyGtkRuntimeDirectory");
  const temporaryRoot = await mkdtemp(path.join(os.tmpdir(), "vibe-gtk-hash-test-"));
  try {
    const payload = Buffer.from("gtk-dll-fixture", "utf8");
    const hash = createHash("sha256").update(payload).digest("hex");
    const pins = { "libgobject-2.0-0.dll": hash, "libglib-2.0-0.dll": hash };
    await writeFile(path.join(temporaryRoot, "libgobject-2.0-0.dll"), payload);
    await writeFile(path.join(temporaryRoot, "libglib-2.0-0.dll"), payload);
    await verifyGtkRuntimeDirectory(temporaryRoot, pins);

    await writeFile(path.join(temporaryRoot, "libglib-2.0-0.dll"), "tampered");
    await assert.rejects(() => verifyGtkRuntimeDirectory(temporaryRoot, pins), /libglib-2\.0-0\.dll/u);
    await rm(path.join(temporaryRoot, "libglib-2.0-0.dll"));
    await assert.rejects(() => verifyGtkRuntimeDirectory(temporaryRoot, pins), /libglib-2\.0-0\.dll/u);
  } finally {
    await rm(temporaryRoot, { recursive: true, force: true });
  }
});

await check("package.json exposes the signed-installer gate test", async () => {
  const pkg = JSON.parse(await readText("package.json"));
  assert.equal(pkg.scripts["test:signed-installer-gates"], "node scripts/test-signed-installer-gates.mjs");
  assert.match(pkg.scripts["installer:win:signed"], /build-signed-installer\.mjs/u);
  assert.match(pkg.scripts["installer:win:review"], /runtime:win -- -Clean/u);
});

if (failures.length > 0) {
  console.error(`\n${failures.length} signed-installer security gate check(s) failed`);
  process.exit(1);
}
console.log("Signed-installer security gates: OK");
