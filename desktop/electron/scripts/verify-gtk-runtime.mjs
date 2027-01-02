import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { readFile, stat } from "node:fs/promises";
import path from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";

const scriptsRoot = path.dirname(fileURLToPath(import.meta.url));
const defaultPinsPath = path.join(scriptsRoot, "gtk-runtime-hashes.json");

async function sha256(file) {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest("hex");
}

export async function verifyGtkRuntimeDirectory(directory, pins = undefined) {
  const expectedPins = pins ?? JSON.parse(await readFile(defaultPinsPath, "utf8"));
  const entries = Object.entries(expectedPins);
  if (entries.length === 0) throw new Error("GTK runtime hash pins must not be empty");
  const failures = [];
  for (const [name, expected] of entries) {
    if (typeof expected !== "string" || !/^[a-f0-9]{64}$/u.test(expected)) {
      throw new Error(`Malformed GTK runtime SHA-256 pin for ${name}`);
    }
    const file = path.join(directory, name);
    try {
      if (!(await stat(file)).isFile()) {
        failures.push(`${name}: not a regular file`);
        continue;
      }
      const actual = await sha256(file);
      if (actual !== expected) {
        failures.push(`${name}: SHA-256 mismatch (expected ${expected}, got ${actual})`);
      }
    } catch (error) {
      if (error.code === "ENOENT") {
        failures.push(`${name}: missing`);
      } else {
        failures.push(`${name}: ${error.message}`);
      }
    }
  }
  if (failures.length > 0) {
    throw new Error(`GTK runtime DLL verification failed in ${directory}:\n${failures.join("\n")}`);
  }
  return entries.length;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  const directory = process.argv[2];
  if (!directory) {
    console.error("Usage: node scripts/verify-gtk-runtime.mjs <gtk-bin-directory>");
    process.exit(2);
  }
  try {
    const count = await verifyGtkRuntimeDirectory(directory);
    console.log(`GTK runtime DLL SHA-256 verification passed (${count} DLLs)`);
  } catch (error) {
    console.error(error.message);
    process.exit(1);
  }
}
