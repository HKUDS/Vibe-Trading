import { useState } from "react";
import { api, type Comparison } from "@/lib/api";
import { obj, list, type Data } from "../projects/researchInputs";
import { Ledger, useLabels } from "./ReviewLedger";

export function ShadowBranch({ account, comparison: c }: { account: string; comparison: Comparison }) {
  const l = useLabels("branch");
  const [parameter, choose] = useState("hold"),
    [value, set] = useState(""),
    [result, show] = useState<Data>(),
    [pending, busy] = useState(false),
    [error, fail] = useState("");
  const first = c.first_divergence;
  if (!c.through && !c.stopped && !c.reason && c.journal_version) return (
    <details className="min-w-0 space-y-2 rounded-lg border p-3 text-sm [overflow-wrap:anywhere]">
      <summary>{l("firstMismatch")} · {l("branchOne")}</summary>
      <p>{l("shadowAwait")}</p>
      <p>{l("asRecorded")} · {c.anchor} · {c.source_id} · {c.journal_version}</p>
      <p>{l("version")} · {c.version}</p>
      <button className="rounded-md border px-3 py-2 opacity-60" disabled>{l("branchOne")}</button>
    </details>
  );
  if (!first) return null;
  const field = "min-w-0 max-w-full rounded-md border bg-background px-3 py-2";
  async function run() {
    busy(true);
    fail("");
    show(undefined);
    try {
      const report = await api.reviewPortfolio({
        shadow: {
          account_id: account,
          version: c.version,
          journal_version: c.journal_version,
          through: c.through,
          parameter,
          value: Number(value),
        },
      });
      show(obj(report.shadow));
    } catch (e) {
      fail(String(e));
    } finally {
      busy(false);
    }
  }
  return (
    <section className="min-w-0 space-y-2 rounded-lg border p-3 text-sm break-words">
      <h3 className="font-medium">
        {l("firstMismatch")} · {first.date} · {l(first.stage)}
      </h3>
      <p>
        {first.candidates?.map(l).join(" / ")} {first.constraints?.join(" · ")} {first.reason}
      </p>
      <p className="text-xs text-muted-foreground">{l("fieldLimits")}</p>
      {first.decision && (
        <>
          <details>
            <summary>{l("source")}</summary>
            <p>
              {c.source_id} · {c.journal_version}
            </p>
            <p>
              {first.decision} · {first.version_sha256}
            </p>
          </details>
          <div className="flex flex-wrap items-center gap-2">
            <select
              className={field}
              value={parameter}
              disabled={pending}
              onChange={(e) => {
                choose(e.target.value);
                set("");
                show(undefined);
              }}
            >
              {["hold", "weight", "stop"].map((k) => (
                <option key={k} value={k}>
                  {l(k)}
                </option>
              ))}
            </select>
            <input
              type="number"
              className={field + " w-32"}
              aria-label={l(parameter)}
              disabled={pending}
              value={value}
              min={0}
              max={parameter === "hold" ? 10000 : 1}
              step={parameter === "hold" ? 1 : "any"}
              onChange={(e) => {
                set(e.target.value);
                show(undefined);
              }}
            />
            <button
              type="button"
              className={field + " hover:bg-muted disabled:opacity-50"}
              disabled={pending || !(Number(value) > 0)}
              onClick={run}
            >
              {l("branchOne")}
            </button>
          </div>
        </>
      )}
      {error && <p role="alert">{error}</p>}
      {result &&
        (result.status === "replayed" ? (
          <>
            <p>
              {l(parameter)} · {String(result.before)} → {String(result.after)} · {l("firstMismatch")}{" "}
              {String(result.first_changed || "—")}
            </p>
            {typeof result.first_gap_reduced === "boolean" && (
              <p>
                {l("firstNarrow")} · {l(result.first_gap_reduced ? "option_yes" : "option_no")}
              </p>
            )}
            <Ledger
              scope="branch"
              rows={list(result.rows).map((row) => ({ ...row, path: l(String(row.path)) }))}
              columns="date path targets orders cash positions unit_gap cash_gap position_match"
            />
          </>
        ) : (
          <p>
            {l("unknownTest")} · {String(result.reason)} {String(result.date || "")}{" "}
            {String(result.fields || "")}
          </p>
        ))}
    </section>
  );
}
