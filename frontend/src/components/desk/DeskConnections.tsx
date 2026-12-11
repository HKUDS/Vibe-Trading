import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { portsFor, reachable } from "./graph";
import { deskButton, deskField } from "./ui";
import type { DeskCard, DeskDefinition, DeskEdge, DeskNode } from "./types";

interface Props {
  definition: DeskDefinition;
  cards: DeskCard[];
  label: (node: DeskNode) => string;
  change: (edges: DeskEdge[]) => void;
}

export function DeskConnections({ definition, cards, label, change }: Props) {
  const { t } = useTranslation();
  const [sourceId, setSourceId] = useState("");
  const [targetId, setTargetId] = useState("");
  const [output, setOutput] = useState("");
  const [input, setInput] = useState("");
  const [required, setRequired] = useState(true);
  const [error, setError] = useState("");
  const summary = useRef<HTMLElement>(null);
  const source = definition.nodes.find((node) => node.node_id === sourceId);
  const target = definition.nodes.find((node) => node.node_id === targetId);
  const outputs = portsFor(source, cards, "output");
  const inputs = portsFor(target, cards, "input");
  const selectedOutput = outputs.find((port) => port.name === output);
  const eligibleInputs = inputs.filter((port) => port.schema === selectedOutput?.schema);

  function connect(binding: boolean) {
    if (!source || !target) return;
    setError("");
    const exists = definition.edges.some((edge) => edge.source === sourceId && edge.target === targetId &&
      (binding ? edge.binding?.output_port === output && edge.binding?.input_port === input : !edge.binding));
    if (exists) {
      setError(t("desk.duplicate"));
      return;
    }
    if (!binding && reachable(definition.edges, targetId).has(sourceId)) {
      setError(t("desk.cycle"));
      return;
    }
    if (binding && !reachable(definition.edges, sourceId).has(targetId)) {
      setError(t("desk.requiresPath"));
      return;
    }
    change([...definition.edges, {
      source: sourceId, target: targetId, ...(binding ? { binding: { output_port: output, input_port: input, required } } : {}),
    }]);
  }

  return <details className="space-y-3 rounded-lg border bg-card p-3 sm:p-4">
    <summary ref={summary} className="cursor-pointer font-semibold">{t("desk.connections")}</summary>
    <div className="grid min-w-0 gap-2 sm:grid-cols-2">
      <label className="grid min-w-0 gap-1 text-sm">{t("desk.from")}
        <select className={deskField} value={source?.node_id ?? ""} onChange={(event) => {
          setSourceId(event.target.value); setOutput(""); setInput(""); setError("");
        }}>
          <option value="">{t("desk.selectStep")}</option>
          {definition.nodes.filter((node) => node.kind !== "report").map((node) =>
            <option key={node.node_id} value={node.node_id}>{label(node)}</option>)}
        </select>
      </label>
      <label className="grid min-w-0 gap-1 text-sm">{t("desk.to")}
        <select className={deskField} value={target?.node_id ?? ""} onChange={(event) => {
          setTargetId(event.target.value); setInput(""); setError("");
        }}>
          <option value="">{t("desk.selectStep")}</option>
          {definition.nodes.filter((node) => node.kind !== "collect").map((node) =>
            <option key={node.node_id} value={node.node_id}>{label(node)}</option>)}
        </select>
      </label>
    </div>
    <button type="button" className={deskButton} disabled={!source || !target} onClick={() => connect(false)}>
      {t("desk.addConnection")}
    </button>
    <details className="space-y-3 border-t pt-3">
      <summary className="cursor-pointer text-sm font-medium">{t("desk.bindings")}</summary>
      <div className="grid min-w-0 gap-2 sm:grid-cols-2">
        <label className="grid min-w-0 gap-1 text-sm">{t("desk.output")}
          <select className={deskField} value={selectedOutput?.name ?? ""} onChange={(event) => { setOutput(event.target.value); setInput(""); }}>
            <option value="">{t("desk.selectPort")}</option>
            {outputs.map((port) => <option key={port.name} value={port.name}>{port.name}</option>)}
          </select>
        </label>
        <label className="grid min-w-0 gap-1 text-sm">{t("desk.input")}
          <select className={deskField} value={input} onChange={(event) => setInput(event.target.value)}>
            <option value="">{t("desk.selectPort")}</option>
            {eligibleInputs.map((port) => <option key={port.name} value={port.name}>{port.name}</option>)}
          </select>
        </label>
      </div>
      <label className="flex min-h-8 items-center gap-2 text-sm">
        <input type="checkbox" checked={required} onChange={(event) => setRequired(event.target.checked)} />
        {t("desk.required")}
      </label>
      <button type="button" className={deskButton} onClick={() => connect(true)}
        disabled={!source || !target || !selectedOutput || !eligibleInputs.some((port) => port.name === input)}>
        {t("desk.addBinding")}
      </button>
    </details>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    <ul className="divide-y border-t">
      {definition.edges.map((edge, index) => {
        const source = definition.nodes.find((node) => node.node_id === edge.source);
        const target = definition.nodes.find((node) => node.node_id === edge.target);
        const from = [source ? label(source) : edge.source, edge.binding?.output_port].filter(Boolean).join(" / ");
        const to = [target ? label(target) : edge.target, edge.binding?.input_port].filter(Boolean).join(" / ");
        const description = t("desk.connection", { from, to });
        return <li key={JSON.stringify([edge.source, edge.target, edge.binding?.output_port, edge.binding?.input_port, index])}
          className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
          <span className="min-w-0 break-words">{description}</span>
          {edge.binding && <label className="flex min-h-8 items-center gap-2 text-sm">
            <input type="checkbox" checked={edge.binding.required ?? true}
              aria-label={t("desk.requiredConnection", { connection: description })}
              onChange={(event) => change(definition.edges.map((other, i) => i === index ?
                { ...other, binding: { ...edge.binding!, required: event.target.checked } } : other))} />
            {t("desk.required")}
          </label>}
          <button type="button" className={deskButton} aria-label={t("desk.removeConnection", { connection: description })}
            onClick={() => {
              change(definition.edges.filter((_, i) => i !== index));
              summary.current?.focus();
            }}>{t("desk.remove")}</button>
        </li>;
      })}
    </ul>
  </details>;
}
