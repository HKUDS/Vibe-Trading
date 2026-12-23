import type { EquityPoint } from "./api";
import { barInstant, compareBarTimes } from "./barTime";
import { reportNumber } from "./tearsheet";

/** Preserve both calendars. Only offset-bearing timestamps are joined by instant. */
export function compareEquity(left: EquityPoint[], right: EquityPoint[], rebase: boolean) {
  const labels = new Map<number | string, string>();
  function samples(curve: EquityPoint[]) {
    const values = new Map<number | string, number | null>();
    for (const point of curve) {
      const time = point.time?.trim();
      if (!time) continue;
      const key = barInstant(time) ?? time;
      if (!labels.has(key)) labels.set(key, time);
      const value = reportNumber(point.equity);
      values.set(key, values.has(key) && values.get(key) !== value ? null : value);
    }
    return values;
  }
  const a = samples(left);
  const b = samples(right);
  const axis = [...labels].sort((x, y) => compareBarTimes(x[1], y[1]));
  function series(values: ReturnType<typeof samples>) {
    const raw = axis.map(([key]) => values.get(key) ?? null);
    if (!rebase) return raw;
    const base = raw.find(value => value !== null);
    return raw.map(value => {
      if (value === null || base == null || base <= 0) return null;
      const indexed = value / base * 100;
      return Number.isFinite(indexed) ? indexed : null;
    });
  }
  return {
    dates: axis.map(([, time]) => time),
    leftData: series(a), rightData: series(b),
    // Bridge dates unique to the other calendar only if our own samples are complete.
    connectLeft: !Array.from(a.values()).includes(null),
    connectRight: !Array.from(b.values()).includes(null),
  };
}

export interface PairedEquity {
  time: string;
  a: number;
  b: number;
}

/** A change needs two comparable observations. The chart retains all sessions. */
export function alignEquity(left: EquityPoint[], right: EquityPoint[]) {
  const { dates, leftData, rightData } = compareEquity(left, right, false);
  return dates.flatMap((time, index) => {
    const a = leftData[index], b = rightData[index];
    return a === null || b === null ? [] : [{ time, a, b }];
  });
}

export function windowChange(start: PairedEquity, end: PairedEquity) {
  if (start.a <= 0 || start.b <= 0) return null;
  const a = end.a / start.a - 1;
  const b = end.b / start.b - 1;
  const gap = (b - a) * 100;
  return Number.isFinite(gap) ? { a, b, gap } : null;
}
