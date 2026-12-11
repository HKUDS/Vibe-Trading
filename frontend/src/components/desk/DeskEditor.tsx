import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useBlocker, useLocation, useNavigate } from "react-router";
import { useTranslation } from "react-i18next";
import { isRtl } from "@/i18n";
import { api, ApiError } from "@/lib/api";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { DeskCanvas, ROLE_DRAG_TYPE, type DeskCanvasHandle } from "./DeskCanvas";
import { DeskConnections } from "./DeskConnections";
import { disconnectedNodes, isEndpoint, newDeskNode, portsFor } from "./graph";
import { deskButton, deskDefinitionIdClass, deskErrorKey, deskField, deskPage, deskPrimary, type DeskErrorKey } from "./ui";
import { deskDisplayName, deskModeName, deskRoleName } from "./labels";
import { useDeskOperation } from "./useDeskOperation";
import type { DeskCard, DeskDefinition, DeskEdge, DeskNode, DeskPosition, DeskRoleLibrary } from "./types";

const groupKeys = {
  "宏观": "macro", "固收与信用": "fixedIncome", "行业与公司": "companies", "量化": "quant",
  "加密": "crypto", "衍生品": "derivatives", "技术": "technical", "另类与情绪": "sentiment",
  "风险与组合": "risk", "辩论": "debate", "主席": "chair",
} as const;

interface Props { initial: DeskDefinition; library: DeskRoleLibrary }

