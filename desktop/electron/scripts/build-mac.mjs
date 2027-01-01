// Local builds are ad-hoc signed. A distributable build must pass Apple's
// checks with the explicitly selected Developer ID team, including a ticket.
import { execFileSync } from "node:child_process";
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const pkg = JSON.parse(readFileSync(path.join(root, "package.json"), "utf8"));
const mode = process.argv[2];
if (process.platform !== "darwin" || !["local", "release"].includes(mode)) {
  throw Error("Run build-mac.mjs local or release on macOS");
}
const release = mode === "release";
const team = process.env.APPLE_TEAM_ID;
if (release && (!team || !/^[A-Z0-9]{10}$/.test(team))) throw Error("Set APPLE_TEAM_ID for a Developer ID release");
if (release && process.env.CSC_IDENTITY_AUTO_DISCOVERY === "false") throw Error("Release signing is disabled");
const out = release ? "release/distribution" : process.argv.includes("--review") ? "release/review/inset" : "release/local";
const build = args => execFileSync(path.join(root, "node_modules/.bin/electron-builder"), args, {
  cwd: root, stdio: "inherit",
  env: release ? process.env : {
    ...process.env, CSC_IDENTITY_AUTO_DISCOVERY: "false", CSC_LINK: undefined, CSC_KEY_PASSWORD: undefined,
    CSC_NAME: undefined, CSC_FOR_PULL_REQUEST: "true", // ad-hoc only, never import a signing identity
  },
});
const options = ["--publish", "never", "--config.directories.output=" + out,
  "--config.forceCodeSigning=true", "--config.mac.identity=" + (release ? team : "-"),
  "--config.mac.notarize=" + release];
// In local builds preserve the embedded Python runtime's vendor signatures.
// Its files are sealed by the enclosing bundle. Distribution signs nested code.
if (!release) options.push("--config.mac.timestamp=none", "--config.mac.signIgnore=/Contents/Resources/backend/");
if (process.argv[3] !== "--existing") build(["--mac", "dir", ...options]);
const folder = process.arch === "x64" ? "mac" : "mac-" + process.arch;
const bundle = path.join(root, out, folder, pkg.build.productName + ".app");
const run = (command, args) => execFileSync(command, args, { stdio: "inherit" });
run("/usr/bin/codesign", ["--verify", "--deep", "--strict", "-R",
  '=identifier "' + pkg.build.appId + '"' + (release
    ? ' and anchor apple generic and certificate leaf[subject.OU] = "' + team + '" and certificate leaf[field.1.2.840.113635.100.6.1.13] exists'
    : ""), bundle]);
if (release) {
  run("/usr/bin/xcrun", ["stapler", "validate", bundle]);
  run("/usr/sbin/spctl", ["--assess", "--type", "execute", bundle]);
}
build(["--mac", "dmg", "--prepackaged", bundle, ...options]);
const dmg = pkg.build.artifactName.replace("${version}", pkg.version)
  .replace("${arch}", process.arch).replace("${ext}", "dmg");
if (!readdirSync(path.join(root, out)).includes(dmg)) throw Error("Missing macOS disk image");
run("/usr/bin/hdiutil", ["verify", path.join(root, out, dmg)]);
