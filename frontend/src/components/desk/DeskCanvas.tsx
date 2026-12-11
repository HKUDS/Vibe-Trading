import { useId, useImperativeHandle, useLayoutEffect, useRef, type CSSProperties, type DragEvent, type Ref } from "react";
import { useTranslation } from "react-i18next";
import type { DeskDefinition, DeskEdge, DeskNode, DeskPosition } from "./types";
import { deskNodeSize, deskNodesOverlap, isEndpoint, layoutDeskNodes } from "./graph";
import "./deskCanvas.css";

export const ROLE_DRAG_TYPE = "application/x-vibe-desk-role";
const NODE_DRAG_TYPE = "application/x-vibe-desk-node";
const { width: nodeWidth, height: nodeHeight } = deskNodeSize;
const gridStep = 16;
const padding = 16;

export interface DeskCanvasHandle {
  placeRole: () => DeskPosition;
}

interface Props {
  ref: Ref<DeskCanvasHandle>;
  definition: DeskDefinition;
  placements: ReadonlyMap<string, DeskPosition>;
  addedNode: string;
  selected: string;
  selectedEdge?: DeskEdge;
  label: (node: DeskNode) => string;
  rtl: boolean;
  disabled: boolean;
  select: (id: string) => void;
  selectEdge: (edge: DeskEdge) => void;
  removeEdge: (edge: DeskEdge) => void;
  add: (roleId: string, position: DeskPosition) => void;
  move: (id: string, position: DeskPosition) => void;
}

