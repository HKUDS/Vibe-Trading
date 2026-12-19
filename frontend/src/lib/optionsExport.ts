import type { OptionsPayoffRequest, OptionsPayoffResponse } from "./options";
import {
  assertFiniteNumber,
  assertFiniteNumberArray,
  assertFiniteNumberGrid,
  assertFiniteNumbers,
  renderCsvRow,
} from "./exportUtils";

export const OPTIONS_ANALYSIS_FORMAT = "vibe-options-analysis-v1";

type GridResult = Pick<OptionsPayoffResponse, "expiry_curve" | "scenario_grid">;

const CSV_COLUMNS = [
  "series",
  "iv",
  "spot",
  "pnl",
  "strategy",
  "right_label",
  "metric",
  "left_decimal",
  "right_decimal",
  "relation",
  "difference_percentage_points",
  "status",
  "reason",
] as const;

type CsvColumn = (typeof CSV_COLUMNS)[number];
type CsvRow = Partial<Record<CsvColumn, string | number>>;

function validateGrids(result: Partial<GridResult>, name = "analysis"): asserts result is GridResult {
  const expiry = result.expiry_curve;
  const scenario = result.scenario_grid;
  if (!expiry || !scenario) {
    throw new Error(`${name} is missing curve data`);
  }
  if (!Array.isArray(expiry.spot) || !Array.isArray(expiry.pnl)) {
    throw new Error(`${name} expiry curve data must be arrays`);
  }
  if (expiry.spot.length !== expiry.pnl.length) {
    throw new Error(`${name} expiry curve spot and P&L lengths differ`);
  }
  assertFiniteNumberArray(expiry.spot, `${name} expiry curve spot`);
  assertFiniteNumberArray(expiry.pnl, `${name} expiry curve pnl`);
  if (expiry.delta_to_baseline !== undefined) {
    assertFiniteNumberArray(expiry.delta_to_baseline, `${name} expiry curve delta_to_baseline`);
    if (expiry.delta_to_baseline.length !== expiry.spot.length) {
      throw new Error(`${name} expiry curve delta_to_baseline length differs from spot`);
    }
  }
  if (!Array.isArray(scenario.iv_values) || !Array.isArray(scenario.spot) || !Array.isArray(scenario.pnl)) {
    throw new Error(`${name} scenario grid data must be arrays`);
  }
  assertFiniteNumberArray(scenario.iv_values, `${name} scenario grid IV`);
  assertFiniteNumberArray(scenario.spot, `${name} scenario grid spot`);
  if (scenario.iv_values.length === 0 && scenario.spot.length === 0 && scenario.pnl.length === 0) {
    if (scenario.delta_to_baseline !== undefined) {
      assertFiniteNumberGrid(scenario.delta_to_baseline, 0, 0, `${name} scenario grid delta_to_baseline`);
    }
    return;
  }
  if (scenario.iv_values.length !== scenario.pnl.length) {
    throw new Error(`${name} scenario grid IV and P&L row counts differ`);
  }
  if (scenario.pnl.some((row) => !Array.isArray(row) || row.length !== scenario.spot.length)) {
    throw new Error(`${name} scenario grid spot and P&L column counts differ`);
  }
  scenario.pnl.forEach((row, rowIndex) => {
    assertFiniteNumberArray(row, `${name} scenario grid pnl[${rowIndex}]`);
  });
  if (scenario.delta_to_baseline !== undefined) {
    assertFiniteNumberGrid(
      scenario.delta_to_baseline,
      scenario.iv_values.length,
      scenario.spot.length,
      `${name} scenario grid delta_to_baseline`,
    );
  }
  if (
    scenario.spot.length !== expiry.spot.length
    || scenario.spot.some((value, index) => value !== expiry.spot[index])
  ) {
    throw new Error(`${name} scenario grid and expiry curve must share one spot grid`);
  }
}

