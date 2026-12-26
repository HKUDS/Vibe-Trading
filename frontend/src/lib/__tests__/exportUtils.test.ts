import { describe, expect, it } from "vitest";
import { csvText, renderCsvRow } from "../exportUtils";

describe("exportUtils CSV helpers", () => {
  describe("csvText", () => {
    it("leaves plain text and empty strings unchanged", () => {
      expect(csvText("")).toBe("");
      expect(csvText("AAPL")).toBe("AAPL");
      expect(csvText("123.45")).toBe("123.45");
      expect(csvText("  hello world")).toBe("  hello world");
    });

    it("neutralizes leading formula triggers (=, +, -, @)", () => {
      expect(csvText("=1+1")).toBe("'=1+1");
      expect(csvText("+1+1")).toBe("'+1+1");
      expect(csvText("-2+3")).toBe("'-2+3");
      expect(csvText("@SUM(A1:A2)")).toBe("'@SUM(A1:A2)");
    });

    it("neutralizes leading whitespace before formula triggers", () => {
      expect(csvText(" =1+1")).toBe("' =1+1");
      expect(csvText("  +cmd")).toBe("'  +cmd");
      expect(csvText(" \t-1")).toBe("' \t-1");
      expect(csvText("\t=1+1")).toBe("'\t=1+1");
      expect(csvText("\r=1+1")).toBe("\"'\r=1+1\"");
      expect(csvText("\n@SUM(1,2)")).toBe("\"'\n@SUM(1,2)\"");
    });

    it("neutralizes standalone leading tab and carriage return characters", () => {
      expect(csvText("\tfoo")).toBe("'\tfoo");
      expect(csvText("\t")).toBe("'\t");
      expect(csvText("\rfoo")).toBe("\"'\rfoo\"");
      expect(csvText("\r")).toBe("\"'\r\"");
    });

    it("quotes commas, double quotes, newlines, and embedded carriage returns", () => {
      expect(csvText("a,b")).toBe('"a,b"');
      expect(csvText('say "hi"')).toBe('"say ""hi"""');
      expect(csvText("line1\nline2")).toBe('"line1\nline2"');
      expect(csvText("line1\rline2")).toBe('"line1\rline2"');
      expect(csvText("foo\r=1+1")).toBe('"foo\r=1+1"');
    });

    it("prefixes apostrophe before quoting when both formula and quoting rules apply", () => {
      expect(csvText('=HYPERLINK("http://evil.test","click")')).toBe(
        '"\'=HYPERLINK(""http://evil.test"",""click"")"',
      );
      expect(csvText('=SUM(1,2)\r"Bad"')).toBe('"\'=SUM(1,2)\r""Bad"""');
      expect(csvText('@bad, "leg"')).toBe('"\'@bad, ""leg"""');
    });
  });

  describe("renderCsvRow", () => {
    it("renders mixed numeric, string, and missing columns safely", () => {
      const cols = ["symbol", "pnl", "note", "missing"] as const;
      expect(
        renderCsvRow(cols, {
          symbol: "\tAAPL",
          pnl: -42.5,
          note: "ok\r=1+1",
        }),
      ).toBe("'\tAAPL,-42.5,\"ok\r=1+1\",");
    });
  });
});
