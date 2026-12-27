import { expect, it } from "vitest";
import { selectionReturn } from "../presentation/selectionReturn";

it("restores a chart only when the selected report and boundaries agree", () => {
  const report = "a".repeat(64);
  const start = "2025-12-01", end = "2025-12-12";
  const path = `/runs/test_run?view=tearsheet&report_sha256=${report}&start=${start}&end=${end}`;
  const text = "问一下\n" + path + "\n" + JSON.stringify({
    run: "test_run", report, start, end, rows: [{ at: start }, { at: end }],
  });
  expect(selectionReturn(text)).toBe(path);
  for (const edited of [text.replace(report, "b".repeat(64)), text.replace(end, start),
    text.replace("/runs/", "//other.example/runs/"), text.replace("?view", "?write=true&view"),
    text.replace("test_run", ".."), text + " more"]) {
    expect(selectionReturn(edited)).toBeUndefined();
  }
});

it("returns to a cited grid cell only for the matching revision", () => {
  const key = "c".repeat(64);
  const path = "/projects/prj_one?idea=idea_two&revision=note_three_r1&cell=" + key;
  const text = "why?\n" + path + "\n" + JSON.stringify({ revision: "note_three_r1", cell: { key } });
  expect(selectionReturn(text)).toBe(path);
  expect(selectionReturn(text.replace("_r1", "_r2"))).toBeUndefined();
});
