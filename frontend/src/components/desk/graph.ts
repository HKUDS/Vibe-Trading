import type { DeskCard, DeskDefinition, DeskKind, DeskNode, DeskPosition } from "./types";

export const isEndpoint = (node: DeskNode) => node.kind === "collect" || node.kind === "report";

const specializedKinds: Record<string, DeskKind> = {
  "builtin/bull_bear_debate": "debate",
  "builtin/independent_review": "review",
  "builtin/chair_decision": "chair",
};

export function newDeskNode(card: DeskCard, nodes: DeskNode[]): DeskNode {
  const base = card.role_id.split("/")[1].replace(/[^a-zA-Z0-9_-]/g, "_");
  const ids = new Set(nodes.map((node) => node.node_id));
  let id = base;
  for (let suffix = 2; ids.has(id); suffix += 1) id = `${base}_${suffix}`;
  return {
    node_id: id,
    kind: specializedKinds[card.role_id] ?? "role",
    role_ref: { role_id: card.role_id, revision: card.revision },
  };
}

export const deskNodeSize = { width: 128, height: 56 };
const columnGap = 36;
const rowGap = 16;
const columnStep = deskNodeSize.width + columnGap;
const rowStep = deskNodeSize.height + rowGap;

export function layoutDeskNodes(definition: DeskDefinition, placements: ReadonlyMap<string, DeskPosition>) {
  const order = new Map(definition.nodes.map((node, index) => [node.node_id, index]));
  const incoming = new Map(definition.nodes.map((node) => [node.node_id, 0]));
  const outgoing = new Map(definition.nodes.map((node) => [node.node_id, [] as string[]]));
  const depths = new Map(definition.nodes.map((node) => [node.node_id, 0]));
  for (const { source, target, binding } of definition.edges) {
    if (binding || !outgoing.has(source) || !incoming.has(target)) continue;
    outgoing.get(source)!.push(target);
    incoming.set(target, incoming.get(target)! + 1);
  }

  const queue = [...incoming].filter(([, count]) => count === 0).map(([id]) => id);
  for (const id of queue) {
    for (const next of outgoing.get(id)!) {
      depths.set(next, Math.max(depths.get(next)!, depths.get(id)! + 1));
      const remaining = incoming.get(next)! - 1;
      incoming.set(next, remaining);
      if (remaining === 0) queue.push(next);
    }
  }

  const rows: DeskNode[][] = [];
  const positions = new Map<string, DeskPosition>();
  for (const node of definition.nodes) {
    const position = node.position ?? placements.get(node.node_id);
    if (position) positions.set(node.node_id, position);
    const depth = depths.get(node.node_id)!;
    (rows[depth] ??= []).push(node);
  }

  const longest = rows.reduce((max, row) => Math.max(max, row.length), 0);
  for (const [column, row] of rows.entries()) {
    if (!row) continue;
    for (const [index, node] of row.entries()) {
      if (positions.has(node.node_id)) continue;
      const x = 16 + column * columnStep;
      let y = 48 + (index + (longest - row.length) / 2) * rowStep;
      while ([...positions.values()].some((other) => deskNodesOverlap({ x, y }, other))) y += rowStep;
      positions.set(node.node_id, { x, y });
    }
  }

  const nodes = [...definition.nodes].sort((a, b) =>
    depths.get(a.node_id)! - depths.get(b.node_id)! || order.get(a.node_id)! - order.get(b.node_id)!);
  return { nodes, positions };
}

export function deskNodesOverlap(a: DeskPosition, b: DeskPosition) {
  return Math.abs(a.x - b.x) < deskNodeSize.width + 8 && Math.abs(a.y - b.y) < deskNodeSize.height + 8;
}

export function portsFor(node: DeskNode | undefined, cards: DeskCard[], direction: "input" | "output") {
  if (!node) return [];
  const card = cards.find((item) => item.role_id === node.role_ref?.role_id);
  if (!card) return (direction === "input" ? node.inputs : node.outputs) ?? [];
  const mode = card.modes.find((item) => item.name === node.mode);
  const field = direction === "input" ? "input_ports" : "output_fields";
  const ports = mode?.[field] ?? card[field] ?? [];
  return direction === "input" ? [...ports, ...(node.additional_inputs ?? [])] : ports;
}

export function reachable(edges: DeskDefinition["edges"], start: string, backwards = false): Set<string> {
  const visited = new Set([start]);
  const queue = [start];
  for (const id of queue) {
    for (const edge of edges) {
      if (edge.binding) continue;
      const [source, target] = backwards ? [edge.target, edge.source] : [edge.source, edge.target];
      if (source === id && !visited.has(target)) {
        visited.add(target);
        queue.push(target);
      }
    }
  }
  return visited;
}

export function disconnectedNodes(definition: DeskDefinition) {
  const collect = definition.nodes.find((node) => node.kind === "collect");
  const report = definition.nodes.find((node) => node.kind === "report");
  if (!collect || !report) return [];
  const following = reachable(definition.edges, collect.node_id);
  const preceding = reachable(definition.edges, report.node_id, true);
  return definition.nodes.filter((node) => !following.has(node.node_id) || !preceding.has(node.node_id));
}
