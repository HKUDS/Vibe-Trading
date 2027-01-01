import { describe, expect, it } from "vitest";
import type { OptionsPayoffRequest, OptionsPayoffResponse } from "../options";
import v1Snapshot from "./fixtures/options-analysis-v1.json?raw";

const request: OptionsPayoffRequest = {
  legs: [{ option_type: "call", strike: 100, qty: 1, premium: 8 }],
  entry_spot: 100,
  expiry_days: 30,
  volatility: 0.3,
};

const result: OptionsPayoffResponse = {
  status: "ok",
  inputs: { entry_spot: 100 },
  summary: {
    net_premium: 800,
    entry_commission: 0.8,
    entry_cost: 800.8,
    entry_side: "debit",
    breakevens: [108.008],
    breakeven_intervals: [],
    max_profit: null,
    max_loss: -800.8,
    profit_unbounded: true,
    loss_unbounded: false,
  },
  greeks: { delta: 0.5, gamma: 0.02, theta: -1, vega: 10, rho: 2 },
  expiry_curve: { spot: [80, 120], pnl: [-500, 300] },
  scenario_grid: {
    iv_values: [0.2, 0.4],
    spot: [80, 120],
    pnl: [[-450, 350], [-500, 250]],
  },
  limitations: ["European model"],
};

const comparedRequest: OptionsPayoffRequest = {
  ...request,
  label: "Base",
  alternatives: [
    { label: "Alt A", legs: request.legs },
    { label: "Broken", legs: request.legs },
  ],
};

const comparedResult: OptionsPayoffResponse = {
  ...result,
  alternatives: [
    {
      label: "Alt A",
      status: "ok",
      expiry_curve: { spot: [80, 120], pnl: [-400, 400] },
      scenario_grid: { iv_values: [0.2], spot: [80, 120], pnl: [[-410, 390]] },
    },
    { label: "Broken", status: "error", error: "bad leg" },
  ],
  comparisons: [
    {
      left_label: "Alt A",
      right_label: "Base",
      status: "ok",
      metrics: {
        max_profit_return: {
          left_decimal: 0.4,
          right_decimal: 0.3,
          relation: "higher",
          difference_percentage_points: 10,
        },
        max_loss_return: { status: "unavailable", reason: "Unbounded payoff" },
      },
    },
    { left_label: "Broken", right_label: "Base", status: "unavailable", reason: "bad leg" },
  ],
};

const header = "series,iv,spot,pnl,strategy,right_label,metric,left_decimal,right_decimal,relation,difference_percentage_points,status,reason";

