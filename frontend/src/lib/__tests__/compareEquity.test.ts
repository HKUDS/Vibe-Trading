import { expect, it } from "vitest";
import { compareEquity } from "../compareEquity";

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
