import type { EquityPoint, RunData } from "@/lib/api";
import type { BarTimeMode } from "@/lib/barTime";

/** CSV blanks and JSON nulls denote unavailable observations. */
export function reportNumber(value: unknown): number | null {
  if (typeof value !== "number" && (typeof value !== "string" || !value.trim())) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

/** Display partial legacy rows without making them eligible for paper trading. */
export function reportMetrics(run: RunData): Record<string, number | null> | null {
  if (run.metrics) return run.metrics;
  const row = run.artifacts_metrics_csv?.[0];
  if (!row) return null;
  const fields = Object.entries(row).flatMap(([key, raw]) => {
    const value = reportNumber(raw);
    return value == null ? [] : [[key, value] as const];
  });
  return fields.length ? Object.fromEntries(fields) : null;
}

/** Resolve pre-trade capital from the card or the engine's cash-seeded returns. */
export function initialCapital(run: RunData): number | undefined {
  const cash = reportNumber(run.run_card?.backtest?.initial_cash);
  if (cash != null && cash > 0) return cash;
  const rows = run.artifacts_equity_csv;
  if (!rows?.length) return undefined;
  // The verified personal ledger has no ret column. Its total_return is
  // checked against the final close and initial cash by verify_ledger.
  const personal = run.run_card?.schema_version === "personal-v1";
  const close = reportNumber(personal ? rows[rows.length - 1].equity : rows[0].equity);
  const ret = reportNumber(personal ? run.run_card?.metrics?.total_return : rows[0].ret);
  if (close == null || ret == null || ret === -1) return undefined;
  const amount = close / (1 + ret);
  return Number.isFinite(amount) && amount > 0 ? amount : undefined;
}

/** Null explicitly selects backtest.metrics.effective_bars_per_year for mixed markets. */
export function annualisationBasis(run: RunData): number | undefined {
  const bars = run.run_card?.annualisation?.bars_per_year;
  if (bars !== null) return bars && Number.isFinite(bars) && bars > 0 ? bars : undefined;
  const rows = run.artifacts_equity_csv;
  if (!rows?.length) return undefined;
  const epoch = (row: Record<string, string>) => Date.parse((row.timestamp || row.time || "").replace(" ", "T"));
  const span = (epoch(rows[rows.length - 1]) - epoch(rows[0])) / 86_400_000;
  if (!Number.isFinite(span) || span < 0) return undefined;
  const effective = Math.floor(rows.length / (span >= 1 ? span / 365.25 : 1));
  return effective || undefined;
}

/** Use the engine's running peak for reports without a drawdown column. */
export function drawdownSeries(equity: Array<number | null>, initialCash?: number) {
  let peak = initialCash ?? -Infinity;
  return equity.map(value => {
    if (value == null) return null;
    peak = Math.max(peak, value);
    return peak > 0 ? value / peak - 1 : null;
  });
}

/** Equity row normalized to finite numbers, chronological order. */
export interface NormalizedEquityPoint {
  time: string;
  equity: number;
  drawdown: number;
}

/** Calendar-month return; null when not computable (gap month or bad base). */
export interface MonthlyReturn {
  year: number;
  /** 1-12 */
  month: number;
  ret: number | null;
}

export interface AnnualReturn {
  year: number;
  ret: number;
}

/** One drawdown episode detected by the running-peak algorithm. */
export interface DrawdownEpisode {
  peakTime: string;
  troughTime: string;
  recoveryTime: string | null;
  /** Negative fraction, e.g. -0.15 = -15%. */
  depth: number;
  peakToTroughDays: number | null;
  troughToRecoveryDays: number | null;
}

/** Highlight rectangle over the equity chart for one drawdown episode. */
export interface DrawdownZone {
  startTime: string;
  endTime: string;
  rank: number;
}

const DATE_ONLY = /^\d{4}-\d{2}-\d{2}$/;

/**
 * Safari-safe date parse: "YYYY-MM-DD HH:MM:SS" -> "YYYY-MM-DDTHH:MM:SS".
 *
 * A bare "YYYY-MM-DD" is specified to parse as UTC midnight while every getter
 * below (`getFullYear`, `getMonth`) reads local time, so west of UTC the whole
 * series shifts back a day and each month-boundary bar lands in the previous
 * month. Daily backtests write exactly that shape — pandas drops `00:00:00`
 * when every bar is midnight — so pin date-only input to local midnight, which
 * is also how the "YYYY-MM-DD HH:MM:SS" form already parses.
 */
function parseTime(time: string): Date | null {
  const normalized = DATE_ONLY.test(time) ? `${time}T00:00:00` : time.replace(" ", "T");
  const d = new Date(normalized);
  return Number.isNaN(d.getTime()) ? null : d;
}

function calendarPeriod(time: string, mode: BarTimeMode) {
  const date = parseTime(time);
  if (!date) return null;
  // An offset timestamp already carries the exchange's calendar date.
  if (mode === "exchange" && /^\d{4}-\d{2}-\d{2}[T ]/.test(time)) {
    return { year: Number(time.slice(0, 4)), month: Number(time.slice(5, 7)) };
  }
  return { year: date.getFullYear(), month: date.getMonth() + 1 };
}

/**
 * Normalize equity rows from either the full `artifacts_equity_csv` payload
 * (string rows keyed timestamp/equity/drawdown) or the capped `equity_curve`
 * (EquityPoint[]). Drops rows with missing time or non-finite equity,
 * preserves input order unless it is visibly reversed (defensive sort).
 */
export function normalizeEquitySeries(
  input: Array<Record<string, string>> | EquityPoint[] | undefined | null,
  initialCash?: number,
): NormalizedEquityPoint[] {
  if (!input || input.length === 0) return [];
  const out: NormalizedEquityPoint[] = [];
  for (const row of input) {
    const rec = row as Record<string, unknown>;
    const rawTime = rec.time ?? rec.timestamp;
    const time = rawTime == null ? "" : String(rawTime).trim();
    if (!time) continue;
    const equity = reportNumber(rec.equity);
    if (equity == null) continue;
    const dd = reportNumber(rec.drawdown);
    out.push({ time, equity, drawdown: dd ?? NaN });
  }
  if (out.length >= 2) {
    const first = parseTime(out[0].time);
    const last = parseTime(out[out.length - 1].time);
    if (first && last && first.getTime() > last.getTime()) {
      out.sort((a, b) => {
        const da = parseTime(a.time)?.getTime() ?? Number.POSITIVE_INFINITY;
        const db = parseTime(b.time)?.getTime() ?? Number.POSITIVE_INFINITY;
        return da - db;
      });
    }
  }
  // Options reports contain closes without a drawdown column.
  if (out.some(point => Number.isNaN(point.drawdown))) {
    const derived = drawdownSeries(out.map(point => point.equity), initialCash);
    out.forEach((point, i) => {
      if (Number.isNaN(point.drawdown)) point.drawdown = derived[i] ?? NaN;
    });
  }
  return out;
}

/**
 * Tearsheet monthly returns: group by calendar month, return =
 * lastEquityOfMonth / prevMonthLastEquity - 1. Start at pre-trade cash when
 * recorded, otherwise at the first close. Calendar months strictly between the
 * first and last populated month are emitted with ret: null when empty or when
 * the prior calendar month has no data / a non-positive base. No padding
 * before the first or after the last populated month.
 */
export function computeMonthlyReturns(
  points: NormalizedEquityPoint[], initialCash?: number, mode: BarTimeMode = "local",
): MonthlyReturn[] {
  if (points.length === 0) return [];
  const monthEnd = new Map<number, number>();
  let firstIdx: number | null = null;
  let lastIdx: number | null = null;
  let seriesBase = initialCash;
  for (const p of points) {
    const period = calendarPeriod(p.time, mode);
    if (!period) continue;
    if (seriesBase === undefined) seriesBase = p.equity;
    const idx = period.year * 12 + period.month - 1;
    monthEnd.set(idx, p.equity);
    if (firstIdx === null || idx < firstIdx) firstIdx = idx;
    if (lastIdx === null || idx > lastIdx) lastIdx = idx;
  }
  if (firstIdx === null || lastIdx === null) return [];
  const result: MonthlyReturn[] = [];
  for (let idx = firstIdx; idx <= lastIdx; idx += 1) {
    const year = Math.floor(idx / 12);
    const month = (idx % 12) + 1;
    const endEquity = monthEnd.get(idx);
    if (endEquity === undefined) {
      result.push({ year, month, ret: null });
      continue;
    }
    const base = idx === firstIdx ? seriesBase : monthEnd.get(idx - 1);
    if (base === undefined || !Number.isFinite(base) || base <= 0 || !Number.isFinite(endEquity)) {
      result.push({ year, month, ret: null });
    } else {
      result.push({ year, month, ret: endEquity / base - 1 });
    }
  }
  return result;
}

/**
 * Tearsheet annual returns: return = lastEquityOfYear / prevYearLastEquity - 1.
 * The first year starts at pre-trade cash when known, else the first close. Years
 * whose current or prior calendar-year end is missing, or whose base is
 * non-positive, are skipped entirely.
 */
export function computeAnnualReturns(
  points: NormalizedEquityPoint[], initialCash?: number, mode: BarTimeMode = "local",
): AnnualReturn[] {
  if (points.length === 0) return [];
  const yearEnd = new Map<number, number>();
  let seriesBase = initialCash;
  for (const p of points) {
    const period = calendarPeriod(p.time, mode);
    if (!period) continue;
    if (seriesBase === undefined) seriesBase = p.equity;
    yearEnd.set(period.year, p.equity);
  }
  if (yearEnd.size === 0) return [];
  const years = [...yearEnd.keys()].sort((a, b) => a - b);
  const result: AnnualReturn[] = [];
  for (let i = 0; i < years.length; i += 1) {
    const year = years[i];
    const endEquity = yearEnd.get(year);
    const base = i === 0 ? seriesBase : yearEnd.get(year - 1);
    if (
      endEquity === undefined || !Number.isFinite(endEquity)
      || base === undefined || !Number.isFinite(base) || base <= 0
    ) {
      continue;
    }
    result.push({ year, ret: endEquity / base - 1 });
  }
  return result;
}

function daySpan(fromTime: string, toTime: string): number | null {
  const from = parseTime(fromTime);
  const to = parseTime(toTime);
  if (!from || !to) return null;
  return Math.round((to.getTime() - from.getTime()) / 86_400_000);
}

/**
 * Top-N drawdown episodes via the running-peak algorithm. An episode starts at
 * the first bar below the running peak (peakTime = the peak bar's time), ends
 * when equity >= the episode's peak level (recoveryTime = that bar's time), or
 * stays open (recoveryTime = null) if the series ends mid-episode.
 * Depth = trough/peak - 1. Sorted deepest first, capped at n.
 */
export function computeTopDrawdowns(points: NormalizedEquityPoint[], n = 5, initialCash?: number): DrawdownEpisode[] {
  if (!points.length || n <= 0) return [];
  const episodes: DrawdownEpisode[] = [];
  let peakEquity = initialCash ?? Number.NEGATIVE_INFINITY;
  // The first bar contains both the opening cash and the first observed close.
  let peakTime = points[0].time;
  let inEpisode = false;
  let epPeak = 0;
  let epPeakTime = "";
  let trough = 0;
  let troughTime = "";

  const closeEpisode = (recoveryTime: string | null) => {
    const depth = epPeak > 0 ? trough / epPeak - 1 : 0;
    episodes.push({
      peakTime: epPeakTime,
      troughTime,
      recoveryTime,
      depth,
      peakToTroughDays: daySpan(epPeakTime, troughTime),
      troughToRecoveryDays: recoveryTime ? daySpan(troughTime, recoveryTime) : null,
    });
    inEpisode = false;
  };

  for (const p of points) {
    if (p.equity > peakEquity) {
      peakEquity = p.equity;
      peakTime = p.time;
    }
    if (p.equity < peakEquity) {
      if (!inEpisode) {
        inEpisode = true;
        epPeak = peakEquity;
        epPeakTime = peakTime;
        trough = p.equity;
        troughTime = p.time;
      } else if (p.equity < trough) {
        trough = p.equity;
        troughTime = p.time;
      }
    } else if (inEpisode && p.equity >= epPeak) {
      closeEpisode(p.time);
    }
  }
  if (inEpisode) closeEpisode(null);

  episodes.sort((a, b) => a.depth - b.depth);
  return episodes.slice(0, n);
}

/** Map episodes to equity-chart zones; unrecovered episodes run to lastTime. */
export function toDrawdownZones(episodes: DrawdownEpisode[], lastTime: string): DrawdownZone[] {
  return episodes.map((ep, i) => ({
    startTime: ep.peakTime,
    endTime: ep.recoveryTime ?? lastTime,
    rank: i + 1,
  }));
}
