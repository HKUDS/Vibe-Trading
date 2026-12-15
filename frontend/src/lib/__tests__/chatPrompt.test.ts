import { describe, expect, it } from "vitest";
import { buildChatPrompt, deskPromptPrefix, promptExceedsLimit } from "../chatPrompt";

describe("chat request length", () => {
  it("includes attachment paths and counts Unicode code points", () => {
    const attachments = [{ filename: "研究.pdf", filePath: "uploads/研究.pdf" }];
    const prompt = buildChatPrompt("📈", attachments, false);
    const length = Array.from(prompt).length;
    expect(promptExceedsLimit(prompt, length)).toBe(false);
    expect(promptExceedsLimit(prompt, length - 1)).toBe(true);
    expect(prompt).toContain("uploads/研究.pdf");
  });
});

it("sends run_desk and recognizes both generations of stored prompts", () => {
  const current = buildChatPrompt("Research", [], true);
  const legacy = "[Swarm Team Mode] Use the swarm tool to assemble the best specialist team for this task. Auto-select the most appropriate preset.\n\nResearch";
  expect(current).toContain("run_desk");
  expect(current).not.toContain("swarm");
  for (const prompt of [current, legacy]) {
    expect(prompt.slice(deskPromptPrefix(prompt)?.length)).toBe("Research");
  }
  expect(deskPromptPrefix("Research")).toBeUndefined();
});
