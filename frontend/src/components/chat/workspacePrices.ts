import { marketRead } from "./marketReads";
import { createContext } from "react";
import { request } from "@/lib/api";

export type Bar = { trade_date: string; close: number; candle?: { open: number; high: number; low: number } };
export type Curve = { symbol: string; bars: Bar[]; refreshDays?: number; basis?: string; currency?: string; adjustment?: string };
export const OpenChart = createContext<((curve: Curve) => void) | null>(null);

function quote(rows: unknown, start: string, end: string) {
  if (!Array.isArray(rows) || !rows.length) return;
  const bars: Bar[] = [];
  for (const row of rows) {
    const day = typeof row?.trade_date === "string" && row.trade_date.replace(/T00:00:00$/, "");
    if (!day || !/^\d{4}-\d{2}-\d{2}$/.test(day) || day < start || day > end ||
      (bars.length && day <= bars[bars.length - 1].trade_date) || !Number.isFinite(row.close) || row.close <= 0) return;
    const { open, high, low, close } = row;
    const valid = [open, high, low].every(Number.isFinite) && low > 0 &&
      low <= Math.min(open, close) && high >= Math.max(open, close);
    bars.push({ trade_date: day, close, candle: valid ? { open, high, low } : undefined });
  }
  return bars;
}

export async function dailyCloses(codes: string[], days: number, signal: AbortSignal, cache?: "overview" | "refresh") {
  const now = new Date();
  const end = now.toISOString().slice(0, 10);
  now.setUTCDate(now.getUTCDate() - days);
  const start = now.toISOString().slice(0, 10);
  type Metadata = { source?: string; quote_currency?: string; adjustment?: string };
  const body = JSON.stringify({ codes, interval: "1D", start_date: start, end_date: end });
  return marketRead(body, signal, async shared => {
    const { data } = await request<{ data: Record<string, unknown> & { _provenance?: Record<string, Metadata> } }>("/data/bars", {
      signal: shared, method: "POST", body,
    });
    const result: Record<string, Curve> = Object.create(null);
    for (const symbol of codes) {
      const bars = quote(data[symbol], start, end);
      const meta = data._provenance?.[symbol];
      const basis = [meta?.source, meta?.quote_currency].filter(Boolean).join(" · ");
      if (bars) result[symbol] = { symbol, bars, refreshDays: days, basis, currency: meta?.quote_currency, adjustment: meta?.adjustment };
    }
    return result;
  }, cache, result => codes.every(code => result[code]?.bars.length >= 2));
}
