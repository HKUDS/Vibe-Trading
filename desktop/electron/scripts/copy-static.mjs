import { Resvg } from "@resvg/resvg-js";
import { copyFile, mkdir, readFile, writeFile } from "node:fs/promises";

const project = await readFile(new URL("../../../pyproject.toml", import.meta.url), "utf8");
const version = project.match(/^version\s*=\s*"([^"]+)"/m)?.[1];
const desktop = JSON.parse(await readFile(new URL("../package.json", import.meta.url), "utf8"));
if (!version || desktop.version !== version) {
  throw new Error("Align Desktop with pyproject.toml using npm version " + version + " --no-git-tag-version");
}

await mkdir(new URL("../dist/", import.meta.url), { recursive: true });
await copyFile(
  new URL("../../../agent/src/providers/llm_providers.json", import.meta.url),
  new URL("../dist/llm_providers.json", import.meta.url),
);
const logo = await readFile(new URL("../../../frontend/public/favicon.svg", import.meta.url), "utf8");
// Keep the web favicon edge-to-edge. Dock icons share an 824 pt visible
// square on a 1024 pt canvas. Smaller Windows and Linux icons need less inset.
for (const [name, inset] of [["icon", 48], ["icon-mac", 100]]) {
  const size = 1024 - inset * 2;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024">
    <g transform="translate(${inset} ${inset}) scale(${size / 32})">
      ${logo.slice(logo.indexOf(">") + 1, logo.lastIndexOf("</svg>"))}
    </g>
  </svg>`;
  if (name === "icon-mac") {
    // Avoid decoding a 1024px installer image on the development launch path.
    const dock = new Resvg(svg, { fitTo: { mode: "width", value: 256 } }).render();
    await writeFile(new URL("../dist/dock.png", import.meta.url), dock.asPng());
  }
  const icon = new Resvg(svg).render();
  await writeFile(new URL(`../dist/${name}.png`, import.meta.url), icon.asPng());
}

// Build against the Node-API ABI, which is shared by Node and Electron.
if (process.platform === "darwin") {
  const { execFileSync } = await import("node:child_process");
  const { dirname, resolve } = await import("node:path");
  const { fileURLToPath } = await import("node:url");
  execFileSync("xcrun", ["clang", "-O2", "-Wall", "-Wextra", "-Werror",
    "native/backend-watchdog.c", "-o", "dist/backend-watchdog-mac"],
    { cwd: fileURLToPath(new URL("../", import.meta.url)), stdio: "inherit" });
  const include = resolve(dirname(process.execPath), "../include/node");
  execFileSync("xcrun", ["clang", "-bundle", "-undefined", "dynamic_lookup", "-framework", "Security",
    "-Wno-deprecated-declarations", "-DNAPI_VERSION=8", "-I", include,
    "native/keychain-ui.c", "-o", "dist/keychain-ui.node"],
    { cwd: fileURLToPath(new URL("../", import.meta.url)), stdio: "inherit" });
}
await copyFile(
  new URL("../src/workspace.html", import.meta.url),
  new URL("../dist/workspace.html", import.meta.url),
);
await copyFile(new URL("../src/phone.html", import.meta.url), new URL("../dist/phone.html", import.meta.url));
