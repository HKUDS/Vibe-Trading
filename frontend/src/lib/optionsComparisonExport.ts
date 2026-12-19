import type {
  OptionsPayoffRequest,
  OptionsStrategyCompareRequest,
  OptionsStrategyCompareResponse,
} from "./options";
import { assertFiniteNumberArray, assertFiniteNumberGrid, assertFiniteNumbers, renderCsvRow } from "./exportUtils";

export const OPTIONS_STRATEGY_COMPARISON_FORMAT = "vibe-options-strategy-comparison-v1";

export interface OptionsComparisonExportContext {
  source_request: OptionsPayoffRequest;
  baseline_label: string;
  target_label: string;
  target_key: string;
}

const CSV_COLUMNS = [
  "series",
  "iv",
  "spot",
  "baseline",
  "baseline_pnl",
  "target",
  "target_pnl",
  "delta_to_baseline",
] as const;

type CsvColumn = (typeof CSV_COLUMNS)[number];
type CsvRow = Partial<Record<CsvColumn, string | number>>;

interface ResolvedPair {
  baselineName: string;
  targetName: string;
}

function resolvePair(
  request: OptionsStrategyCompareRequest,
  result: OptionsStrategyCompareResponse,
  context: OptionsComparisonExportContext,
): ResolvedPair {
  if (result.status !== "ok") throw new Error("comparison result must be ok");
  if (request.strategies.length !== 2) throw new Error("comparison export requires exactly two strategies");
  const baselineIndex = request.baseline_index ?? 0;
  if (!Number.isInteger(baselineIndex) || baselineIndex < 0 || baselineIndex > 1) {
    throw new Error("comparison baseline index is invalid");
  }
  const targetIndex = baselineIndex === 0 ? 1 : 0;
  const baseline = request.strategies[baselineIndex];
  const target = request.strategies[targetIndex];
  if (baseline.name === target.name) throw new Error("comparison strategies must use distinct series names");
  if (context.target_key !== target.name) throw new Error("comparison target key does not match the request");
  if (
    result.comparison.baseline_index !== baselineIndex
    || result.comparison.baseline_name !== baseline.name
  ) {
    throw new Error("comparison baseline does not match the request");
  }
  if (
    typeof context.baseline_label !== "string"
    || typeof context.target_label !== "string"
    || typeof context.target_key !== "string"
  ) {
    throw new Error("comparison pair labels must be strings");
  }
  return { baselineName: baseline.name, targetName: target.name };
}

function validateCurve(values: unknown, spotCount: number, name: string): void {
  if (!Array.isArray(values) || values.length !== spotCount) {
    throw new Error(`${name} expiry curve length differs from spot`);
  }
  assertFiniteNumberArray(values, `${name} expiry curve`);
}

function validateScenarioRows(
  values: unknown,
  ivCount: number,
  spotCount: number,
  name: string,
): void {
  if (
    !Array.isArray(values)
    || values.length !== ivCount
    || values.some((row) => !Array.isArray(row) || row.length !== spotCount)
  ) {
    throw new Error(`${name} scenario grid dimensions differ from IV and spot`);
  }
  assertFiniteNumberGrid(values, ivCount, spotCount, `${name} scenario grid`);
}

function validateSeriesMap(
  values: unknown,
  label: string,
  requiredKeys: string[],
  validate: (value: unknown, path: string) => void,
): void {
  if (!values || typeof values !== "object" || Array.isArray(values)) {
    throw new Error(`${label} series are missing`);
  }
  const record = values as Record<string, unknown>;
  for (const key of requiredKeys) {
    if (!(key in record)) {
      throw new Error(`${label} series for ${key} is missing`);
    }
  }
  for (const [key, series] of Object.entries(record)) {
    validate(series, `${label} ${key}`);
  }
}

