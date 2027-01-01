import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { Data, Field } from "./researchInputs";
const field = "block w-full rounded-md border bg-background px-2 py-2 text-sm";
export function parseRows(text: string, columns: string[]): Data[] {
  const rows = text
    .trim()
    .split(/\r?\n/)
    .map((row) => row.split(/[\t,，]/).map((v) => v.trim()));
  if (rows[0]?.join(",").toLowerCase() === columns.join(",").toLowerCase()) rows.shift();
  if (!rows.length) throw Error();
  return rows.map((row) => {
    if (row.length !== columns.length) throw Error();
    return Object.fromEntries(
      columns.map((key, i) => {
        const v = row[i];
        if (!v || (key === "day" && !/^\d{4}-\d{2}-\d{2}$/.test(v))) throw Error();
        if (["day", "symbol"].includes(key)) return [key, v];
        if (!Number.isFinite(Number(v))) throw Error();
        return [key, Number(v)];
      }),
    );
  });
}
export function PriceRows({ bars, change }: { bars: Data[]; change: (v: Field) => void }) {
  const { t } = useTranslation();
  const [input, setInput] = useState("");
  const [bad, setBad] = useState(false);
  const columns = [
    "day",
    "symbol",
    "open",
    "high",
    "low",
    "close",
    "volume",
    ...Object.keys(bars[0] ?? {}).filter((k) => k.startsWith("local:")),
  ];
  return (
    <details className="col-span-full rounded border p-2" open={bars.length > 25}>
      <summary className="cursor-pointer">
        {t("casebook.sheet")} · {t("casebook.bars")}
      </summary>
      <p>
        {columns
          .map((k) => (k === "day" ? t("paper.date") : t("casebook." + k, { defaultValue: k })))
          .join(" · ")}
      </p>
      <textarea
        className={field}
        rows={4}
        value={input}
        aria-label={t("casebook.sheet")}
        placeholder={"2026-01-05,AAPL,10,12,9,11,15000" + ",0.25".repeat(columns.length - 7)}
        onChange={(e) => {
          setBad(false);
          setInput(e.target.value);
        }}
      />
      {bad && <p role="alert">{t("casebook.rowHint", { n: columns.length })}</p>}
      <button
        type="button"
        className="my-2 underline"
        onClick={() => {
          try {
            change(parseRows(input, columns));
            setInput("");
            setBad(false);
          } catch {
            setBad(true);
          }
        }}
      >
        {t("casebook.sheet")}
      </button>
    </details>
  );
}
