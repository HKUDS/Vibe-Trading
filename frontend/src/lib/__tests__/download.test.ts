import { afterEach, expect, it, vi } from "vitest";
import { downloadBlob } from "../download";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function downloadEnvironment() {
  const revoke = vi.fn();
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = vi.fn(() => "blob:download");
    static revokeObjectURL = revoke;
  });
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  return { click, revoke };
}

it("downloads through an attached anchor and releases its URL after a click failure", () => {
  const { click, revoke } = downloadEnvironment();
  click.mockImplementation(function (this: HTMLAnchorElement) {
    expect(this.isConnected).toBe(true);
    expect(this.download).toBe("report.csv");
    expect(this.href).toBe("blob:download");
    throw new Error("click failed");
  });
  expect(() => downloadBlob(new Blob(["data"]), "report.csv")).toThrow("click failed");
  expect(document.querySelector('a[download="report.csv"]')).toBeNull();
  expect(revoke).toHaveBeenCalledWith("blob:download");
});

it("preserves the delayed release used by asynchronous report downloads", () => {
  vi.useFakeTimers();
  const { click, revoke } = downloadEnvironment();
  downloadBlob(new Blob(["data"]), "report.pdf", 1000);
  expect(click).toHaveBeenCalledTimes(1);
  expect(document.querySelector('a[download="report.pdf"]')).toBeNull();
  expect(revoke).not.toHaveBeenCalled();
  vi.advanceTimersByTime(999);
  expect(revoke).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  expect(revoke).toHaveBeenCalledWith("blob:download");
});
