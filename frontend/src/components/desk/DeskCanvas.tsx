import { Fragment, useLayoutEffect, useRef, useState, type DragEvent } from "react";
import { ArrowRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { DeskNode } from "./types";
import "./deskCanvas.css";

export const REBUTTAL_DRAG_TYPE = "application/x-vibe-desk-rebuttal";
export const ROLE_DRAG_TYPE = "application/x-vibe-desk-role";
export const STEP_DRAG_TYPE = "application/x-vibe-desk-step";

export interface StageTarget {
  index: number;
  insert: boolean;
}

interface Props {
  nodes: DeskNode[];
  stages: string[][];
  paired: ReadonlySet<string>;
  rounds: (node: DeskNode) => number;
  setRounds: (node: DeskNode, rounds: number) => void;
  addedNode: string;
  selected: string;
  label: (node: DeskNode) => string;
  stageLabel: (index: number) => string;
  disabled: boolean;
  select: (id: string) => void;
  add: (roleId: string, target: StageTarget) => void;
  move: (id: string, target: StageTarget) => void;
}

export function DeskCanvas({ nodes, stages, paired, rounds, setRounds, addedNode, selected, label, stageLabel, disabled, select, add, move }: Props) {
  const { t } = useTranslation();
  const newButton = useRef<HTMLButtonElement>(null);
  const [dropTarget, setDropTarget] = useState("");
  const byId = new Map(nodes.map((node) => [node.node_id, node]));
  const start = nodes.find((node) => node.kind === "collect");
  const end = nodes.find((node) => node.kind === "report");

  useLayoutEffect(() => {
    if (!addedNode) return;
    newButton.current?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
    newButton.current?.focus({ preventScroll: true });
  }, [addedNode]);

  function dropProps(target: StageTarget) {
    const key = `${target.index}:${target.insert}`;
    return {
      "data-drop-active": dropTarget === key || undefined,
      onDragOver(event: DragEvent<HTMLElement>) {
        const isRole = event.dataTransfer.types.includes(ROLE_DRAG_TYPE);
        const isStep = event.dataTransfer.types.includes(STEP_DRAG_TYPE);
        if (disabled || (!isRole && !isStep)) return;
        event.preventDefault();
        event.stopPropagation();
        event.dataTransfer.dropEffect = isRole ? "copy" : "move";
        setDropTarget(key);
      },
      onDrop(event: DragEvent<HTMLElement>) {
        if (disabled) return;
        event.preventDefault();
        event.stopPropagation();
        setDropTarget("");
        const role = event.dataTransfer.getData(ROLE_DRAG_TYPE);
        const step = event.dataTransfer.getData(STEP_DRAG_TYPE);
        if (role) add(role, target);
        else if (step) move(step, target);
      },
    };
  }

  function stepButton(node: DeskNode, fixed = false) {
    const blind = node.kind === "debate" || paired.has(node.node_id);
    const rebuttal = blind && rounds(node) === 2;
    const key = `debate:${node.node_id}`;
    const step = <button key={node.node_id} type="button" className="desk-step"
      aria-label={label(node)} aria-description={blind ? t("desk.playbook.blindDebate") : undefined}
      ref={node.node_id === addedNode ? newButton : undefined} aria-pressed={selected === node.node_id}
      onClick={() => select(node.node_id)} draggable={!fixed && !disabled}
      onDragStart={fixed ? undefined : (event) => {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData(STEP_DRAG_TYPE, node.node_id);
      }}>
      <bdi>{label(node)}</bdi>
      {blind && (
        <span aria-hidden="true" className="text-xs font-normal text-muted-foreground">{t("desk.playbook.blindDebate")}</span>
      )}
    </button>;
    if (!blind) return step;
    return <div key={node.node_id} className="desk-debate" data-drop-active={dropTarget === key || undefined}
      onDragOver={(event) => {
        if (disabled || !event.dataTransfer.types.includes(REBUTTAL_DRAG_TYPE)) return;
        event.preventDefault();
        event.stopPropagation();
        event.dataTransfer.dropEffect = "copy";
        setDropTarget(key);
      }}
      onDrop={(event) => {
        if (disabled || event.dataTransfer.getData(REBUTTAL_DRAG_TYPE) !== "2") return;
        event.preventDefault();
        event.stopPropagation();
        setDropTarget("");
        select(node.node_id);
        if (!rebuttal) setRounds(node, 2);
      }}>
      {step}
      <label className="flex min-h-9 cursor-pointer items-center gap-2 px-2 py-1 text-xs">
        <input type="checkbox" disabled={disabled} checked={rebuttal}
          aria-label={t("desk.playbook.rebuttalFor", { role: label(node) })}
          onChange={(event) => setRounds(node, event.target.checked ? 2 : 1)} />
        {t("desk.playbook.rebuttal")}
      </label>
    </div>;
  }

  function connector(index: number) {
    return <div className="desk-stage-connector" {...dropProps({ index, insert: true })}>
      <ArrowRight aria-hidden="true" size={19} className="rtl:rotate-180" />
    </div>;
  }

  return <div className="desk-canvas rounded-lg border bg-muted/30" onDragEnd={() => setDropTarget("")}
    onDragLeave={(event) => {
      if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDropTarget("");
    }}>
    <div className="desk-stage" {...dropProps({ index: stages.length, insert: true })}>
      {start && <div className="desk-stage-column desk-stage-endpoint">{stepButton(start, true)}</div>}
      {stages.map((ids, index) => {
        const steps = ids.flatMap((id) => byId.get(id) ?? []);
        const parallel = steps.filter((step) => step.kind !== "debate" && !paired.has(step.node_id)).length > 1;
        return <Fragment key={JSON.stringify(ids)}>
          {connector(index)}
          <section className="desk-stage-column" aria-label={stageLabel(index)} {...dropProps({ index, insert: false })}>
            <h3 className="text-xs font-semibold">{stageLabel(index)}</h3>
            {parallel && <p className="text-xs text-muted-foreground">{t("desk.playbook.parallel")}</p>}
            <div className="space-y-2">{steps.map((node) => stepButton(node))}</div>
          </section>
        </Fragment>;
      })}
      {connector(stages.length)}
      {end && <div className="desk-stage-column desk-stage-endpoint">{stepButton(end, true)}</div>}
    </div>
  </div>;
}
