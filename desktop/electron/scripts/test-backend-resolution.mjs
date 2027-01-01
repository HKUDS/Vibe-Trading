import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

import { BackendManager, resolveBackend } from "../dist/backend-manager.js";

const testRoot = await mkdtemp(path.join(os.tmpdir(), "vibe-desktop-resolution-"));

try {
  await checkBindDuringProbe();
  const explicit = await makeExecutable("explicit/vibe-trading.exe");
  const packagedResources = path.join(testRoot, "packaged/resources");
  const packagedPython = await makeExecutable("packaged/resources/backend/python.exe");
  const pathExecutable = await makeExecutable("path-bin/vibe-trading.exe");

  assertResolution(
    resolveBackend(options({
      appPath: path.join(testRoot, "packaged/app.asar"),
      resourcesPath: packagedResources,
      executableOverride: explicit,
      pathEnvironment: path.dirname(pathExecutable),
    })),
    explicit,
    "explicit override must take precedence",
  );

  const packagedResolution = resolveBackend(options({
    appPath: path.join(testRoot, "packaged/app.asar"),
    resourcesPath: packagedResources,
    pathEnvironment: path.dirname(pathExecutable),
  }));
  assertResolution(packagedResolution, packagedPython, "exact packaged resource must be selected");
  assert.equal(packagedResolution?.includeServeCommand, false);

  const sourceRoot = path.join(testRoot, "marked-source");
  await writeProjectMarker(sourceRoot, "vibe-trading-ai");
  const sourceExecutable = await makeExecutable("marked-source/.venv/Scripts/vibe-trading.exe");
  const sourceResolution = resolveBackend(options({
    appPath: path.join(sourceRoot, "desktop/electron"),
    resourcesPath: path.join(testRoot, "empty-resources"),
    moduleDirectory: path.join(sourceRoot, "desktop/electron/dist"),
    pathEnvironment: path.dirname(pathExecutable),
  }));
  assertResolution(sourceResolution, sourceExecutable, "marked source virtual environment must be selected");

  const plantedRoot = path.join(testRoot, "unmarked-ancestor");
  const plantedPython = await makeExecutable("unmarked-ancestor/backend/python.exe");
  const plantedAppPath = path.join(plantedRoot, "workspace/desktop/electron");
  const safePathExecutable = await makeExecutable("safe-path/vibe-trading.exe");
  const unmarkedResolution = resolveBackend(options({
    appPath: plantedAppPath,
    resourcesPath: path.join(plantedAppPath, "resources"),
    moduleDirectory: path.join(plantedAppPath, "dist"),
    pathEnvironment: path.dirname(safePathExecutable),
  }));
  assert.notEqual(path.resolve(unmarkedResolution?.executable ?? ""), path.resolve(plantedPython));
  assertResolution(
    unmarkedResolution,
    safePathExecutable,
    "unmarked ancestor executable must be ignored in favor of PATH",
  );

  const wrongProjectRoot = path.join(testRoot, "wrong-project");
  await writeProjectMarker(wrongProjectRoot, "another-project");
  await makeExecutable("wrong-project/.venv/Scripts/vibe-trading.exe");
  assertResolution(
    resolveBackend(options({
      appPath: path.join(wrongProjectRoot, "desktop/electron"),
      resourcesPath: path.join(testRoot, "wrong-project-resources"),
      moduleDirectory: path.join(wrongProjectRoot, "desktop/electron/dist"),
      pathEnvironment: path.dirname(pathExecutable),
    })),
    pathExecutable,
    "wrong project marker must not authorize a source virtual environment",
  );

  assertResolution(
    resolveBackend(options({
      appPath: path.join(sourceRoot, "desktop/electron"),
      resourcesPath: path.join(testRoot, "disabled-source-resources"),
      moduleDirectory: path.join(sourceRoot, "desktop/electron/dist"),
      allowSourceDiscovery: false,
      pathEnvironment: path.dirname(pathExecutable),
    })),
    pathExecutable,
    "packaged mode must not search source ancestors even when a marker exists",
  );

  console.log(JSON.stringify({
    explicitOverride: true,
    exactPackagedResource: true,
    markedSourceRoot: true,
    unmarkedAncestorRejected: true,
    wrongMarkerRejected: true,
    packagedSourceDiscoveryDisabled: true,
  }, null, 2));
} finally {
  await rm(testRoot, { recursive: true, force: true });
}

function options(overrides) {
  return {
    appPath: path.join(testRoot, "empty-app"),
    resourcesPath: path.join(testRoot, "empty-resources"),
    moduleDirectory: path.join(testRoot, "empty-module"),
    allowSourceDiscovery: true,
    pathEnvironment: "",
    ...overrides,
  };
}

async function makeExecutable(relativePath) {
  const target = path.join(testRoot, ...relativePath.split("/"));
  await mkdir(path.dirname(target), { recursive: true });
  await writeFile(target, "test fixture", "utf8");
  return target;
}

async function writeProjectMarker(root, projectName) {
  await mkdir(root, { recursive: true });
  await writeFile(
    path.join(root, "pyproject.toml"),
    `[project]\nname = "${projectName}"\nversion = "0.0.0"\n`,
    "utf8",
  );
}

function assertResolution(resolution, expectedExecutable, message) {
  assert.ok(resolution, message);
  assert.equal(path.resolve(resolution.executable), path.resolve(expectedExecutable), message);
}

// The bind line can race a refused fetch. It can skip one backoff, but
// cannot replace a successful authenticated probe or cause a busy loop.
async function checkBindDuringProbe() {
  const manager = new BackendManager({ apiAuthKey: "fixture" });
  manager.watchdog = { exitCode: null, signalCode: null };
  manager.baseUrl = "http://127.0.0.1:1/";
  const originalTimer = globalThis.setTimeout;
  const waits = [];
  const requests = [];
  let calls = 0;
  try {
    globalThis.setTimeout = (resolve, delay) => {
      waits.push([calls, delay]);
      queueMicrotask(resolve);
    };
    manager.probe = async url => {
      calls++;
      requests.push(url.pathname);
      manager.capture("ERR", Buffer.from("Uvicorn running on http://127.0.0.1:1\n"));
      if (calls === 1) throw new Error("Connection refused");
      return calls >= 3;
    };
    await manager.waitUntilHealthy();
    assert.deepEqual(requests, Array(3).fill("/live"));
    assert.deepEqual(waits, [[2, 100]]);
  } finally {
    globalThis.setTimeout = originalTimer;
  }
}
