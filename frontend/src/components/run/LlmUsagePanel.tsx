import { useTranslation } from "react-i18next";
import type { LlmUsage } from "@/lib/api";

export function LlmUsagePanel({ usage }: { usage: LlmUsage }) {
  const { t, i18n } = useTranslation();
  const { totals, per_iteration: calls } = usage;
  const count = new Intl.NumberFormat(i18n.language).format;
  // Cache events are optional independently at each scope. Missing isn't zero.
  const columns = [
    { key: "input_tokens", label: t("runDetail.llmUsage.inputTokens") },
    { key: "output_tokens", label: t("runDetail.llmUsage.outputTokens") },
    { key: "total_tokens", label: t("runDetail.llmUsage.totalTokens") },
    { key: "cache_read_tokens", label: t("runDetail.llmUsage.cacheRead") },
    { key: "cache_creation_tokens", label: t("runDetail.llmUsage.cacheCreation") },
  ] as const;
  const visible = columns.filter(({ key }) => calls.some(call => call[key] !== undefined));
  const summary = [
    [t("runDetail.llmUsage.provider"), usage.provider],
    [t("runDetail.llmUsage.model"), usage.model],
    ...columns.map(({ key, label }) => [label, totals[key]] as const),
    [t("runDetail.llmUsage.calls"), totals.calls],
  ] as const;
  const heading = t("runDetail.llmUsage.perIteration");
  return (
    <div className="min-w-0 space-y-4 p-4 text-sm tabular-nums">
      <dl data-testid="llm-usage-summary" className="grid gap-x-8 lg:grid-cols-2">
        {summary.map(([label, value]) => value !== undefined && value !== "" && (
          <div key={label} className="flex flex-wrap items-baseline justify-between gap-x-3 border-b border-border/60 py-2 [overflow-wrap:anywhere]">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="ms-auto text-end"><bdi>{typeof value === "number" ? count(value) : value}</bdi></dd>
          </div>
        ))}
      </dl>
      {calls.length > 0 && (
        <section data-testid="llm-usage-iterations">
          <h3 className="mb-2 font-medium">{heading}</h3>
          <div role="region" aria-label={heading} tabIndex={0}
            className="overflow-x-auto overscroll-x-contain rounded-md focus-visible:outline-primary">
            <table aria-label={heading} className="w-full text-end text-xs sm:text-sm [&_:is(th,td)]:px-1.5 [&_:is(th,td)]:py-2 sm:[&_:is(th,td)]:px-3">
              <thead>
                <tr className="border-b bg-muted text-muted-foreground [&_th]:text-end [&_th]:font-medium">
                  <th scope="col" className="sticky start-0 bg-muted">{t("runDetail.llmUsage.iteration")}</th>
                  {visible.map(({ key, label }) => <th key={key} scope="col">{label}</th>)}
                </tr>
              </thead>
              <tbody>
                {calls.map((call, index) => (
                  <tr key={index} className="border-b last:border-0 hover:bg-muted/40">
                    <td className="sticky start-0 bg-background">{count(call.iter)}</td>
                    {visible.map(({ key }) => {
                      const value = call[key];
                      return <td key={key} className="whitespace-nowrap">{value === undefined
                        ? <span title={t("runDetail.noneRecorded")}>—</span>
                        : count(value)}</td>;
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
