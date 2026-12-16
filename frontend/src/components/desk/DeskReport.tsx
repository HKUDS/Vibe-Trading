import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { PhrasingContent, Root, RootContent } from "mdast";
import { api } from "@/lib/api";
import { DeskMarkdown } from "./DeskMarkdown";
import { deskButton, deskErrorKey, type DeskErrorKey } from "./ui";
import { useDeskOperation } from "./useDeskOperation";
import type { DeskDebate, DeskEvidence } from "./types";

const evidenceAnchor = "#desk-evidence-";

function citationOccurrences(root: Root, markdown: string): Map<number, string> {
  const footer = [...root.children].reverse().find((node) =>
    node.type === "html" && node.value.startsWith("<!-- desk-citations-v2 "));
  const occurrences = new Map<number, string>();
  if (footer?.type !== "html") return occurrences;
  const payload = /^<!-- desk-citations-v2 (.*) -->$/.exec(footer.value)?.[1];
  if (!payload) return occurrences;
  try {
    const rows: unknown = JSON.parse(payload);
    if (!Array.isArray(rows)) return occurrences;
    for (const row of rows) {
      if (!Array.isArray(row) || row.length !== 3) continue;
      const [start, end, id] = row;
      if (Number.isSafeInteger(start) && Number.isSafeInteger(end) && start >= 0 &&
        typeof id === "string" && /^E\d+$/.test(id) && end === start + id.length + 2 &&
        end <= (footer.position?.start.offset ?? 0) && markdown.slice(start, end) === `[${id}]`) {
        occurrences.set(start, id);
      }
    }
  } catch {
    return occurrences;
  }
  return occurrences;
}

function remarkDeskCitations({ leadEvidence }: { leadEvidence?: string[] }) {
  return (root: Root, file: { value: unknown }) => {
    const markdown = String(file.value);
    const leadIds = new Set(leadEvidence);
    const occurrences = citationOccurrences(root, markdown);
    const isLead = leadEvidence !== undefined || occurrences.size > 0;
    const numbers = new Map<string, string>();
    let evidenceList: RootContent | undefined;
    root.children.forEach((node, index) => {
      const previous = root.children[index - 1];
      if (previous?.type === "html" && previous.value.trim() === "<!-- desk-verification -->" &&
        node.type === "paragraph" && node.children[0]?.type === "strong") {
        node.children[0].data = { hProperties: { "data-desk-verification": "unverified" } };
      }
      if (node.type !== "heading" || node.depth !== 2) return;
      const marked = previous?.type === "html" && previous.value.trim() === "<!-- desk-evidence -->";
      const legacy = node.children.length === 1 &&
        node.children[0].type === "text" && node.children[0].value === "证据";
      if (marked || legacy) {
        evidenceList = root.children[index + 1];
      }
    });
    if (evidenceList?.type === "list") {
      for (const item of evidenceList.children) {
        const paragraph = item.children[0];
        if (paragraph?.type !== "paragraph") continue;
        const first = paragraph.children[0];
        const last = paragraph.children[paragraph.children.length - 1];
        const number = first?.type === "text" && /^\[(\d+)] /.exec(first.value)?.[1];
        if (number && last?.type === "inlineCode") numbers.set(number, last.value);
      }
    }
    function rewrite(node: Root | RootContent | PhrasingContent) {
      if (!("children" in node) || node.type === "link" || node.type === "linkReference") return;
      const parent = node as { children: (RootContent | PhrasingContent)[] };
      parent.children = parent.children.flatMap<RootContent | PhrasingContent>((child) => {
        if (child.type !== "text") {
          rewrite(child);
          return [child];
        }
        const parts: PhrasingContent[] = [];
        let offset = 0;
        const matches = [...child.value.matchAll(/\[(?:evidence:([^\]\r\n]+)|(\d+)|(E\d+))]/g)];
        const sourceStart = child.position?.start.offset;
        const sourceEnd = child.position?.end.offset;
        // Markdown can decode entities, escapes and list indentation inside one text node.
        // Only pair the rendered tokens with source tokens when the full sequence agrees.
        const source = isLead && sourceStart !== undefined && sourceEnd !== undefined
          ? [...markdown.slice(sourceStart, sourceEnd).matchAll(/\[(?:evidence:([^\]\r\n]+)|(\d+)|(E\d+))]/g)]
          : [];
        const aligned = source.length === matches.length && source.every((match, index) => match[0] === matches[index][0]);
        for (const [index, match] of matches.entries()) {
          const verified = !!match[3] && aligned && sourceStart !== undefined &&
            occurrences.get(sourceStart + source[index].index) === match[3];
          const id = isLead
            ? (verified && leadIds.has(match[3]) ? match[3] : undefined)
            : match[1] ?? numbers.get(match[2]);
          if (!id) continue;
          if (offset < match.index) parts.push({ type: "text", value: child.value.slice(offset, match.index) });
          parts.push({
            type: "link", url: evidenceAnchor + encodeURIComponent(id),
            data: { hProperties: { "data-desk-citation": "verified" } },
            children: [{ type: "text", value: match[1] ?? match[0] }],
          });
          offset = match.index + match[0].length;
        }
        if (offset < child.value.length) parts.push({ type: "text", value: child.value.slice(offset) });
        return parts;
      });
    }
    rewrite(root);
  };
}

