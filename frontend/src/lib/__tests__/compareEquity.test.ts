import { expect, it } from "vitest";
import { compareEquity, windowChange } from "../compareEquity";

const point = (time: string, equity: number | string) => ({ time, equity, drawdown: 0 });

it("preserves gaps and indexes the earliest usable observation without mixing in cash", () => {
  const a = [point("2026-01-03", 15), point("2026-01-01", " "), point("2026-01-02", 10)];
  const b = [point("2026-01-01", 0), point("2026-01-02", "80")];
  expect(compareEquity(a, b, true)).toMatchObject({ connectLeft: false, connectRight: true, leftData: [null, 100, 150], rightData: [null, null, null] });
  expect(compareEquity(a, b, false).rightData).toEqual([0, 80, null]);
});

it("merges equivalent instants but keeps a daily date distinct and rejects conflicting samples", () => {
  const utc = "2026-01-02T00:00:00Z";
  const local = "2026-01-02T08:00:00+08:00";
  const { dates, leftData, rightData } = compareEquity(
    [point(utc, 6), point(local, 8), point("2026-01-02", 3)], [point(local, 5)], false,
  );
  expect(dates).toHaveLength(2);
  expect(leftData[dates.indexOf(utc)]).toBeNull();
  expect(rightData[dates.indexOf(utc)]).toBe(5);
  expect(leftData[dates.indexOf("2026-01-02")]).toBe(3);
});

it("keeps only unambiguous common closes and refuses an unfunded start", () => {
  const left = [point("2026-01-01", 0), point("2026-01-02", 2), point("2026-01-02", 3), point("2026-01-03", 5)];
  const right = [point("2026-01-01", 1), point("2026-01-02", 1), point("2026-01-03", 1), point("2026-01-04", 3)];
  const { pairs } = compareEquity(left, right, true);
  expect(pairs).toEqual(compareEquity(left, right, false).pairs);
  expect(pairs.map(p => p.time)).toEqual(["2026-01-01", "2026-01-03"]);
  expect(windowChange(pairs[0], pairs[1])).toBeNull();
});
