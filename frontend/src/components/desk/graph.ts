import type { DeskCard, DeskDefinition, DeskKind, DeskNode } from "./types";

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

// Use the same topological levels as the compiler. Bindings carry data, not control order.
export function controlStages(definition: DeskDefinition): string[][] {
  const incoming = new Map(definition.nodes.map((node) => [node.node_id, 0]));
  const outgoing = new Map(definition.nodes.map((node) => [node.node_id, [] as string[]]));
  for (const { source, target, binding } of definition.edges) {
    if (binding || !outgoing.has(source) || !incoming.has(target)) continue;
    outgoing.get(source)!.push(target);
    incoming.set(target, incoming.get(target)! + 1);
  }

  const pending = new Map(definition.nodes.map((node) => [node.node_id, node]));
  const stages: string[][] = [];
  while (pending.size) {
    const ready = [...pending.values()].filter((node) => incoming.get(node.node_id) === 0);
    // Keep steps visible in an invalid draft so the user can repair it.
    if (!ready.length) {
      const remaining = [...pending.values()].filter((node) => !isEndpoint(node));
      if (remaining.length) stages.push(remaining.map((node) => node.node_id));
      break;
    }
    const roles = ready.filter((node) => !isEndpoint(node)).map((node) => node.node_id);
    if (roles.length) stages.push(roles);
    for (const { node_id } of ready) {
      pending.delete(node_id);
      for (const next of outgoing.get(node_id)!) incoming.set(next, incoming.get(next)! - 1);
    }
  }
  return stages;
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
