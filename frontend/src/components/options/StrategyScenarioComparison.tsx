import { downloadBlob } from "@/lib/download";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type {
  OptionsPayoffRequest,
  OptionsPayoffResponse,
  OptionsStrategyCompareRequest,
  OptionsStrategyCompareResponse,
} from "@/lib/options";
import { OptionsScenarioMatrix } from "@/components/charts/OptionsScenarioMatrix";
import { ScenarioInspector } from "@/components/options/ScenarioInspector";
import {
  buildOptionsStrategyComparisonCsv,
  buildOptionsStrategyComparisonJson,
} from "@/lib/optionsComparisonExport";

const comparisonKey = (index: number) => `strategy-${index}`;

type Props = { request: OptionsPayoffRequest; payoff: OptionsPayoffResponse };

function selectPair(payoff: OptionsPayoffResponse, baseline: number, target: number): OptionsStrategyCompareResponse | null {
  const rows = [payoff, ...(payoff.alternatives ?? [])];
  const base = rows[baseline];
  const other = rows[target];
  if (base?.status !== "ok" || other?.status !== "ok" || !base.summary || !other.summary) return null;
  const a = base.expiry_curve, b = other.expiry_curve;
  const x = base.scenario_grid, y = other.scenario_grid;
  if (!a || !b || !x || !y) return null;
  const validRow = (values: number[] | undefined, n: number) =>
    Array.isArray(values) && values.length === n && values.every(Number.isFinite);
  const same = (left: number[], right: number[]) =>
    Array.isArray(left) && left.length > 0 && validRow(right, left.length)
    && left.every((value, i) => value === right[i]);
  // Older saved analyses may have independently chosen strike bounds.
  if (!same(a.spot, b.spot) || !same(a.spot, x.spot) || !same(a.spot, y.spot)
      || !same(x.iv_values, y.iv_values)) return null;
  const validGrid = (values: number[][] | undefined) =>
    Array.isArray(values) && values.length === x.iv_values.length
    && values.every(row => validRow(row, a.spot.length));
  if (![a, b].every(curve => validRow(curve.pnl, a.spot.length))
      || ![x, y].every(grid => validGrid(grid.pnl))) return null;
  const left = comparisonKey(baseline), right = comparisonKey(target);
  const subtract = (values: number[], reference: number[]) =>
    values.map((value, i) => Number((value - reference[i]).toFixed(6)));
  const selected = payoff.comparison?.baseline_index === baseline;
  if (selected && (
    (b.delta_to_baseline !== undefined && !validRow(b.delta_to_baseline, a.spot.length))
    || (y.delta_to_baseline !== undefined && !validGrid(y.delta_to_baseline))
  )) return null;
  const expiryDelta = selected && b.delta_to_baseline ? b.delta_to_baseline : subtract(b.pnl, a.pnl);
  const scenarioDelta = selected && y.delta_to_baseline ? y.delta_to_baseline : y.pnl.map((row, i) => subtract(row, x.pnl[i]));
  const strategies = [{ name: left, summary: base.summary }, { name: right, summary: other.summary }];
  if (baseline > target) strategies.reverse();
  return {
    status: "ok", strategies, limitations: payoff.limitations,
    comparison: { baseline_index: baseline > target ? 1 : 0, baseline_name: left },
    expiry_curve: {
      spot: a.spot, pnl: { [left]: a.pnl, [right]: b.pnl },
      delta_to_baseline: { [left]: a.pnl.map(() => 0), [right]: expiryDelta },
    },
    scenario_grid: {
      spot: x.spot, iv_values: x.iv_values, pnl: { [left]: x.pnl, [right]: y.pnl },
      delta_to_baseline: { [left]: x.pnl.map(row => row.map(() => 0)), [right]: scenarioDelta },
    },
  };
}

export function StrategyScenarioComparison(props: Props) {
  if (!props.request.alternatives?.length) return null;
  return <ComparisonPairs {...props} />;
}

