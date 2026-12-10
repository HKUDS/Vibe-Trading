import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";
import { useTranslation } from "react-i18next";
import { isRtl } from "@/i18n";
import { api } from "@/lib/api";
import { DeskCanvas, ROLE_DRAG_TYPE, defaultPosition } from "./DeskCanvas";
import { DeskConnections } from "./DeskConnections";
import { disconnectedNodes, isEndpoint, newDeskNode, portsFor } from "./graph";
import { deskButton, deskField, deskPage, deskPrimary } from "./ui";
import type { DeskCard, DeskDefinition, DeskNode, DeskPosition, DeskRoleLibrary } from "./types";

const groupKeys = {
  "宏观": "macro", "固收与信用": "fixedIncome", "行业与公司": "companies", "量化": "quant",
  "加密": "crypto", "衍生品": "derivatives", "技术": "technical", "另类与情绪": "sentiment",
  "风险与组合": "risk", "辩论": "debate", "主席": "chair",
} as const;

interface Props { initial: DeskDefinition; library: DeskRoleLibrary }

export function DeskEditor({ initial, library }: Props) {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const [saved, setSaved] = useState(initial);
  const [document, setDocument] = useState(initial);
  const [selected, setSelected] = useState("");
  const [validation, setValidation] = useState<{ document: DeskDefinition; error: string }>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const canvasHeading = useRef<HTMLHeadingElement>(null);
  const activeNode = document.nodes.find((node) => node.node_id === selected);
  const activeCard = library.cards.find((card) => card.role_id === activeNode?.role_ref?.role_id);
  const dirty = document !== saved;
  const rtl = isRtl(i18n.language);
  const groups = new Map<string, DeskCard[]>();
  for (const card of library.cards) {
    const group = groups.get(card.group);
    if (group) group.push(card);
    else groups.set(card.group, [card]);
  }
  const zh = (i18n.resolvedLanguage ?? i18n.language).startsWith("zh");

  function cardName(card: DeskCard) {
    return zh ? card.name_zh : card.name_en;
  }

  function label(node: DeskNode) {
    if (node.kind === "report" || node.kind === "collect") return t(`desk.${node.kind}`);
    const card = library.cards.find((item) => item.role_id === node.role_ref?.role_id);
    if (!card) return node.node_id;
    const duplicate = document.nodes.some((other) => other !== node && other.role_ref?.role_id === card.role_id);
    return duplicate ? `${cardName(card)} (${node.node_id})` : cardName(card);
  }

  const disconnected = disconnectedNodes(document);

  useEffect(() => {
    if (!dirty) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        await api.desk.validate(document, controller.signal);
        if (!controller.signal.aborted) setValidation({ document, error: "" });
      } catch (error) {
        if (!controller.signal.aborted) setValidation({ document, error: (error as Error).message });
      }
    }, 250);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [document, dirty]);

  useEffect(() => {
    if (!dirty) return;
    function holdUnsaved(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = true;
    }
    window.addEventListener("beforeunload", holdUnsaved);
    return () => window.removeEventListener("beforeunload", holdUnsaved);
  }, [dirty]);

  function add(id: string, position?: DeskPosition) {
    const card = library.cards.find((item) => item.role_id === id);
    if (!card) return;
    const fallback = { ...defaultPosition(document.nodes.length - 1), y: 180 };
    const node = newDeskNode(card, document.nodes, position ?? fallback);
    setNotice("");
    setSelected(node.node_id);
    setDocument({ ...document, nodes: [...document.nodes, node] });
  }

  function updateNode(id: string, changes: Partial<DeskNode>) {
    setNotice("");
    setDocument({
      ...document,
      nodes: document.nodes.map((node) => node.node_id === id ? { ...node, ...changes } : node),
    });
  }

  function move(id: string, position: DeskPosition) {
    const node = document.nodes.find((node) => node.node_id === id);
    if (node && !isEndpoint(node)) updateNode(id, { position });
  }

  function removeNode(node: DeskNode) {
    if (isEndpoint(node)) return;
    setDocument({
      ...document, nodes: document.nodes.filter((item) => item !== node),
      edges: document.edges.filter((edge) => edge.source !== node.node_id && edge.target !== node.node_id),
    });
    setSelected("");
    canvasHeading.current?.focus();
  }

  async function save() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const persisted = await api.desk.save(document);
      setSaved(persisted);
      setDocument(persisted);
      setNotice(t("desk.saveComplete"));
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function deleteDefinition() {
    setBusy(true);
    setError("");
    try {
      await api.desk.remove(saved.definition_id, saved.revision);
      navigate("/desk", { replace: true });
    } catch (error) {
      setError((error as Error).message);
      setBusy(false);
    }
  }

  return <div className={deskPage} dir={rtl ? "rtl" : "ltr"}>
    <header className="flex flex-wrap items-end justify-between gap-3 border-b pb-4">
      <div className="min-w-0 space-y-2">
        {dirty ? <span className="text-sm text-muted-foreground">{t("desk.unsaved")}</span> :
          <Link to={`/desk?${new URLSearchParams({ definition: saved.definition_id })}`} className="text-sm text-primary underline underline-offset-4">{t("desk.back")}</Link>}
        <h1 className="break-all text-2xl font-semibold tracking-tight"><bdi>{saved.definition_id}</bdi></h1>
        <p className="text-sm text-muted-foreground">{t("desk.version", { revision: saved.revision, schema: saved.schema_version })}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={deskButton} disabled={busy || dirty} onClick={() => setConfirmDelete(true)}>{t("desk.delete")}</button>
        <button type="button" className={deskButton} disabled={busy || !dirty} onClick={() => {
          setDocument(saved); setSelected(""); setNotice(""); setError("");
        }}>{t("desk.discard")}</button>
        <button type="button" className={deskPrimary}
          disabled={busy || !dirty || disconnected.length > 0 || validation?.document !== document || Boolean(validation.error)}
          onClick={save}>{t("desk.save")}</button>
      </div>
    </header>
    {confirmDelete && <section className="flex flex-wrap items-center gap-3 rounded-md border bg-card p-3" aria-label={t("desk.delete")}>
      <p className="grow text-sm">{t("desk.confirmDelete")}</p>
      <button type="button" className={deskButton} onClick={() => setConfirmDelete(false)}>{t("desk.keep")}</button>
      <button type="button" className={deskButton} disabled={busy} onClick={deleteDefinition}>{t("desk.delete")}</button>
    </section>}
    {error && <p className="break-words text-sm text-destructive" role="alert">{error}</p>}
    {notice && <p className="text-sm text-primary" role="status">{notice}</p>}
    <fieldset disabled={busy} className="m-0 grid min-w-0 gap-4 p-0 xl:grid-cols-[minmax(12rem,1fr)_minmax(0,3fr)_minmax(13rem,1fr)]">
      <section className="min-w-0 space-y-3 rounded-lg border bg-card p-3 xl:row-span-2 xl:self-start" aria-labelledby="desk-library">
        <h2 id="desk-library" className="font-semibold">{t("desk.library")}</h2>
        <div className="divide-y xl:max-h-[32rem] xl:overflow-auto">
          {Array.from(groups, ([group, cards]) => <details key={group} className="py-2">
            <summary className="cursor-pointer text-sm font-medium">
              {Object.prototype.hasOwnProperty.call(groupKeys, group) ? t(`desk.groups.${groupKeys[group as keyof typeof groupKeys]}`) : group}
            </summary>
            <ul className="mt-2 space-y-1">
              {cards.map((card) => <li key={card.role_id}>
                <button type="button" draggable className={`${deskButton} w-full justify-start text-start md:cursor-grab`}
                  aria-label={t("desk.addRole", { role: cardName(card) })} onClick={() => add(card.role_id)}
                  onDragStart={(event) => {
                    event.dataTransfer.effectAllowed = "copy";
                    event.dataTransfer.setData(ROLE_DRAG_TYPE, card.role_id);
                  }}>
                  <bdi className="break-words">{cardName(card)}</bdi>
                </button>
              </li>)}
            </ul>
          </details>)}
        </div>
      </section>
      <section className="min-w-0 space-y-3" aria-labelledby="desk-canvas">
        <h2 id="desk-canvas" ref={canvasHeading} tabIndex={-1} className="font-semibold">{t("desk.canvas")}</h2>
        <DeskCanvas definition={document} label={label} selected={selected} rtl={rtl} select={setSelected} add={add} move={move} />
        <p className="hidden text-xs text-muted-foreground md:block">{t("desk.moveHint")}</p>
        {dirty && <p role="status" className="break-words text-sm" aria-live="polite">
          {disconnected.length ? t("desk.disconnected", { nodes: disconnected.map(label).join(" / ") }) :
            validation?.document !== document ? t("desk.checking") : validation.error || t("desk.valid")}
        </p>}
      </section>
      <section className="min-w-0 space-y-3 rounded-lg border bg-card p-3 xl:col-start-3 xl:row-span-2 xl:row-start-1 xl:self-start" aria-labelledby="desk-properties">
        <h2 id="desk-properties" className="font-semibold">{t("desk.properties")}</h2>
        {!activeNode && <p className="text-sm text-muted-foreground">{t("desk.selectStep")}</p>}
        {activeNode && <>
          <p className="break-words text-sm font-medium"><bdi>{label(activeNode)}</bdi></p>
          {isEndpoint(activeNode) ? <p className="text-sm text-muted-foreground">{t("desk.fixed")}</p> : <>
            {Boolean(activeCard?.modes.length) && <label className="grid min-w-0 gap-1 text-sm">{t("desk.mode")}
              <select className={deskField} value={activeNode.mode ?? ""} onChange={(event) => updateNode(activeNode.node_id, { mode: event.target.value || null })}>
                <option value="">{t("desk.default")}</option>
                {activeCard?.modes.map(({ name }) => <option key={name} value={name}>{name}</option>)}
              </select>
            </label>}
            {activeNode.kind === "debate" && <label className="grid min-w-0 gap-1 text-sm">{t("desk.rounds")}
              <select className={deskField} value={activeNode.parameters?.rounds ?? library.max_debate_rounds}
                onChange={(event) => updateNode(activeNode.node_id, {
                  parameters: { ...activeNode.parameters, rounds: Number(event.target.value) },
                })}>
                {Array.from({ length: library.max_debate_rounds }, (_, i) => i + 1).map((n) =>
                  <option key={n} value={n}>{new Intl.NumberFormat(i18n.resolvedLanguage).format(n)}</option>)}
              </select>
            </label>}
            {library.lenses.length > 0 && <details className="space-y-1">
              <summary className="cursor-pointer text-sm font-medium">{t("desk.lenses")}</summary>
              {library.lenses.map((ref) => <label key={ref} className="flex min-h-8 items-center gap-2 text-sm">
                <input type="checkbox" checked={activeNode.lenses?.some((current) => current.ref === ref) ?? false}
                  onChange={(event) => {
                    const lenses = activeNode.lenses ?? [];
                    updateNode(activeNode.node_id, { lenses: event.target.checked ? [...lenses, { ref }] : lenses.filter((item) => item.ref !== ref) });
                  }} />
                <bdi className="break-all">{ref}</bdi>
              </label>)}
            </details>}
            <button type="button" className={deskButton} onClick={() => removeNode(activeNode)}>{t("desk.removeStep")}</button>
          </>}
          {(["input", "output"] as const).map((direction) => {
            const ports = portsFor(activeNode, library.cards, direction);
            return ports.length > 0 && <div key={direction} className="text-sm">
              <h3 className="font-medium">{t(`desk.${direction}`)}</h3>
              <ul className="space-y-1 text-xs text-muted-foreground">
                {ports.map((port) => <li key={port.name} className="break-all"><bdi>{port.name} · {port.schema}</bdi></li>)}
              </ul>
            </div>;
          })}
          {activeCard && <div className="text-sm">
            <h3 className="font-medium">{t("desk.data")}</h3>
            <ul className="space-y-1 text-xs text-muted-foreground">
              {(activeCard.modes.find((mode) => mode.name === activeNode.mode)?.data_requirements ?? activeCard.data_requirements ?? []).map((need) =>
                <li key={need.need_id} className="break-all"><bdi>{need.data_surface}</bdi></li>)}
            </ul>
          </div>}
        </>}
      </section>
      <div className="min-w-0 xl:col-start-2">
        <DeskConnections definition={document} cards={library.cards} label={label} change={(edges) => {
          setNotice(""); setDocument({ ...document, edges });
        }} />
      </div>
    </fieldset>
  </div>;
}
