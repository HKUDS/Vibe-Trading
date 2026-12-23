import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { MAX_ISO_DATE, MAX_ISO_DATETIME } from "../dateInput";

function walkTsxFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === "__tests__") continue;
      out.push(...walkTsxFiles(full));
    } else if (entry.name.endsWith(".tsx")) {
      out.push(full);
    }
  }
  return out;
}

describe("date input year ceiling", () => {
  it("uses valid four-digit ISO upper bounds", () => {
    expect(MAX_ISO_DATE).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(MAX_ISO_DATETIME).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/);
  });

  it("sets a non-empty max attribute on every frontend date and datetime-local input", () => {
    const srcDir = path.resolve(__dirname, "../..");
    const missing: string[] = [];
    const inputTagRe = /<input\b[\s\S]*?\/>/g;
    const dateTypeRe = /\btype=(?:["'](?:date|datetime-local)["']|\{[^}]*["'](?:date|datetime-local)["'][^}]*\})/;
    const maxAttrRe = /(?:^|\s)max=/;
    const emptyFallbackRe = /(?:^|\s)max=\{[^}]*\|\|\s*undefined\s*\}/;

    for (const file of walkTsxFiles(srcDir)) {
      const content = readFileSync(file, "utf8");
      for (const match of content.matchAll(inputTagRe)) {
        const tag = match[0];
        if (dateTypeRe.test(tag) && (!maxAttrRe.test(tag) || emptyFallbackRe.test(tag))) {
          missing.push(`${path.relative(srcDir, file)}: ${tag.replace(/\s+/g, " ")}`);
        }
      }
    }

    expect(missing).toEqual([]);
  });
});