function ComparisonPairs({ request, payoff }: Props) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [baselineIndex, setBaselineIndex] = useState(request.baseline_index ?? 0);
  const [targetIndex, setTargetIndex] = useState(1);
  const [error, setError] = useState<string | null>(null);

  const strategies = useMemo(() => [
    { name: (request.label ?? t("options.comparison.current")).trim(), legs: request.legs },
    ...(request.alternatives ?? []).map((item) => ({ name: item.label.trim(), legs: item.legs })),
  ], [request, t]);

  const baseline = Math.min(baselineIndex, strategies.length - 1);
  let target = Math.min(targetIndex, strategies.length - 1);
  if (target === baseline) target = baseline === 0 ? 1 : 0;
  const compareRequest = useMemo<OptionsStrategyCompareRequest>(() => {
    const order = [baseline, target].sort((a, b) => a - b);
    return {
      strategies: order.map((index) => ({
        name: comparisonKey(index),
        legs: strategies[index].legs,
      })),
      baseline_index: order.indexOf(baseline),
      entry_spot: request.entry_spot,
      expiry_days: request.expiry_days,
      risk_free_rate: request.risk_free_rate,
      volatility: request.volatility,
      multiplier: request.multiplier,
      ...(request.underlying_qty ? { underlying_qty: request.underlying_qty } : {}),
      commission_rate: request.commission_rate,
      spot_min: request.spot_min,
      spot_max: request.spot_max,
      spot_points: request.spot_points ?? 121,
      scenario_iv_values: request.scenario_iv_values,
    };
  }, [baseline, request, strategies, target]);
  const result = useMemo(() => open ? selectPair(payoff, baseline, target) : null, [open, payoff, baseline, target]);
  const baselineName = strategies[baseline].name;
  const targetName = strategies[target].name;
  const targetKey = comparisonKey(target);
  const grid = result?.scenario_grid;
  const rawGrid = grid?.pnl[targetKey];
  const deltaGrid = grid?.delta_to_baseline[targetKey];

  const exportComparison = (format: "json" | "csv") => {
    if (!result) return;
    setError(null);
    try {
      const context = {
        source_request: request,
        baseline_label: baselineName,
        target_label: targetName,
        target_key: targetKey,
      };
      const json = format === "json";
      const content = json
        ? buildOptionsStrategyComparisonJson(compareRequest, result, context)
        : buildOptionsStrategyComparisonCsv(compareRequest, result, context);
      const blob = new Blob([content], { type: json ? "application/json;charset=utf-8" : "text/csv;charset=utf-8" });
      downloadBlob(blob, `options-strategy-comparison.${format}`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t("options.errorGeneric"));
    }
  };

  return (
    <section className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
      <button
        type="button"
        aria-expanded={open}
        className="text-sm font-semibold"
        onClick={() => setOpen((value) => !value)}
      >
        {t("options.scenario.title")}
      </button>
      {open && (
        <div className="mt-3">
          <p className="text-xs text-muted-foreground">{t("options.comparison.scenarioBasis")}</p>
          <div className="my-3 flex flex-wrap gap-3 text-sm">
            <label className="flex items-center gap-2">
              {t("options.comparison.baseline")}
              <select
                aria-label={t("options.comparison.baseline")}
                className="rounded border bg-background px-2 py-1"
                value={baseline}
                onChange={(event) => { setError(null); setBaselineIndex(Number(event.target.value)); }}
              >
                {strategies.map((strategy, index) => <option key={`${strategy.name}-${index}`} value={index}>{strategy.name}</option>)}
              </select>
            </label>
            <label className="flex items-center gap-2">
              {t("options.comparison.alternative")}
              <select
                aria-label={t("options.comparison.alternative")}
                className="rounded border bg-background px-2 py-1"
                value={target}
                onChange={(event) => { setError(null); setTargetIndex(Number(event.target.value)); }}
              >
                {strategies.map((strategy, index) => <option key={`${strategy.name}-${index}`} value={index}>{strategy.name}</option>)}
              </select>
            </label>
          </div>
          {(!result || error) && <p role="alert" className="text-sm text-danger">{error ?? t("options.comparison.incompleteGrid")}</p>}
          {result && grid && rawGrid && deltaGrid && (
            <>
              <div data-testid="comparison-export" className="mb-3 flex gap-2">
                <button type="button" className="rounded-md border px-2 py-1 text-xs text-muted-foreground hover:text-foreground" onClick={() => exportComparison("json")}>
                  {t("options.exportJson")}
                </button>
                <button type="button" className="rounded-md border px-2 py-1 text-xs text-muted-foreground hover:text-foreground" onClick={() => exportComparison("csv")}>
                  {t("options.exportCsv")}
                </button>
              </div>
              <ScenarioInspector grid={{ iv_values: grid.iv_values, spot: grid.spot, pnl: rawGrid, delta_to_baseline: deltaGrid }} />
              <div className="grid gap-4 xl:grid-cols-2">
                <div data-testid="scenario-raw">
                  <h3 className="mb-2 text-sm font-medium">{t("options.scenario.pnl")}: {targetName}</h3>
                  <OptionsScenarioMatrix grid={{ iv_values: grid.iv_values, spot: grid.spot, pnl: rawGrid }} />
                </div>
                <div data-testid="scenario-delta">
                  <h3 className="mb-2 text-sm font-medium">{t("options.comparison.deltaGrid")}: {targetName} − {baselineName}</h3>
                  <OptionsScenarioMatrix grid={{ iv_values: grid.iv_values, spot: grid.spot, pnl: deltaGrid }} />
                </div>
              </div>
            </>
          )}
          {result && result.limitations.length > 0 && (
            <ul className="mt-3 list-disc ps-5 text-xs text-muted-foreground">
              {result.limitations.map((item) => <li key={item}>{item}</li>)}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}