export function DeskEditor({ initial, library }: Props) {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const { key: locationKey } = useLocation();
  const startOperation = useDeskOperation(initial.definition_id);
  const [saved, setSaved] = useState(initial);
  const displayName = deskDisplayName(saved);
  const [document, setDocument] = useState(initial);
  const [selected, setSelected] = useState("");
  const [selectedEdge, setSelectedEdge] = useState<DeskEdge>();
  const [addedNode, setAddedNode] = useState("");
  const [placements, setPlacements] = useState(new Map<string, DeskPosition>());
  const [search, setSearch] = useState("");
  const [openGroups, setOpenGroups] = useState(() => new Set(library.cards.slice(0, 1).map((card) => card.group)));
  const [validation, setValidation] = useState<{ document: DeskDefinition; error?: DeskErrorKey; stale?: boolean }>();
  const [error, setError] = useState<DeskErrorKey>();
  const [notice, setNotice] = useState(false);
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const deleteTrigger = useRef<HTMLButtonElement>(null);
  const keepButton = useRef<HTMLButtonElement>(null);
  const canvasHeading = useRef<HTMLHeadingElement>(null);
  const canvas = useRef<DeskCanvasHandle>(null);
  const activeNode = document.nodes.find((node) => node.node_id === selected);
  const activeCard = library.cards.find((card) => card.role_id === activeNode?.role_ref?.role_id);
  const dirty = document !== saved;
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty && (
    currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search
  ));
  const hasPositions = document.nodes.some((node) => "position" in node);
  const rtl = isRtl(i18n.language);
  const terms = search.normalize("NFKC").toLowerCase().trim().split(/\s+/).filter(Boolean);
  const groups = new Map<string, DeskCard[]>();
  for (const card of library.cards) {
    const keywords = [cardName(card), card.name_zh, card.name_en, ...(card.methods ?? []),
      ...card.modes.flatMap((mode) => [mode.name, deskModeName(mode.name, t), ...(mode.methods ?? [])])]
      .join(" ").normalize("NFKC").toLowerCase();
    if (!terms.every((term) => keywords.includes(term))) continue;
    const group = groups.get(card.group);
    if (group) group.push(card);
    else groups.set(card.group, [card]);
  }
  function cardName(card: DeskCard) {
    const role = card.role_id.startsWith("builtin/") ? card.role_id.slice("builtin/".length) : undefined;
    return deskRoleName(card, t, i18n.language, role) ?? card.name_en;
  }

  function label(node: DeskNode) {
    if (node.kind === "report" || node.kind === "collect") return t(`desk.${node.kind}`);
    const card = library.cards.find((item) => item.role_id === node.role_ref?.role_id);
    if (!card) return node.node_id;
    const duplicate = document.nodes.some((other) => other !== node && other.role_ref?.role_id === card.role_id);
    return duplicate ? `${cardName(card)} (${node.node_id})` : cardName(card);
  }

  const disconnected = disconnectedNodes(document);
  const canSubmitDraft = dirty && disconnected.length === 0 && validation?.document === document && !validation.error;
  const staleDraft = validation?.document === document && validation.stale;

  useEffect(() => {
    if (!dirty) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        await api.desk.validate(document, controller.signal);
        if (!controller.signal.aborted) setValidation({ document });
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && error.status === 409) {
          setValidation({ document, stale: true });
          setConflict(true);
        } else {
          setValidation({ document, error: deskErrorKey(error) });
        }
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

  useLayoutEffect(() => {
    setBusy(false);
    setConfirmDelete(false);
  }, [locationKey]);

  useLayoutEffect(() => {
    if (confirmDelete) keepButton.current?.focus();
  }, [confirmDelete]);

  function discardDraft(baseline = saved) {
    setDocument(baseline);
    setSelected("");
    setSelectedEdge(undefined);
    setAddedNode("");
    setPlacements(new Map());
    setNotice(false);
    setError(undefined);
    setConflict(false);
  }

  function add(id: string, position?: DeskPosition) {
    const card = library.cards.find((item) => item.role_id === id);
    const placement = position ?? canvas.current?.placeRole();
    if (!card || !placement) return;
    const node = newDeskNode(card, document.nodes);
    setNotice(false);
    setSelectedEdge(undefined);
    setSelected(node.node_id);
    setAddedNode(node.node_id);
    setPlacements((previous) => new Map(previous).set(node.node_id, placement));
    const playbook = document.playbook;
    setDocument({
      ...document,
      nodes: [...document.nodes, node],
      ...(playbook?.stages && { playbook: { ...playbook, stages: [...playbook.stages, [node.node_id]] } }),
    });
  }

  function updateNode(id: string, changes: Partial<DeskNode>) {
    setNotice(false);
    setDocument({
      ...document,
      nodes: document.nodes.map((node) => node.node_id === id ? { ...node, ...changes } : node),
    });
  }

  function move(id: string, position: DeskPosition) {
    const node = document.nodes.find((node) => node.node_id === id);
    if (node && !isEndpoint(node)) updateNode(id, { position });
  }

  function autoArrange() {
    setNotice(false);
    setPlacements(new Map());
    setAddedNode("");
    if (hasPositions) {
      setDocument({
        ...document,
        nodes: document.nodes.map(({ position: _position, ...node }) => node),
      });
    }
  }

  function changeEdges(edges: DeskEdge[]) {
    setNotice(false);
    setDocument({ ...document, edges });
    if (selectedEdge && !edges.includes(selectedEdge)) setSelectedEdge(undefined);
    setPlacements((previous) => {
      const next = new Map(previous);
      for (const edge of edges) {
        if (edge.binding) continue;
        next.delete(edge.source);
        next.delete(edge.target);
      }
      return next;
    });
  }

  function removeEdge(edge: DeskEdge) {
    changeEdges(document.edges.filter((other) => other !== edge));
    canvasHeading.current?.focus();
  }

  function removeNode(node: DeskNode) {
    if (isEndpoint(node)) return;
    setAddedNode("");
    setPlacements((previous) => {
      const next = new Map(previous);
      next.delete(node.node_id);
      return next;
    });
    const playbook = document.playbook;
    const id = node.node_id;
    const required = playbook?.required && Object.fromEntries(
      Object.entries(playbook.required).filter(([nodeId]) => nodeId !== id),
    );
    setDocument({
      ...document, nodes: document.nodes.filter((item) => item !== node),
      edges: document.edges.filter((edge) => edge.source !== node.node_id && edge.target !== node.node_id),
      ...(playbook && { playbook: {
        ...playbook,
        ...(required && { required }),
        ...(playbook.stages && { stages: playbook.stages.map((stage) => stage.filter((item) => item !== id)).filter((stage) => stage.length) }),
        ...(playbook.blind_pairs && { blind_pairs: playbook.blind_pairs.filter((pair) => !pair.includes(id)) }),
      } }),
    });
    setSelected("");
    canvasHeading.current?.focus();
  }

  function requiredStep(node: DeskNode) {
    const override = document.playbook?.required;
    if (override && Object.prototype.hasOwnProperty.call(override, node.node_id)) return override[node.node_id];
    const roleId = node.role_ref?.role_id;
    return node.kind !== "role" || roleId === "builtin/independent_review" || roleId === "builtin/chair_decision" ||
      (document.playbook?.blind_pairs?.some((pair) => pair.includes(node.node_id)) ?? false);
  }

  async function persistDraft(draft: DeskDefinition, isCurrent: () => boolean) {
    try {
      const persisted = await api.desk.save(draft);
      if (!isCurrent()) return;
      setSaved(persisted);
      setDocument(persisted);
      setNotice(true);
    } catch (error) {
      if (!isCurrent()) return;
      if (error instanceof ApiError && error.status === 409) setConflict(true);
      else setError(deskErrorKey(error));
    }
  }

  async function save() {
    const isCurrent = startOperation();
    setBusy(true);
    setError(undefined);
    setNotice(false);
    try {
      await persistDraft(document, isCurrent);
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }

  async function resolveConflict(keepDraft: boolean) {
    const isCurrent = startOperation();
    setBusy(true);
    setError(undefined);
    try {
      const latest = await api.desk.definition(saved.definition_id);
      if (!isCurrent()) return;
      setSaved(latest);
      if (keepDraft) {
        const rebased = { ...document, revision: latest.revision };
        setDocument(rebased);
        setConflict(false);
        await persistDraft(rebased, isCurrent);
      } else {
        discardDraft(latest);
      }
    } catch (error) {
      if (isCurrent()) setError(deskErrorKey(error));
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }

  async function deleteDefinition() {
    const isCurrent = startOperation();
    setBusy(true);
    setError(undefined);
    try {
      await api.desk.remove(saved.definition_id, saved.revision);
      if (isCurrent()) void navigate("/desk", { replace: true });
    } catch (error) {
      if (isCurrent()) {
        setError(deskErrorKey(error));
        setBusy(false);
      }
    }
  }

  return <div className={`${deskPage} desk-editor`} dir={rtl ? "rtl" : "ltr"}>
    <header className="flex flex-wrap items-end justify-between gap-3 border-b pb-4">
      <div className="min-w-0 space-y-2">
        {dirty ? <span className="text-sm text-muted-foreground">{t("desk.unsaved")}</span> :
          <Link to={`/desk?${new URLSearchParams({ definition: saved.definition_id })}`} className="text-sm text-primary underline underline-offset-4">{t("desk.back")}</Link>}
        <h1 className={`${displayName ? "break-words" : "break-all"} text-2xl font-semibold tracking-tight`}>
          <bdi>{displayName ?? saved.definition_id}</bdi>
        </h1>
        {displayName && <bdi className={deskDefinitionIdClass}>{saved.definition_id}</bdi>}
        <p className="text-sm text-muted-foreground">{t("desk.version", { revision: saved.revision, schema: saved.schema_version })}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" ref={deleteTrigger} className={deskButton} disabled={busy || dirty} onClick={() => setConfirmDelete(true)}>{t("desk.delete")}</button>
        <button type="button" className={deskButton} disabled={busy || !dirty} onClick={() => discardDraft()}>{t("desk.discard")}</button>
        <button type="button" className={deskPrimary}
          disabled={busy || conflict || !canSubmitDraft}
          onClick={save}>{t("desk.save")}</button>
      </div>
    </header>
    {confirmDelete && <section className="flex flex-wrap items-center gap-3 rounded-md border bg-card p-3" aria-label={t("desk.delete")}>
      <p className="grow text-sm">{t("desk.confirmDelete")}</p>
      <button type="button" ref={keepButton} className={deskButton} onClick={() => {
        setConfirmDelete(false);
        deleteTrigger.current?.focus();
      }}>{t("desk.keep")}</button>
      <button type="button" className={deskButton} disabled={busy} onClick={deleteDefinition}>{t("desk.delete")}</button>
    </section>}
    <ConfirmDialog open={blocker.state === "blocked"} tone="destructive" initialFocus="cancel"
      title={t("desk.leaveDraft.title")} description={t("desk.leaveDraft.description")}
      cancelLabel={t("desk.leaveDraft.continue")} confirmLabel={t("desk.discard")}
      onCancel={() => blocker.reset?.()} onConfirm={() => { discardDraft(); blocker.proceed?.(); }} />
    {conflict && <section className="space-y-2 rounded-md border bg-card p-3">
      <p className="text-sm text-destructive" role="alert">{t("desk.versionConflict.description")}</p>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={deskButton} disabled={busy} onClick={() => resolveConflict(false)}>{t("desk.versionConflict.load")}</button>
        <button type="button" className={deskButton} disabled={busy || !canSubmitDraft} onClick={() => resolveConflict(true)}>{t("desk.versionConflict.keep")}</button>
      </div>
    </section>}
    {error && <p className="break-words text-sm text-destructive" role="alert">{t(error)}</p>}
    {notice && <p className="text-sm text-primary" role="status">{t("desk.saveComplete")}</p>}
    <fieldset disabled={busy} className="m-0 grid min-w-0 gap-4 p-0 lg:grid-cols-[minmax(0,12.5rem)_minmax(0,1fr)] lg:grid-rows-[auto_1fr_auto]">
      <section className="min-w-0 space-y-3 rounded-lg border bg-card p-3 lg:self-start" aria-labelledby="desk-library">
        <h2 id="desk-library" className="font-semibold">{t("desk.library")}</h2>
        <input type="search" className={deskField} dir="auto"
          aria-label={t("desk.searchRoles")} placeholder={t("desk.searchRoles")}
          value={search} onChange={(event) => setSearch(event.target.value)} />
        <div className="max-h-40 divide-y overflow-auto lg:max-h-56">
          {groups.size === 0 && <p className="py-2 text-sm text-muted-foreground" role="status">{t("desk.noRoles")}</p>}
          {Array.from(groups, ([group, cards]) => <details key={group} className="py-2" open={terms.length > 0 || openGroups.has(group)}>
            <summary className="cursor-pointer text-sm font-medium" onClick={(event) => {
              event.preventDefault();
              if (terms.length) return;
              setOpenGroups((previous) => {
                const next = new Set(previous);
                if (next.has(group)) next.delete(group);
                else next.add(group);
                return next;
              });
            }}>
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
      <section className="min-w-0 space-y-3 lg:col-start-2 lg:row-span-2 lg:row-start-1" aria-labelledby="desk-canvas">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="desk-canvas" ref={canvasHeading} tabIndex={-1} className="font-semibold">{t("desk.canvas")}</h2>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={deskButton}
              disabled={placements.size === 0 && !hasPositions}
              onClick={autoArrange}>{t("desk.autoArrange")}</button>
            {selectedEdge && <button type="button" className={deskButton} onClick={() => removeEdge(selectedEdge)}>
              {t("desk.removeSelectedConnection")}
            </button>}
          </div>
        </div>
        <DeskCanvas ref={canvas} definition={document} placements={placements} addedNode={addedNode}
          label={label} selected={selected} selectedEdge={selectedEdge} rtl={rtl} disabled={busy}
          select={(id) => { setSelected(id); setSelectedEdge(undefined); }}
          selectEdge={(edge) => { setSelectedEdge(edge); setSelected(""); }}
          removeEdge={removeEdge} add={add} move={move} />
        <p className="hidden text-xs text-muted-foreground md:block">{t("desk.moveHint")}</p>
        {dirty && !staleDraft && <p role="status" className="break-words text-sm" aria-live="polite">
          {disconnected.length ? t("desk.disconnected", { nodes: disconnected.map(label).join(" / ") }) :
            validation?.document !== document ? t("desk.checking") : validation.error ? t(validation.error) : t("desk.valid")}
        </p>}
      </section>
      <section className="min-w-0 space-y-3 rounded-lg border bg-card p-3 lg:col-start-1 lg:row-start-2 lg:self-start" aria-labelledby="desk-properties">
        <h2 id="desk-properties" className="font-semibold">{t("desk.properties")}</h2>
        {!activeNode && <p className="text-sm text-muted-foreground">{t("desk.selectStep")}</p>}
        {activeNode && <>
          <p className="break-words text-sm font-medium"><bdi>{label(activeNode)}</bdi></p>
          {isEndpoint(activeNode) ? <p className="text-sm text-muted-foreground">{t("desk.fixed")}</p> : <>
            <label className="flex min-h-8 items-center gap-2 text-sm">
              <input type="checkbox" checked={requiredStep(activeNode)} onChange={(event) => {
                setNotice(false);
                setDocument({
                  ...document,
                  playbook: {
                    ...document.playbook,
                    required: { ...document.playbook?.required, [activeNode.node_id]: event.target.checked },
                  },
                });
              }} />
              {t("desk.required")}
            </label>
            {Boolean(activeCard?.modes.length) && <label className="grid min-w-0 gap-1 text-sm">{t("desk.mode")}
              <select className={deskField} value={activeNode.mode ?? ""} onChange={(event) => updateNode(activeNode.node_id, { mode: event.target.value || null })}>
                <option value="">{t("desk.default")}</option>
                {activeCard?.modes.map(({ name }) => <option key={name} value={name}>{deskModeName(name, t)}</option>)}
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
      <div className="min-w-0 lg:col-start-2">
        <DeskConnections definition={document} cards={library.cards} label={label} change={changeEdges} />
      </div>
    </fieldset>
  </div>;
}