function validateComparison(
  request: OptionsStrategyCompareRequest,
  result: OptionsStrategyCompareResponse,
  context: OptionsComparisonExportContext,
): ResolvedPair {
  assertFiniteNumbers(request, "request");
  assertFiniteNumbers(result, "result");
  assertFiniteNumbers(context.source_request, "source_request");
  const pair = resolvePair(request, result, context);
  const expiry = result.expiry_curve;
  if (!expiry) throw new Error("expiry curve data is missing");
  if (!Array.isArray(expiry.spot)) throw new Error("expiry spot must be an array");
  assertFiniteNumberArray(expiry.spot, "expiry spot");
  const spotCount = expiry.spot.length;
  validateSeriesMap(expiry.pnl, "expiry_curve pnl", [pair.baselineName, pair.targetName], (values, path) =>
    validateCurve(values, spotCount, path));
  validateSeriesMap(expiry.delta_to_baseline, "expiry_curve delta_to_baseline", [pair.targetName], (values, path) =>
    validateCurve(values, spotCount, path));

  const scenario = result.scenario_grid;
  if (!scenario) throw new Error("scenario grid data is missing");
  if (!Array.isArray(scenario.iv_values)) throw new Error("scenario grid IV must be an array");
  if (!Array.isArray(scenario.spot)) throw new Error("scenario grid spot must be an array");
  assertFiniteNumberArray(scenario.iv_values, "scenario grid IV");
  assertFiniteNumberArray(scenario.spot, "scenario grid spot");
  if (scenario.spot.length !== spotCount || scenario.spot.some((spot, index) => spot !== expiry.spot[index])) {
    throw new Error("scenario grid and expiry curve must share one spot grid");
  }
  const ivCount = scenario.iv_values.length;
  validateSeriesMap(scenario.pnl, "scenario_grid pnl", [pair.baselineName, pair.targetName], (values, path) =>
    validateScenarioRows(values, ivCount, spotCount, path));
  validateSeriesMap(scenario.delta_to_baseline, "scenario_grid delta_to_baseline", [pair.targetName], (values, path) =>
    validateScenarioRows(values, ivCount, spotCount, path));
  return pair;
}

export function buildOptionsStrategyComparisonJson(
  request: OptionsStrategyCompareRequest,
  result: OptionsStrategyCompareResponse,
  context: OptionsComparisonExportContext,
): string {
  validateComparison(request, result, context);
  return `${JSON.stringify({
    format: OPTIONS_STRATEGY_COMPARISON_FORMAT,
    request,
    result,
    source_request: context.source_request,
    pair: {
      baseline_label: context.baseline_label,
      target_label: context.target_label,
      target_key: context.target_key,
    },
  }, null, 2)}\n`;
}

export function buildOptionsStrategyComparisonCsv(
  request: OptionsStrategyCompareRequest,
  result: OptionsStrategyCompareResponse,
  context: OptionsComparisonExportContext,
): string {
  const pair = validateComparison(request, result, context);
  const rows: CsvRow[] = [];
  const append = (
    series: "expiry" | "scenario",
    iv: number | undefined,
    spot: number,
    baselinePnl: number,
    targetPnl: number,
    delta: number,
  ) => {
    rows.push({
      series,
      iv,
      spot,
      baseline: context.baseline_label,
      baseline_pnl: baselinePnl,
      target: context.target_label,
      target_pnl: targetPnl,
      delta_to_baseline: delta,
    });
  };

  const expiry = result.expiry_curve;
  expiry.spot.forEach((spot, index) => append(
    "expiry",
    undefined,
    spot,
    expiry.pnl[pair.baselineName][index],
    expiry.pnl[pair.targetName][index],
    expiry.delta_to_baseline[pair.targetName][index],
  ));

  const scenario = result.scenario_grid;
  scenario.iv_values.forEach((iv, ivIndex) => {
    scenario.spot.forEach((spot, spotIndex) => append(
      "scenario",
      iv,
      spot,
      scenario.pnl[pair.baselineName][ivIndex][spotIndex],
      scenario.pnl[pair.targetName][ivIndex][spotIndex],
      scenario.delta_to_baseline[pair.targetName][ivIndex][spotIndex],
    ));
  });

  return `${String.fromCharCode(0xfeff)}${[
    CSV_COLUMNS.join(","),
    ...rows.map((row) => renderCsvRow(CSV_COLUMNS, row)),
  ].join("\n")}\n`;
}