function DeskVerificationStatus({ children }: { children: React.ReactNode }) {
  return <strong data-desk-verification="unverified">{children}</strong>;
}

interface EvidenceSelection { id: string; nodeId?: string; snapshotId?: string }
interface Props {
  runId: string;
  version?: string;
  markdown: string;
  partial?: boolean;
  debates: DeskDebate[];
  debateError?: DeskErrorKey;
  leadEvidence?: string[];
}

export function DeskReport({ runId, version, markdown, partial, debates, debateError, leadEvidence }: Props) {
  const { t, i18n } = useTranslation();
  const startOperation = useDeskOperation(runId);
  const [selection, setSelection] = useState<EvidenceSelection>();
  const [evidence, setEvidence] = useState<DeskEvidence>();
  const [error, setError] = useState<DeskErrorKey>();
  const [downloadError, setDownloadError] = useState<DeskErrorKey>();
  const [expandRelated, setExpandRelated] = useState(false);
  const debateHeading = useRef<HTMLHeadingElement>(null);
  const evidenceHeading = useRef<HTMLHeadingElement>(null);
  const selectedRecord = evidence?.projection.records.find((item) => item.evidence_id === selection?.id);

  useEffect(() => {
    if (!selection) return;
    let active = true;
    setEvidence(undefined);
    setExpandRelated(false);
    setError(undefined);
    evidenceHeading.current?.focus();
    api.desk.evidence(runId, selection.nodeId, selection.snapshotId).then((result) => {
      if (active) setEvidence(result);
    }).catch((error) => { if (active) setError(deskErrorKey(error)); });
    return () => { active = false; };
  }, [runId, selection]);

  function cite(id: string, nodeId?: string, snapshotId?: string, label?: React.ReactNode) {
    return <button key={id} type="button" className="inline min-h-8 break-all rounded px-1 text-primary underline underline-offset-2 focus-visible:ring-2 focus-visible:ring-primary"
      aria-label={t("desk.openEvidence", { id })}
      onClick={() => setSelection({ id, nodeId, snapshotId })}><bdi>{label ?? id}</bdi></button>;
  }

  function date(value: string) {
    return new Date(value).toLocaleString(i18n.resolvedLanguage);
  }

  async function download() {
    const isCurrent = startOperation();
    setDownloadError(undefined);
    try {
      if (version === undefined) await api.desk.download(runId);
      else await api.desk.download(runId, version);
    } catch (error) {
      if (isCurrent()) setDownloadError(deskErrorKey(error));
    }
  }

  return <div className="grid min-w-0 gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(16rem,1fr)]">
    <section className="min-w-0 space-y-4 rounded-xl border bg-card p-3 sm:p-5" aria-labelledby="desk-report">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b pb-3">
        <h2 id="desk-report" className="text-lg font-semibold">{t("desk.report")}</h2>
        {partial && <span className="text-sm font-medium text-warning">{t("notices.partial")}</span>}
        <button type="button" className={deskButton} onClick={download}>{t("desk.download")}</button>
      </div>
      {downloadError && <p role="alert" className="text-sm text-destructive">{t(downloadError)}</p>}
      <div className="prose prose-sm max-w-none overflow-x-auto break-words dark:prose-invert" dir="auto">
        <DeskMarkdown remarkPlugins={[[remarkDeskCitations, { leadEvidence }]]} strong={({ node, children }) =>
          node?.properties["data-desk-verification"] === "unverified"
            ? <DeskVerificationStatus>{children}</DeskVerificationStatus>
            : <strong>{children}</strong>
        } link={({ node, href, children }) => {
          if (href?.startsWith(evidenceAnchor)) {
            if (node?.properties["data-desk-citation"] !== "verified") return <span>{children}</span>;
            try {
              return cite(decodeURIComponent(href.slice(evidenceAnchor.length)), undefined, undefined, children);
            } catch {
              return <span>{children}</span>;
            }
          }
          return <a href={href} rel="noreferrer">{children}</a>;
        }}>{markdown}</DeskMarkdown>
      </div>
    </section>
    <aside className="min-w-0 space-y-4">
      <section className="space-y-3 rounded-lg border bg-card p-3 sm:p-4" aria-labelledby="desk-evidence">
        <h2 id="desk-evidence" ref={evidenceHeading} tabIndex={-1} className="font-semibold">{t("desk.evidence")}</h2>
        {!selection && <p className="text-sm text-muted-foreground">{t("desk.evidenceHint")}</p>}
        {selection && !error && !evidence && <p role="status" className="text-sm">{t("desk.loading")}</p>}
        {error && <p role="alert" className="break-words text-sm text-destructive">{t(error)}</p>}
        {evidence && !selectedRecord && <p className="text-sm">{t("desk.evidenceMissing")}</p>}
        {selectedRecord && evidence && <>
          <p className="break-words text-sm font-medium"><bdi>{selectedRecord.subject} · {selectedRecord.field ?? selectedRecord.evidence_id}</bdi></p>
          <dl className="space-y-2 text-sm">
            {([
              ["source", selectedRecord.source], ["locator", selectedRecord.locator],
              ["observed", selectedRecord.observed_at && date(selectedRecord.observed_at)],
              ["available", selectedRecord.available_at && date(selectedRecord.available_at)],
              ["retrieved", date(selectedRecord.retrieved_at)],
              ["unit", [selectedRecord.unit, selectedRecord.currency, selectedRecord.adjustment].filter(Boolean).join(" · ")],
              ["snapshot", evidence.snapshot.snapshot_id], ["asOf", date(evidence.projection.as_of)],
            ] as const).map(([key, value]) => value && <div key={key}>
              <dt className="font-medium">{t(`desk.${key}`)}</dt>
              <dd className="break-all text-muted-foreground"><bdi>{value}</bdi></dd>
            </div>)}
          </dl>
          <pre className="max-h-64 overflow-auto rounded bg-muted p-2 text-xs" dir="ltr">
            {typeof selectedRecord.value === "string" ? selectedRecord.value : JSON.stringify(selectedRecord.value, null, 2)}
          </pre>
          {debates.some((debate) => debate.rounds.some((round) =>
            [...round.claims, ...round.rebuttals].some((line) => line.evidence_ids.includes(selectedRecord.evidence_id)))) &&
            <button type="button" className={deskButton} onClick={() => {
              setExpandRelated(true);
              debateHeading.current?.focus();
            }}>{t("desk.relatedDebate")}</button>}
        </>}
      </section>
      {!leadEvidence && <section aria-labelledby="desk-debates" className="space-y-3 rounded-lg border bg-card p-3 sm:p-4">
        <h2 id="desk-debates" className="font-semibold" ref={debateHeading} tabIndex={-1}>{t("desk.debates")}</h2>
        {debateError && <p role="alert" className="text-sm text-destructive">{t(debateError)}</p>}
        {!debateError && debates.length === 0 && <p className="text-sm text-muted-foreground">{t("desk.empty")}</p>}
        {debates.map((debate) => <div key={debate.node_id} className="space-y-2">
          <h3 className="break-all text-sm font-medium"><bdi>{debate.node_id}</bdi></h3>
          {debate.rounds.map((round) => <details key={round.number} className="border-t py-2"
            open={expandRelated && selectedRecord && [...round.claims, ...round.rebuttals].some((line) =>
              line.evidence_ids.includes(selectedRecord.evidence_id)) ? true : undefined}>
            <summary className="cursor-pointer text-sm font-medium">{t("desk.round", { round: round.number })}</summary>
            <ul className="divide-y">
              {round.claims.map((claim) => <li key={claim.claim_id} className="space-y-1 py-2 text-sm">
                <p className="break-words font-medium">{t(`desk.${claim.side}`)} <bdi>{claim.claim_id}</bdi></p>
                <p dir="auto" className="break-words">{claim.text}</p>
                {claim.reversal_condition && <p className="break-words text-muted-foreground">
                  {t("desk.reversal")} <bdi>{claim.reversal_condition}</bdi>
                </p>}
                {claim.evidence_ids.map((id) => cite(id, debate.node_id, round.snapshot_id))}
              </li>)}
              {round.rebuttals.map((reply) => <li key={`${reply.side}/${reply.target_claim_id}`} className="space-y-1 py-2 text-sm">
                <p className="break-words font-medium">{t(`desk.${reply.side}`)} · {t(`desk.stances.${reply.stance}`)} <bdi>{reply.target_claim_id}</bdi></p>
                <p dir="auto" className="break-words">{reply.text}</p>
                {reply.evidence_ids.map((id) => cite(id, debate.node_id, round.snapshot_id))}
              </li>)}
            </ul>
          </details>)}
          {debate.unresolved.length > 0 && <>
            <h4 className="text-sm font-medium">{t("desk.unresolved")}</h4>
            <ul className="space-y-1 text-sm text-muted-foreground">
              {debate.unresolved.map((entry, index) => <li key={index} className="break-words">
                {entry.side && t(`desk.${entry.side}`)} <bdi>{entry.claim_id} {entry.reason}</bdi>
              </li>)}
            </ul>
          </>}
        </div>)}
      </section>}
    </aside>
  </div>;
}
