import { useId, useRef, type CSSProperties, type DragEvent } from "react";
import { useTranslation } from "react-i18next";
import type { DeskDefinition, DeskNode, DeskPosition } from "./types";
import { isEndpoint } from "./graph";
import "./deskCanvas.css";

export const ROLE_DRAG_TYPE = "application/x-vibe-desk-role";
const NODE_DRAG_TYPE = "application/x-vibe-desk-node";
const nodeWidth = 160;
const nodeHeight = 56;
const gridStep = 16;

export function defaultPosition(index: number): DeskPosition {
  return { x: 24 + index * 232, y: 64 };
}

interface Props {
  definition: DeskDefinition;
  selected: string;
  label: (node: DeskNode) => string;
  rtl: boolean;
  select: (id: string) => void;
  add: (roleId: string, position: DeskPosition) => void;
  move: (id: string, position: DeskPosition) => void;
}

export function DeskCanvas({ definition, selected, label, rtl, select, add, move }: Props) {
  const { t } = useTranslation();
  const stage = useRef<HTMLDivElement>(null);
  const arrowId = useId();
  const arranged = [...definition.nodes].sort((a, b) => {
    const index = (node: DeskNode) => node.kind === "collect" ? 0 : node.kind === "report" ? 2 : 1;
    return index(a) - index(b);
  });
  const positions = new Map(arranged.map((node, index) => [
    node.node_id, node.position ?? defaultPosition(index),
  ]));
  const deltaX = Math.max(0, 16 - Math.min(...Array.from(positions.values(), (pos) => pos.x)));
  const deltaY = Math.max(0, 16 - Math.min(...Array.from(positions.values(), (pos) => pos.y)));
  const width = Math.max(500, ...Array.from(positions.values(), ({ x }) => x + deltaX + nodeWidth + 24));
  const height = Math.max(216, ...Array.from(positions.values(), ({ y }) => y + deltaY + nodeHeight + 32));

  function drop(event: DragEvent) {
    event.preventDefault();
    const bounds = stage.current?.getBoundingClientRect();
    if (!bounds) return;
    const position = {
      x: Math.round(((rtl ? bounds.right - event.clientX : event.clientX - bounds.left) - nodeWidth / 2) / gridStep) * gridStep - deltaX,
      y: Math.round((event.clientY - bounds.top - nodeHeight / 2) / gridStep) * gridStep - deltaY,
    };
    const roleId = event.dataTransfer.getData(ROLE_DRAG_TYPE);
    const nodeId = event.dataTransfer.getData(NODE_DRAG_TYPE);
    if (roleId) add(roleId, position);
    else if (nodeId) move(nodeId, position);
  }

  function lines() {
    return definition.edges.filter((edge) => !edge.binding).map(({ source, target }) => {
      const a = positions.get(source);
      const b = positions.get(target);
      if (!a || !b) return null;
      const forwards = a.x <= b.x;
      const x1 = a.x + deltaX + (forwards ? nodeWidth : 0);
      const x2 = b.x + deltaX + (forwards ? -5 : nodeWidth + 5);
      const y1 = a.y + deltaY + nodeHeight / 2;
      const y2 = b.y + deltaY + nodeHeight / 2;
      const bend = Math.max(26, Math.abs(x2 - x1) / 2) * (forwards ? 1 : -1);
      return <path key={JSON.stringify([source, target])}
        d={`M ${x1} ${y1} C ${x1 + bend} ${y1}, ${x2 - bend} ${y2}, ${x2} ${y2}`}
        markerEnd={`url(#${arrowId})`} stroke="currentColor" strokeWidth="1.5" fill="none" />;
    });
  }

  return (
    <div className="desk-canvas rounded-lg border bg-muted/30">
      <div ref={stage} className="desk-stage"
        style={{ "--stage-width": `${width}px`, "--stage-height": `${height}px` } as CSSProperties}
        onDragOver={(event) => {
          if (event.dataTransfer.types.includes(ROLE_DRAG_TYPE) || event.dataTransfer.types.includes(NODE_DRAG_TYPE)) {
            event.preventDefault();
            event.dataTransfer.dropEffect = event.dataTransfer.types.includes(ROLE_DRAG_TYPE) ? "copy" : "move";
          }
        }} onDrop={drop}>
        <svg width={width} height={height} aria-hidden="true" className="desk-flow text-primary/70">
          <defs><marker id={arrowId} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">
            <path d="M 0 0 L 8 4 L 0 8 Z" fill="currentColor" />
          </marker></defs>
          <g transform={rtl ? `translate(${width} 0) scale(-1 1)` : undefined}>{lines()}</g>
        </svg>
        {arranged.map((node) => {
          const position = positions.get(node.node_id)!;
          const fixed = isEndpoint(node);
          return <button key={node.node_id} type="button" className="desk-node" aria-pressed={selected === node.node_id}
            style={{
              "--node-inline": `${position.x + deltaX}px`, "--node-top": `${position.y + deltaY}px`,
              "--node-width": `${nodeWidth}px`, "--node-height": `${nodeHeight}px`,
            } as CSSProperties}
            title={label(node)} onClick={() => select(node.node_id)} draggable={!fixed}
            onDragStart={(event) => {
              event.dataTransfer.effectAllowed = "move";
              event.dataTransfer.setData(NODE_DRAG_TYPE, node.node_id);
            }}
            onKeyDown={(event) => {
              if (fixed || !event.shiftKey) return;
              const sign = rtl ? -1 : 1;
              const deltas: Partial<Record<string, [number, number]>> = {
                ArrowLeft: [-gridStep * sign, 0], ArrowRight: [gridStep * sign, 0],
                ArrowUp: [0, -gridStep], ArrowDown: [0, gridStep],
              };
              const delta = deltas[event.key];
              if (!delta) return;
              event.preventDefault();
              move(node.node_id, { x: position.x + delta[0], y: position.y + delta[1] });
            }}>
            <span className="desk-node-label" dir="auto">{label(node)}</span>
            {fixed && <span className="text-xs text-muted-foreground">{t("desk.fixed")}</span>}
          </button>;
        })}
      </div>
    </div>
  );
}
