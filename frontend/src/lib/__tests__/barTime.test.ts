import { afterEach, describe, expect, it, vi } from "vitest";
import { formatReportTime, compareBarTimes, formatBarTime, getBarTimeMode, setBarTimeMode } from "../barTime";

describe("formatBarTime", () => {
  const aShareOpen = "2026-01-05T09:30:00+08:00";
  const usOpen = "2026-01-05T09:30:00-05:00";

  it("shows an intraday bar on the viewer's clock by default", () => {
    expect(formatBarTime(aShareOpen, "local", "Asia/Shanghai")).toBe("2026-01-05 09:30");
    expect(formatBarTime(aShareOpen, "local", "America/New_York")).toBe("2026-01-04 20:30");
    // A Beijing viewer sees the New York open at 22:30.
    expect(formatBarTime(usOpen, "local", "Asia/Shanghai")).toBe("2026-01-05 22:30");
  });

  it("keeps the exchange wall clock and names its offset in exchange mode", () => {
    expect(formatBarTime(aShareOpen, "exchange")).toBe("2026-01-05 09:30 UTC+8");
    expect(formatBarTime(usOpen, "exchange")).toBe("2026-01-05 09:30 UTC-5");
    expect(formatBarTime("2026-01-05T14:30:00+00:00", "exchange")).toBe("2026-01-05 14:30 UTC");
    expect(formatBarTime("2026-01-05T09:15:00+05:30", "exchange")).toBe("2026-01-05 09:15 UTC+5:30");
  });

  it("accepts the space-separated form the engine writes in CSVs", () => {
    expect(formatBarTime("2026-01-05 09:30:00+08:00", "local", "UTC")).toBe("2026-01-05 01:30");
  });

  it("never converts a session date or a time without an offset", () => {
    expect(formatBarTime("2026-01-05", "local", "America/New_York")).toBe("2026-01-05");
    expect(formatBarTime("2026-01-05 09:30:00", "local", "America/New_York")).toBe("2026-01-05 09:30:00");
  });
});

describe("compareBarTimes", () => {
  it("orders bars on different exchange clocks by instant", () => {
    const shanghai = "2026-01-05T09:30:00+08:00"; // 01:30Z
    const london = "2026-01-05T08:00:00+00:00"; // 08:00Z
    expect(compareBarTimes(shanghai, london)).toBeLessThan(0);
    expect(["2026-01-05T08:00:00+00:00", shanghai].sort(compareBarTimes)[0]).toBe(shanghai);
  });

  it("keeps string order for session dates", () => {
    expect(compareBarTimes("2026-01-05", "2026-01-06")).toBeLessThan(0);
  });
});

describe("bar time mode", () => {
  afterEach(() => setBarTimeMode("local"));

  it("keeps the selected display in memory if the preference cannot be saved", () => {
    const blocked = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Storage denied", "SecurityError");
    });
    try {
      setBarTimeMode("exchange");
      expect(getBarTimeMode()).toBe("exchange");
    } finally {
      blocked.mockRestore();
    }
  });

  it("reads a changed preference from another tab", () => {
    const key = "vibe-trading.barTimeMode";
    localStorage.setItem(key, "exchange");
    window.dispatchEvent(new StorageEvent("storage", { key }));
    expect(getBarTimeMode()).toBe("exchange");
    localStorage.removeItem(key);
    window.dispatchEvent(new StorageEvent("storage", { key }));
    expect(getBarTimeMode()).toBe("local");
  });

  it("defaults to the viewer's clock and persists a switch", () => {
    expect(getBarTimeMode()).toBe("local");
    setBarTimeMode("exchange");
    expect(getBarTimeMode()).toBe("exchange");
  });
});

it("keeps a declared daily session separate from an intraday instant", () => {
  const value = "2026-01-05T00:00:00+08:00";
  expect(formatReportTime(value, "local", true)).toBe("2026-01-05");
  expect(formatReportTime(value, "exchange", false)).toBe(formatBarTime(value, "exchange"));
});