function validateComparisonMetrics(result: Pick<OptionsPayoffResponse, "comparisons">, name = "analysis"): void {
  for (const [comparisonIndex, comparison] of (result.comparisons ?? []).entries()) {
    for (const [metric, values] of Object.entries(comparison.metrics ?? {})) {
      for (const field of ["left_decimal", "right_decimal", "difference_percentage_points"] as const) {
        const value = values[field];
        if (value !== undefined) {
          assertFiniteNumber(value, `${name} comparison ${comparisonIndex} ${metric}.${field}`);
        }
      }
    }
  }
}

function validateExport(request: OptionsPayoffRequest, result: OptionsPayoffResponse): void {
  assertFiniteNumbers(request, "request");
  assertFiniteNumbers(result, "result");
  validateGrids(result);
  validateComparisonMetrics(result);
  for (const alternative of result.alternatives ?? []) {
    if (alternative.status === "ok") validateGrids(alternative, `alternative ${alternative.label}`);
  }
}

function appendGridRows(
  rows: CsvRow[],
  result: Partial<GridResult>,
  strategy: string,
  alternative: boolean,
): void {
  validateGrids(result, alternative ? `alternative ${strategy}` : "analysis");
  const prefix = alternative ? "alternative_" : "";
  result.expiry_curve.spot.forEach((spot, index) => {
    rows.push({
      series: `${prefix}expiry`,
      spot,
      pnl: result.expiry_curve.pnl[index],
      strategy,
    });
  });
  result.scenario_grid.iv_values.forEach((iv, ivIndex) => {
    result.scenario_grid.spot.forEach((spot, spotIndex) => {
      rows.push({
        series: `${prefix}scenario`,
        iv,
        spot,
        pnl: result.scenario_grid.pnl[ivIndex][spotIndex],
        strategy,
      });
    });
  });
}

/** A self-contained, timestamp-free snapshot of the exact analysis request and result. */
export function buildOptionsAnalysisJson(
  request: OptionsPayoffRequest,
  result: OptionsPayoffResponse,
): string {
  validateExport(request, result);
  return `${JSON.stringify({
    format: OPTIONS_ANALYSIS_FORMAT,
    request,
    result,
  }, null, 2)}\n`;
}

/** Full long-form strategy, scenario, and comparison data for spreadsheet analysis. */
export function buildOptionsScenarioCsv(
  result: OptionsPayoffResponse,
  request?: OptionsPayoffRequest,
): string {
  assertFiniteNumbers(result, "result");
  if (request) assertFiniteNumbers(request, "request");
  validateComparisonMetrics(result);
  const rows: CsvRow[] = [];
  appendGridRows(rows, result, request?.label ?? "", false);

  for (const alternative of result.alternatives ?? []) {
    if (alternative.status !== "ok") {
      rows.push({
        series: "alternative_error",
        strategy: alternative.label,
        status: "error",
        reason: alternative.error ?? "Calculation failed",
      });
      continue;
    }
    appendGridRows(rows, alternative, alternative.label, true);
  }

  for (const comparison of result.comparisons ?? []) {
    const metrics = Object.entries(comparison.metrics ?? {});
    if (comparison.status !== "ok" || metrics.length === 0) {
      rows.push({
        series: "comparison",
        strategy: comparison.left_label,
        right_label: comparison.right_label,
        status: comparison.status,
        reason: comparison.reason,
      });
      continue;
    }
    for (const [metric, values] of metrics) {
      rows.push({
        series: "comparison",
        strategy: comparison.left_label,
        right_label: comparison.right_label,
        metric,
        left_decimal: values.left_decimal,
        right_decimal: values.right_decimal,
        relation: values.relation,
        difference_percentage_points: values.difference_percentage_points,
        status: values.status ?? "ok",
        reason: values.reason,
      });
    }
  }

  return `${String.fromCharCode(0xfeff)}${[
    CSV_COLUMNS.join(","),
    ...rows.map((row) => renderCsvRow(CSV_COLUMNS, row)),
  ].join("\n")}\n`;
}
