import { useState } from "react";
import { Link, useLocation } from "react-router";
import { useTranslation } from "react-i18next";
import { api } from "@/lib/api";
import { obj, type Data } from "./researchInputs";

const control = "max-w-full rounded-md border bg-background p-2 text-xs";
export function SelectionDraft({ value, path, project }: { value: Data; path: string; project?: string }) {
  const { t } = useTranslation();
  const [question, set] = useState("");
  const text = [question.trim(), path, JSON.stringify(value, null, 2)].join("\n");
  const title = t("casebook.askSelection");
  return (
    <details className="my-2 min-w-0 text-sm">
      <summary className="cursor-pointer text-primary">{title}</summary>
      <textarea
        aria-label={title}
        className={control + " mt-2 w-full"}
        value={question}
        onChange={(e) => set(e.target.value)}
      />
      <pre className="max-h-52 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted p-2 text-xs">
        {text}
      </pre>
      {question.trim() && (
        <Link
          className={control + " mt-2 inline-block"}
          to="/agent"
          state={{
            evidenceReturn: path,
            ...(project
              ? { projectDraft: { id: project, name: title, text } }
              : { paperDraft: text, paperLabel: title }),
          }}
        >
          {t("casebook.openDraft")}
        </Link>
      )}
    </details>
  );
}

export function WindowQuestion({
  run,
  report,
  days,
  range,
  change,
}: {
  run: string;
  report?: string;
  days: string[];
  range: string[];
  change: (v: string[]) => void;
}) {
  const { t } = useTranslation(),
    loc = useLocation();
  const [error, fail] = useState(false),
    [selection, show] = useState<Data>(),
    [url, setUrl] = useState("");
  const [start, end] = range;
  const link = (hash: string) =>
    loc.pathname + "?" + new URLSearchParams({ view: "tearsheet", report_sha256: hash, start, end });
  async function preview() {
    fail(false);
    show(undefined);
    try {
      if (!report) {
        const id = (await api.getResearchLabCatalog()).runs.find((r) => r.id === run)?.source_card_sha256;
        if (!id) throw Error();
        setUrl(link(id));
        return;
      }
      const result = await api.reviewPortfolio({ selection: { run, report, start, end } });
      show(obj(result.selection));
    } catch {
      fail(true);
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      {["start", "end"].map((k, i) => (
        <label key={k}>
          {t(k === "start" ? "casebook.start" : "casebook.end")}{" "}
          <input
            className={control}
            type="date"
            min={days[0]}
            max={days[days.length - 1]}
            value={range[i]}
            onChange={(e) => {
              change(range.map((v, j) => (j === i ? e.target.value : v)));
              show(undefined);
              setUrl("");
            }}
          />
        </label>
      ))}
      <button type="button" className={control} onClick={preview}>
        {t("casebook.askSelection")}
      </button>
      {url && (
        <Link className="underline" to={url}>
          {t("casebook.revision")} ↗
        </Link>
      )}
      {error && <p role="alert">{t("projects.changedEvidence")}</p>}
      {selection &&
        selection.run === run &&
        selection.report === report &&
        selection.start === start &&
        selection.end === end && <SelectionDraft value={selection} path={link(report!)} />}
    </div>
  );
}
