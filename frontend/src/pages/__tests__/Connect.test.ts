import { expect, it } from "vitest";
import { workspaceOrigin } from "../Connect";

it("stores only a trusted address format without a path, query or credentials", () => {
  expect(workspaceOrigin(" https://Research.example:443/ ")).toBe("https://research.example");
  expect(workspaceOrigin("http://[::1]:8899")).toBe("http://[::1]:8899");
  for (const input of ["http://example.org", "https://a@b", "https://a/#key", "https://a?x", "https://a/abc", "javascript:alert(1)", "https://a:99999"]) {
    expect(workspaceOrigin(input)).toBeUndefined();
  }
});
