import { useLayoutEffect, useRef, useState } from "react";
import { ArrowDown, ArrowUp, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { deskButton, deskField } from "./ui";
import type { DeskDefinition, DeskNode, DeskPlaybookOptions } from "./types";

interface Props {
  definition: DeskDefinition;
  stages: string[][];
  pairs: NonNullable<DeskPlaybookOptions["blind_pairs"]>;
  paired: ReadonlySet<string>;
  label: (node: DeskNode) => string;
  change: (options: Partial<DeskPlaybookOptions>) => void;
}

export function DeskPlaybookDetails({ definition, stages, pairs, paired, label, change }: Props) {
  const { t, i18n } = useTranslation();
  const [firstSeat, setFirstSeat] = useState("");
  const [secondSeat, setSecondSeat] = useState("");
  const lastSection = useRef<HTMLInputElement>(null);
  const focusNewSection = useRef(false);
  const stageOf = new Map(stages.flatMap((stage, index) => stage.map((id) => [id, index] as const)));
  const available = definition.nodes.filter((node) => node.kind === "role" && !paired.has(node.node_id));
  const canPairWith = (node: DeskNode, id: string) => node.node_id !== id && stageOf.get(node.node_id) === stageOf.get(id);
  const bulls = available.filter((node) => available.some((other) => canPairWith(other, node.node_id)));
  const bull = bulls.some((node) => node.node_id === firstSeat) ? firstSeat : "";
  const bears = bull ? available.filter((node) => canPairWith(node, bull)) : [];
  const bear = bears.some((node) => node.node_id === secondSeat) ? secondSeat : "";
  const nodesById = new Map(definition.nodes.map((node) => [node.node_id, node]));
  const sections = definition.playbook?.report_sections ??
    (definition.nodes.find((node) => node.kind === "report")?.inputs ?? []).map(({ name }) => {
      const heading = name.replace(/[_-]/g, " ");
      return heading.charAt(0).toUpperCase() + heading.slice(1);
    });
  const number = new Intl.NumberFormat(i18n.resolvedLanguage);

  useLayoutEffect(() => {
    if (!focusNewSection.current) return;
    focusNewSection.current = false;
    lastSection.current?.focus();
  });

  function addPair() {
    if (!bull || !bear) return;
    change({ blind_pairs: [...pairs, [bull, bear]] });
    setFirstSeat("");
    setSecondSeat("");
  }

  function moveSection(index: number, delta: number) {
    const next = [...sections];
    next.splice(index + delta, 0, ...next.splice(index, 1));
    change({ report_sections: next });
  }

  return <div className="grid items-start gap-4 xl:grid-cols-2">
    <section className="min-w-0 space-y-3 rounded-lg border bg-card p-3 sm:p-4" aria-labelledby="desk-blind-pairs">
      <h2 id="desk-blind-pairs" className="font-semibold">{t("desk.playbook.blindPairs")}</h2>
      {pairs.length > 0 && <ul className="divide-y border-y">
        {pairs.map(([bullId, bearId], index) => {
          const first = nodesById.get(bullId);
          const second = nodesById.get(bearId);
          return <li key={bullId} className="flex items-center justify-between gap-2 py-2">
            <dl className="grid min-w-0 gap-x-3 gap-y-1 text-sm [grid-template-columns:auto_minmax(0,1fr)]">
              <dt className="text-muted-foreground">{t("desk.playbook.bullSeat")}</dt>
              <dd className="break-words"><bdi>{first ? label(first) : bullId}</bdi></dd>
              <dt className="text-muted-foreground">{t("desk.playbook.bearSeat")}</dt>
              <dd className="break-words"><bdi>{second ? label(second) : bearId}</bdi></dd>
            </dl>
            <button type="button" className={deskButton}
              aria-label={t("desk.playbook.removePair", { number: number.format(index + 1) })}
              onClick={() => change({ blind_pairs: pairs.filter((_, i) => i !== index) })}>
              <X size={16} aria-hidden="true" />
            </button>
          </li>;
        })}
      </ul>}
      {bulls.length === 0 ? <p className="text-sm text-muted-foreground">{t("desk.playbook.pairHint")}</p> :
        <>
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="grid min-w-0 gap-1 text-sm">{t("desk.playbook.bullSeat")}
              <select className={deskField} value={bull} onChange={(event) => {
                setFirstSeat(event.target.value);
                setSecondSeat("");
              }}>
                <option value="">{t("desk.selectStep")}</option>
                {bulls.map((node) => <option key={node.node_id} value={node.node_id}>{label(node)}</option>)}
              </select>
            </label>
            <label className="grid min-w-0 gap-1 text-sm">{t("desk.playbook.bearSeat")}
              <select className={deskField} disabled={!bull} value={bear} onChange={(event) => setSecondSeat(event.target.value)}>
                <option value="">{t("desk.selectStep")}</option>
                {bears.map((node) => <option key={node.node_id} value={node.node_id}>{label(node)}</option>)}
              </select>
            </label>
          </div>
          <button type="button" className={deskButton} disabled={!bull || !bear} onClick={addPair}>
            {t("desk.playbook.addPair")}
          </button>
        </>}
    </section>
    <section className="min-w-0 space-y-3 rounded-lg border bg-card p-3 sm:p-4" aria-labelledby="desk-report-sections">
      <h2 id="desk-report-sections" className="font-semibold">{t("desk.playbook.reportSections")}</h2>
      <ol className="space-y-2">
        {sections.map((section, index) => {
          const args = { number: number.format(index + 1) };
          return <li key={index} className="flex flex-wrap gap-1">
            <input type="text" className={`${deskField} w-auto min-w-[7rem] flex-1`} dir="auto" required
              aria-label={t("desk.playbook.sectionTitle", args)} value={typeof section === "string" ? section : section.title}
              ref={index === sections.length - 1 ? lastSection : undefined}
              onChange={(event) => change({
                report_sections: sections.map((item, i) => i !== index ? item :
                  typeof item === "string" ? event.target.value : { ...item, title: event.target.value }),
              })} />
            <div className="flex gap-1">
              <button type="button" className={deskButton} aria-label={t("desk.playbook.moveSectionUp", args)}
                disabled={index === 0} onClick={() => moveSection(index, -1)}><ArrowUp size={16} aria-hidden="true" /></button>
              <button type="button" className={deskButton} aria-label={t("desk.playbook.moveSectionDown", args)}
                disabled={index === sections.length - 1} onClick={() => moveSection(index, 1)}><ArrowDown size={16} aria-hidden="true" /></button>
              <button type="button" className={deskButton} aria-label={t("desk.playbook.removeSection", args)}
                onClick={() => change({ report_sections: sections.filter((_, i) => i !== index) })}>
                <X size={16} aria-hidden="true" />
              </button>
            </div>
          </li>;
        })}
      </ol>
      <button type="button" className={deskButton} onClick={() => {
        focusNewSection.current = true;
        change({ report_sections: [...sections, ""] });
      }}>{t("desk.playbook.addSection")}</button>
    </section>
  </div>;
}
