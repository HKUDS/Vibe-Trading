// Run after the fixture test in desk-browser.config.ts. Chrome uses an isolated
// profile and offline snapshots. No app server, API, or browser extension is needed.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const [snapshots, mode] = process.argv.slice(2);
assert(snapshots, "Pass the directory containing the offline Desk snapshots.");
const profile = mkdtempSync(join(tmpdir(), "desk-browser-profile-"));
const chrome = spawn(process.env.DESK_CHROME ?? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", [
  "--headless", "--disable-gpu", "--no-first-run", "--disable-background-networking",
  "--disable-component-update", "--disable-domain-reliability", "--disable-sync",
  "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND", "--remote-debugging-pipe",
  "--user-data-dir=" + profile, "about:blank",
], { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] });

let buffer = "";
let count = 0;
let browserFailure;
const callbacks = new Map();
chrome.on("error", (error) => {
  browserFailure = error;
  for (const callback of callbacks.values()) callback({ error: error.message });
});
chrome.stdio[4].setEncoding("utf8");
chrome.stdio[4].on("data", (chunk) => {
  buffer += chunk;
  for (let end = buffer.indexOf("\0"); end !== -1; end = buffer.indexOf("\0")) {
    const message = JSON.parse(buffer.slice(0, end));
    buffer = buffer.slice(end + 1);
    callbacks.get(message.id)?.(message);
  }
});

function call(method, params = {}, sessionId) {
  if (browserFailure) return Promise.reject(browserFailure);
  return new Promise((resolve, reject) => {
    const id = ++count;
    const timeout = setTimeout(() => {
      callbacks.delete(id);
      reject(new Error(`Chrome did not respond to ${method}`));
    }, 7000);
    callbacks.set(id, (message) => {
      clearTimeout(timeout);
      callbacks.delete(id);
      if (message.error) reject(new Error(JSON.stringify(message.error)));
      else resolve(message.result);
    });
    chrome.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + "\0");
  });
}

const failures = [];
function check(name, test) {
  try {
    test();
    console.log(`PASS ${name}`);
  } catch (error) {
    failures.push(name);
    console.error(`FAIL ${name}: ${error.message}`);
  }
}

try {
  const { targetInfos } = await call("Target.getTargets");
  const { sessionId } = await call("Target.attachToTarget", { targetId: targetInfos[0].targetId, flatten: true });
  const invoke = (method, params) => call(method, params, sessionId);
  const { frameId } = await invoke("Page.navigate", { url: "data:text/html,<html><body></body></html>" });
  await invoke("Runtime.evaluate", { expression: "document.URL" });

  async function show(fixture, width) {
    const html = readFileSync(join(snapshots, fixture + ".html"), "utf8")
      .replace(/url\("file:[^)]+\)/g, "none")
      .replace("</head>", "<style>*{transition:none!important;animation:none!important}</style></head>");
    await invoke("Page.setDocumentContent", { frameId, html });
    await invoke("Emulation.setDeviceMetricsOverride", {
      width, height: width === 375 ? 812 : 950, deviceScaleFactor: 1, mobile: false,
    });
  }

  async function evaluate(fn) {
    const response = await invoke("Runtime.evaluate", { expression: `(${fn})()`, returnByValue: true, awaitPromise: true });
    if (response.exceptionDetails) throw new Error(response.exceptionDetails.exception?.description);
    return response.result.value;
  }

  async function screenshot(name) {
    const { data } = await invoke("Page.captureScreenshot", { format: "png" });
    writeFileSync(join(snapshots, name + ".png"), Buffer.from(data, "base64"));
  }

  for (const [lang, width] of [["en", 768], ["en", 1440], ["ar", 375], ["ar", 768], ["ar", 1440], ["fa", 375], ["fa", 768], ["fa", 1440]]) {
    await show(`${lang}-light-desk`, width);
    const geometry = await evaluate(async () => {
      await document.fonts.ready;
      const form = document.querySelector("#desk-plan");
      const [target, cutoff] = form.querySelectorAll("input");
      function rect(element) {
        const { left, right, top, bottom, width } = element.getBoundingClientRect();
        return { left, right, top, bottom, width };
      }
      return {
        dir: document.documentElement.dir,
        visibleWidth: document.documentElement.clientWidth,
        form: rect(form), target: rect(target), cutoff: rect(cutoff),
        aside: rect(document.querySelector("#root aside, body > div > div > aside")),
        main: rect(document.querySelector("#main")),
      };
    });
    console.log(JSON.stringify({ lang, width, ...geometry }));
    if (lang === "en" && width === 768) {
      check("#10 date input occupies a full row at 768px", () => {
        assert(geometry.cutoff.top >= geometry.target.bottom);
        assert(Math.abs(geometry.cutoff.width - geometry.form.width) <= 1);
      });
    }
    if (lang === "en" && width === 1440) {
      check("#10 wide plan retains two columns", () => {
        assert(Math.abs(geometry.cutoff.top - geometry.target.top) <= 1);
        assert(geometry.cutoff.width < geometry.form.width);
      });
    }
    if (lang !== "en") {
      check(`#11 ${lang} sidebar at inline start (right) at ${width}px`, () => {
        assert.equal(geometry.dir, "rtl");
        assert(geometry.aside.width > 0);
        assert(Math.abs(geometry.aside.right - geometry.visibleWidth) <= 1);
        assert(geometry.aside.left >= geometry.main.right - 1);
      });
    }
    if (!mode && width === 768) await screenshot(`${lang}-768-desk`);
  }
  if (!mode) {
    for (const fixture of ["en-navigation-blocker", "en-version-conflict"]) {
      await show(fixture, 1100);
      await screenshot(fixture);
    }
  }
  assert.deepEqual(failures, [], "Desk layout regression");
} finally {
  chrome.kill();
}