describe("options analysis export", () => {
  it("round-trips the v1 snapshot including successful and unavailable alternatives", async () => {
    const { buildOptionsAnalysisJson } = await import("../optionsExport");
    const saved = JSON.parse(v1Snapshot);
    expect(JSON.parse(buildOptionsAnalysisJson(saved.request, saved.result))).toEqual(saved);
  });

  it("binds the exact request and full result in a deterministic JSON document", async () => {
    const { buildOptionsAnalysisJson, OPTIONS_ANALYSIS_FORMAT } = await import("../optionsExport");

    const first = buildOptionsAnalysisJson(request, result);
    const second = buildOptionsAnalysisJson(request, result);
    const document = JSON.parse(first);

    expect(first).toBe(second);
    expect(first.endsWith("\n")).toBe(true);
    expect(document.format).toBe(OPTIONS_ANALYSIS_FORMAT);
    expect(document.request).toEqual(request);
    expect(document.result).toEqual(result);
    expect(document.updatedAt).toBeUndefined();
    expect(document.result.summary.max_profit).toBeNull();
    expect(document.result.summary.profit_unbounded).toBe(true);
  });

  it("exports every expiry and scenario cell as a long-form CSV", async () => {
    const { buildOptionsScenarioCsv } = await import("../optionsExport");

    const csv = buildOptionsScenarioCsv(result);
    const lines = csv.trimEnd().split("\n");

    expect(lines[0]).toBe(`﻿${header}`);
    expect(lines).toHaveLength(7);
    expect(lines.slice(1).map((line) => line.split(","))).toEqual([
      ["expiry", "", "80", "-500", "", "", "", "", "", "", "", "", ""],
      ["expiry", "", "120", "300", "", "", "", "", "", "", "", "", ""],
      ["scenario", "0.2", "80", "-450", "", "", "", "", "", "", "", "", ""],
      ["scenario", "0.2", "120", "350", "", "", "", "", "", "", "", "", ""],
      ["scenario", "0.4", "80", "-500", "", "", "", "", "", "", "", "", ""],
      ["scenario", "0.4", "120", "250", "", "", "", "", "", "", "", "", ""],
    ]);
  });

  it("allows an explicitly empty scenario grid while keeping expiry data", async () => {
    const { buildOptionsScenarioCsv } = await import("../optionsExport");
    const expiryOnly: OptionsPayoffResponse = {
      ...result,
      scenario_grid: { iv_values: [], spot: [], pnl: [] },
    };

    expect(buildOptionsScenarioCsv(expiryOnly).trimEnd().split("\n")).toHaveLength(3);
  });

  it("keeps alternatives, their grids, and every comparison outcome in the CSV", async () => {
    const { buildOptionsScenarioCsv } = await import("../optionsExport");

    const lines = buildOptionsScenarioCsv(comparedResult, comparedRequest).trimEnd().split("\n");

    expect(lines).toHaveLength(15);
    const rows = lines.slice(1).map((line) => line.split(","));
    expect(rows).toContainEqual(["expiry", "", "80", "-500", "Base", "", "", "", "", "", "", "", ""]);
    expect(rows).toContainEqual(["alternative_expiry", "", "80", "-400", "Alt A", "", "", "", "", "", "", "", ""]);
    expect(rows).toContainEqual(["alternative_scenario", "0.2", "120", "390", "Alt A", "", "", "", "", "", "", "", ""]);
    expect(rows).toContainEqual(["alternative_error", "", "", "", "Broken", "", "", "", "", "", "", "error", "bad leg"]);
    expect(rows).toContainEqual(["comparison", "", "", "", "Alt A", "Base", "max_profit_return", "0.4", "0.3", "higher", "10", "ok", ""]);
    expect(rows).toContainEqual(["comparison", "", "", "", "Alt A", "Base", "max_loss_return", "", "", "", "", "unavailable", "Unbounded payoff"]);
    expect(rows).toContainEqual(["comparison", "", "", "", "Broken", "Base", "", "", "", "", "", "unavailable", "bad leg"]);
  });

  it("quotes labels and reasons without allowing spreadsheet formulas", async () => {
    const { buildOptionsScenarioCsv } = await import("../optionsExport");
    const hostile: OptionsPayoffResponse = {
      ...result,
      alternatives: [{ label: "=SUM(1,2)\n\"Bad\"", status: "error", error: "@bad, \"leg\"" }],
    };

    const csv = buildOptionsScenarioCsv(hostile, { ...request, label: "+Base" });

    expect(csv).toContain("'+Base");
    expect(csv).toContain("\"'=SUM(1,2)\n\"\"Bad\"\"\"");
    expect(csv).toContain("\"'@bad, \"\"leg\"\"\"");
  });

  it("refuses ragged primary or alternative grids in both export formats", async () => {
    const { buildOptionsAnalysisJson, buildOptionsScenarioCsv } = await import("../optionsExport");
    const malformed: OptionsPayoffResponse = {
      ...result,
      scenario_grid: { iv_values: [0.2, 0.4], spot: [80, 120], pnl: [[1, 2]] },
    };
    const malformedAlternative: OptionsPayoffResponse = {
      ...result,
      alternatives: [{
        label: "Alt A",
        status: "ok",
        expiry_curve: { spot: [80, 120], pnl: [1] },
        scenario_grid: { iv_values: [], spot: [], pnl: [] },
      }],
    };

    expect(() => buildOptionsScenarioCsv(malformed)).toThrow("scenario grid");
    expect(() => buildOptionsScenarioCsv(malformedAlternative)).toThrow("expiry curve");
    expect(() => buildOptionsAnalysisJson(request, malformed)).toThrow("scenario grid");
    expect(() => buildOptionsAnalysisJson(comparedRequest, malformedAlternative)).toThrow("expiry curve");
  });

  it("requires both grids for a successful alternative in both formats", async () => {
    const { buildOptionsAnalysisJson, buildOptionsScenarioCsv } = await import("../optionsExport");
    const missing: OptionsPayoffResponse = {
      ...result, alternatives: [{ label: "Alt A", status: "ok", expiry_curve: result.expiry_curve }],
    };
    expect(() => buildOptionsAnalysisJson(comparedRequest, missing)).toThrow("Alt A");
    expect(() => buildOptionsScenarioCsv(missing, comparedRequest)).toThrow("Alt A");
  });

  it("refuses non-finite values and mismatched expiry arrays", async () => {
    const { buildOptionsScenarioCsv } = await import("../optionsExport");

    expect(() => buildOptionsScenarioCsv({
      ...result,
      expiry_curve: { spot: [80], pnl: [0, 1] },
    })).toThrow("expiry curve");
    expect(() => buildOptionsScenarioCsv({
      ...result,
      expiry_curve: { spot: [80, 120], pnl: [0, Number.POSITIVE_INFINITY] },
    })).toThrow("finite");
    expect(() => buildOptionsScenarioCsv(result, {
      ...request,
      entry_spot: Number.NaN,
    })).toThrow("request");
  });

  it("rejects null, string, and non-finite values in grids and comparison metrics", async () => {
    const { buildOptionsAnalysisJson, buildOptionsScenarioCsv } = await import("../optionsExport");
    const nullAlternative = {
      ...comparedResult,
      alternatives: [{
        label: "Alt A",
        status: "ok",
        expiry_curve: { spot: [80, 120], pnl: [-400, 400] },
        scenario_grid: { iv_values: [0.2], spot: [80, 120], pnl: [[null, 390]] },
      }],
    } as unknown as OptionsPayoffResponse;
    expect(() => buildOptionsAnalysisJson(comparedRequest, nullAlternative)).toThrow("finite");
    expect(() => buildOptionsScenarioCsv(nullAlternative, comparedRequest)).toThrow("finite");

    const nullPrimaryPnl = {
      ...result,
      scenario_grid: { ...result.scenario_grid, pnl: [[1, null], [-500, 250]] },
    } as unknown as OptionsPayoffResponse;
    expect(() => buildOptionsAnalysisJson(request, nullPrimaryPnl)).toThrow("finite");
    expect(() => buildOptionsScenarioCsv(nullPrimaryPnl)).toThrow("finite");

    const stringSpot = {
      ...result,
      expiry_curve: { spot: [80, "120"], pnl: [-500, 300] },
    } as unknown as OptionsPayoffResponse;
    expect(() => buildOptionsScenarioCsv(stringSpot)).toThrow("finite");

    const nullDelta = {
      ...result,
      scenario_grid: { ...result.scenario_grid, delta_to_baseline: [[0, null], [0, 0]] },
    } as unknown as OptionsPayoffResponse;
    expect(() => buildOptionsScenarioCsv(nullDelta)).toThrow("finite");

    const nullMetric = {
      ...comparedResult,
      comparisons: [{
        left_label: "Alt A",
        right_label: "Base",
        status: "ok",
        metrics: {
          max_profit_return: {
            left_decimal: null,
            right_decimal: 0.3,
            relation: "higher",
            difference_percentage_points: null,
          },
        },
      }],
    } as unknown as OptionsPayoffResponse;
    expect(() => buildOptionsAnalysisJson(comparedRequest, nullMetric)).toThrow("finite");
    expect(() => buildOptionsScenarioCsv(nullMetric)).toThrow("finite");
  });
});