export function DeskCanvas({
  ref, definition, placements, addedNode, selected, selectedEdge, label, rtl,
  disabled, select, selectEdge, removeEdge, add, move,
}: Props) {
  const { t } = useTranslation();
  const view = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const newButton = useRef<HTMLButtonElement>(null);
  const arrowId = useId();
  const { nodes, positions } = layoutDeskNodes(definition, placements);
  const occupied = [...positions.values()];
  const edges = definition.edges.filter((edge) => !edge.binding && positions.has(edge.source) && positions.has(edge.target));
  const deltaX = Math.max(0, padding - Math.min(...occupied.map((pos) => pos.x)));
  const deltaY = Math.max(0, padding * 2 - Math.min(...occupied.map((pos) => pos.y)));
  const width = Math.max(nodeWidth + padding * 2, ...occupied.map(({ x }) => x + deltaX + nodeWidth + padding));
  const height = Math.max(420, ...occupied.map(({ y }) => y + deltaY + nodeHeight + padding * 2));

  useLayoutEffect(() => {
    const canvas = view.current;
    if (!canvas) return;
    const main = canvas.closest("main");
    function fit() {
      if (!canvas) return;
      const top = canvas.getBoundingClientRect().top + (main?.scrollTop ?? window.scrollY);
      canvas.style.setProperty("--canvas-top", `${Math.round(top)}px`);
    }
    fit();
    window.addEventListener("resize", fit);
    const observer = typeof ResizeObserver === "undefined" ? undefined : new ResizeObserver(fit);
    const editor = canvas.closest(".desk-editor");
    if (editor) observer?.observe(editor);
    return () => {
      window.removeEventListener("resize", fit);
      observer?.disconnect();
    };
  }, []);

  useLayoutEffect(() => {
    if (!addedNode) return;
    newButton.current?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
    newButton.current?.focus({ preventScroll: true });
  }, [addedNode]);

  function findPlacement(preferred?: DeskPosition): DeskPosition {
    const viewport = view.current?.getBoundingClientRect();
    const bounds = stage.current?.getBoundingClientRect();
    if (!viewport || !bounds || !viewport.width) return preferred ?? { x: padding, y: 128 };
    const startX = Math.ceil(((rtl ? bounds.right - viewport.right : viewport.left - bounds.left) + padding - deltaX) / gridStep) * gridStep;
    const endX = startX + Math.max(0, viewport.width - nodeWidth - padding * 2);
    const startY = Math.ceil((Math.max(padding * 2, viewport.top - bounds.top + padding) - deltaY) / gridStep) * gridStep;
    const endY = startY + Math.max(0, viewport.height - nodeHeight - padding * 2);
    const available = (candidate: DeskPosition) => occupied.every((other) => !deskNodesOverlap(candidate, other));

    let best: DeskPosition | undefined;
    let distance = Infinity;
    for (let y = startY; y <= endY; y += gridStep) {
      for (let x = startX; x <= endX; x += gridStep) {
        const candidate = { x, y };
        if (!available(candidate)) continue;
        if (!preferred) return candidate;
        const offset = Math.hypot(x - preferred.x, y - preferred.y);
        if (offset < distance) {
          best = candidate;
          distance = offset;
        }
      }
    }
    if (best) return best;
    // A full viewport gets one new row, revealed by the insertion effect.
    let y = endY + gridStep;
    while (!available({ x: startX, y })) y += gridStep;
    return { x: startX, y };
  }

  useImperativeHandle(ref, () => ({ placeRole: findPlacement }));

  function drop(event: DragEvent) {
    if (disabled) return;
    const roleId = event.dataTransfer.getData(ROLE_DRAG_TYPE);
    const nodeId = event.dataTransfer.getData(NODE_DRAG_TYPE);
    if (!roleId && !nodeId) return;
    event.preventDefault();
    const bounds = stage.current?.getBoundingClientRect();
    if (!bounds) return;
    const position = {
      x: Math.round(((rtl ? bounds.right - event.clientX : event.clientX - bounds.left) - nodeWidth / 2) / gridStep) * gridStep - deltaX,
      y: Math.round((event.clientY - bounds.top - nodeHeight / 2) / gridStep) * gridStep - deltaY,
    };
    if (roleId) add(roleId, findPlacement(position));
    else if (nodeId) move(nodeId, position);
  }

  function anchorY(edge: DeskEdge, end: "source" | "target") {
    const opposite = end === "source" ? "target" : "source";
    const incident = edges.filter((other) => other[end] === edge[end]).sort((a, b) =>
      positions.get(a[opposite])!.y - positions.get(b[opposite])!.y);
    const spacing = Math.min(14, (nodeHeight - padding) / incident.length);
    return positions.get(edge[end])!.y + deltaY + nodeHeight / 2 +
      (incident.indexOf(edge) - (incident.length - 1) / 2) * spacing;
  }

  function connectionPath(edge: DeskEdge, a: DeskPosition, b: DeskPosition) {
    const forward = a.x <= b.x;
    const x1 = a.x + deltaX + (forward ? nodeWidth : 0);
    const x2 = b.x + deltaX + (forward ? -4 : nodeWidth + 4);
    const y1 = anchorY(edge, "source");
    const y2 = anchorY(edge, "target");
    const bend = (x2 - x1) / 2;
    const between = occupied.filter((pos) => pos !== a && pos !== b &&
      pos.x + deltaX < x2 && pos.x + deltaX + nodeWidth > x1);
    const crossesNode = between.some(({ y }) =>
      y + deltaY < Math.max(y1, y2) && y + deltaY + nodeHeight > Math.min(y1, y2));
    if (forward && crossesNode && x2 - x1 > nodeWidth) {
      const above = Math.min(a.y, b.y, ...between.map(({ y }) => y)) + deltaY - padding;
      const below = Math.max(a.y, b.y, ...between.map(({ y }) => y)) + deltaY + nodeHeight + padding;
      const lane = y1 + y2 < above + below ? above : below;
      return `M ${x1} ${y1} H ${x1 + 12} V ${lane} H ${x2 - 12} V ${y2} H ${x2}`;
    }
    return `M ${x1} ${y1} C ${x1 + bend} ${y1}, ${x2 - bend} ${y2}, ${x2} ${y2}`;
  }

  return (
    <div ref={view} className="desk-canvas rounded-lg border bg-muted/30">
      <div ref={stage} className="desk-stage"
        style={{ "--stage-width": `${width}px`, "--stage-height": `${height}px` } as CSSProperties}
        onDragOver={(event) => {
          if (!disabled && (event.dataTransfer.types.includes(ROLE_DRAG_TYPE) || event.dataTransfer.types.includes(NODE_DRAG_TYPE))) {
            event.preventDefault();
            event.dataTransfer.dropEffect = event.dataTransfer.types.includes(ROLE_DRAG_TYPE) ? "copy" : "move";
          }
        }} onDrop={drop}>
        <svg width={width} height={height} className="desk-flow">
          <defs><marker id={arrowId} viewBox="0 0 8 8" refX="8" refY="4" markerWidth="5" markerHeight="5" orient="auto">
            <path d="M 0 0 L 8 4 L 0 8 Z" fill="context-stroke" />
          </marker></defs>
          <g transform={rtl ? `translate(${width} 0) scale(-1 1)` : undefined}>
            {edges.map((edge) => {
              const a = positions.get(edge.source);
              const b = positions.get(edge.target);
              const source = nodes.find((node) => node.node_id === edge.source);
              const target = nodes.find((node) => node.node_id === edge.target);
              if (!a || !b || !source || !target) return null;
              const path = connectionPath(edge, a, b);
              return <g key={JSON.stringify([edge.source, edge.target])} className="desk-flow-edge" role="button"
                tabIndex={disabled ? -1 : 0} aria-pressed={edge === selectedEdge}
                aria-label={t("desk.connection", { from: label(source), to: label(target) })}
                onClick={(event) => {
                  if (disabled) return;
                  event.currentTarget.focus();
                  selectEdge(edge);
                }} onKeyDown={(event) => {
                  if (disabled) return;
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    selectEdge(edge);
                  }
                  if (event.key === "Delete" || event.key === "Backspace") {
                    event.preventDefault();
                    removeEdge(edge);
                  }
                }}>
                <path className="desk-flow-hit" d={path} />
                <path className="desk-flow-line" d={path} markerEnd={`url(#${arrowId})`} />
              </g>;
            })}
          </g>
        </svg>
        {nodes.map((node) => {
          const position = positions.get(node.node_id)!;
          const fixed = isEndpoint(node);
          return <button key={node.node_id} type="button" className="desk-node" aria-pressed={selected === node.node_id}
            ref={node.node_id === addedNode ? newButton : undefined}
            style={{
              "--node-inline": `${position.x + deltaX}px`, "--node-top": `${position.y + deltaY}px`,
              "--node-width": `${nodeWidth}px`, "--node-height": `${nodeHeight}px`,
            } as CSSProperties}
            title={label(node)} onClick={() => select(node.node_id)} draggable={!fixed && !disabled}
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
