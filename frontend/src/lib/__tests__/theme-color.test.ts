import { expect, it } from "vitest";
import { getChartTheme } from "../chart-theme";
import { getPnlColors } from "../pnl-colors";

it("keeps profit green when the Chinese chart uses red for upward movement", () => {
  const root = document.documentElement;
  const lang = root.lang;
  const style = root.style.cssText;
  try {
    root.lang = "zh-CN";
    root.style.setProperty("--success", "120 100% 50%");
    root.style.setProperty("--danger", "0 100% 50%");
    expect(getChartTheme().upColor).toBe("#ff0000");
    expect(getPnlColors().profit).toBe("#00ff00");
    root.lang = "en";
    expect(getChartTheme().upColor).toBe("#00ff00");
    expect(getPnlColors().loss).toBe("#ff0000");
  } finally {
    root.style.cssText = style;
    root.lang = lang;
  }
});
