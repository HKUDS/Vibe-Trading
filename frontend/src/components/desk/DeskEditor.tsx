import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useBlocker, useLocation, useNavigate } from "react-router";
import { ArrowLeft, ArrowRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { isRtl } from "@/i18n";
import { api, ApiError } from "@/lib/api";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { DeskCanvas, REBUTTAL_DRAG_TYPE, ROLE_DRAG_TYPE, type StageTarget } from "./DeskCanvas";
import { DeskConnections } from "./DeskConnections";
import { DeskStepSettings, validStepSettings } from "./DeskStepSettings";
import { DeskPlaybookDetails } from "./DeskPlaybookDetails";
import { controlStages, disconnectedNodes, isEndpoint, newDeskNode, portsFor, reachable } from "./graph";
import { deskButton, deskDefinitionIdClass, deskErrorKey, deskField, deskPage, deskPrimary, type DeskErrorKey } from "./ui";
import { deskDisplayName, deskModeName, deskRoleName } from "./labels";
import { useDeskOperation } from "./useDeskOperation";
import type { DeskCard, DeskDefinition, DeskEdge, DeskNode, DeskPlaybookOptions, DeskRoleLibrary } from "./types";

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
  const [addedNode, setAddedNode] = useState("");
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
  const activeNode = document.nodes.find((node) => node.node_id === selected);
  const activeCard = library.cards.find((card) => card.role_id === activeNode?.role_ref?.role_id);
  const dirty = document !== saved;
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty && (
    currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search
  ));
  const playbook = document.playbook;
  const derivedStages = controlStages(document);
  const stages = playbook?.stages ?? derivedStages;
  const pairs = playbook?.blind_pairs ?? [];
  const paired = new Set(pairs.flat());
  const pairOf = (id: string) => pairs.find((pair) => pair.includes(id));
  const debateSteps = document.nodes.filter((node) => node.kind === "debate" || paired.has(node.node_id));
  function debateRounds(node: DeskNode) {
    const pair = pairOf(node.node_id);
    return (pair ? playbook?.pair_rounds?.[pair[0]] : node.parameters?.rounds) ?? library.max_debate_rounds;
  }

  function setDebateRounds(node: DeskNode, rounds: number) {
    const pair = pairOf(node.node_id);
    if (pair) updatePlaybook({ pair_rounds: { ...playbook?.pair_rounds, [pair[0]]: rounds } });
    else if (node.kind === "debate") updateNode(node.node_id, { parameters: { ...node.parameters, rounds } });
  }

  const openDebates = debateSteps.filter((node) => debateRounds(node) === 1);
  const addTarget = openDebates.find((node) => node.node_id === selected) ?? openDebates[0];
  const activeStage = stages.findIndex((stage) => stage.includes(selected));
  // A graph-derived layout can only be restored if it keeps authored debates together.
  const canRestoreStages = Boolean(playbook?.stages) && pairs.every((pair) =>
    derivedStages.some((stage) => pair.every((id) => stage.includes(id))));
  const number = new Intl.NumberFormat(i18n.resolvedLanguage);
  const stageLabel = (index: number) => t("desk.playbook.stage", { number: number.format(index + 1) });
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
  const goal = document.variables?.find((item) => item.name === "goal" && typeof item.default === "string");
  const incompleteReport = playbook?.report_sections?.some((section) =>
    !(typeof section === "string" ? section : section.title).trim()) ?? false;
  function sourceNodes(node: DeskNode) {
    if (node.kind === "debate" || paired.has(node.node_id)) return [];
    const at = stages.findIndex((stage) => stage.includes(node.node_id));
    const earlier = new Set(stages.slice(0, node.kind === "report" ? stages.length : Math.max(0, at)).flat());
    const direct = new Set(document.edges.filter((edge) => edge.target === node.node_id &&
      (node.kind !== "report" || !edge.binding)).map((edge) => edge.source));
    if (playbook?.stages && node.kind !== "report") {
      direct.clear();
      for (const id of stages[at - 1] ?? []) direct.add(id);
      for (const edge of document.edges) if (edge.target === node.node_id && edge.binding) direct.add(edge.source);
    }
    return document.nodes.filter((source) => !isEndpoint(source) && source.kind !== "debate" &&
      !paired.has(source.node_id) && earlier.has(source.node_id) && direct.has(source.node_id));
  }
  const settingsValid = document.nodes.every((node) => validStepSettings(node, sourceNodes(node)));
  const canSubmitDraft = settingsValid && dirty && (!goal || !!String(goal.default).trim()) && !incompleteReport && disconnected.length === 0 && validation?.document === document && !validation.error;
  const staleDraft = validation?.document === document && validation.stale;

  useEffect(() => {
    if (!dirty || incompleteReport) return;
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
  }, [document, dirty, incompleteReport]);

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
    setAddedNode("");
    setNotice(false);
    setError(undefined);
    setConflict(false);
  }

  function updatePlaybook(changes: Partial<DeskPlaybookOptions>) {
    setNotice(false);
    const options = { ...playbook, ...changes };
    if (changes.blind_pairs && options.pair_rounds) {
      options.pair_rounds = Object.fromEntries(Object.entries(options.pair_rounds)
        .filter(([id]) => changes.blind_pairs!.some(([bull]) => bull === id)));
    }
    setDocument({ ...document, playbook: options });
  }

  function add(id: string, target: StageTarget = { index: stages.length, insert: true }) {
    const card = library.cards.find((item) => item.role_id === id);
    const collect = document.nodes.find((node) => node.kind === "collect");
    const report = document.nodes.find((node) => node.kind === "report");
    if (!card || !collect || !report) return;
    const node = newDeskNode(card, document.nodes);
    if (node.kind === "debate") node.parameters = { rounds: 1 };
    const next = stages.map((stage) => [...stage]);
    if (target.insert) next.splice(target.index, 0, [node.node_id]);
    else next[target.index].push(node.node_id);
    setNotice(false);
    setSelected(node.node_id);
    setAddedNode(node.node_id);
    setDocument({
      ...document,
      nodes: [...document.nodes, node],
      edges: [...document.edges,
        { source: collect.node_id, target: node.node_id },
        { source: node.node_id, target: report.node_id },
      ],
      playbook: { ...playbook, stages: next },
    });
  }

  function updateNode(id: string, changes: Partial<DeskNode>) {
    setNotice(false);
    setDocument({
      ...document,
      nodes: document.nodes.map((node) => node.node_id === id ? { ...node, ...changes } : node),
    });
  }

  function move(id: string, target: StageTarget) {
    const from = stages.findIndex((stage) => stage.includes(id));
    if (from < 0 || (!target.insert && from === target.index)) return;
    const pair = pairs.find((pair) => pair.includes(id));
    const group = stages[from].filter((member) => member === id || pair?.includes(member));
    if (target.insert && group.length === stages[from].length &&
      (target.index === from || target.index === from + 1)) return;

    const next = stages.map((stage, index) => index === from
      ? stage.filter((member) => !group.includes(member)) : [...stage]);
    if (target.insert) next.splice(target.index, 0, group);
    else next[target.index].push(...group);
    setSelected(id);
    updatePlaybook({ stages: next.filter((stage) => stage.length) });
  }

  function shiftStage(index: number, delta: number) {
    const target = index + delta;
    if (target < 0 || target >= stages.length) return;
    const next = [...stages];
    next.splice(target, 0, ...next.splice(index, 1));
    updatePlaybook({ stages: next });
  }

  function autoArrange() {
    setNotice(false);
    setAddedNode("");
    const next = { ...playbook };
    if (canRestoreStages) delete next.stages;
    setDocument({
      ...document,
      nodes: document.nodes.map(({ position: _position, ...node }) => node),
      ...(playbook && { playbook: next }),
    });
  }

  function preservePairStages(next: DeskDefinition, previousStages: string[][]): DeskDefinition {
    const options = next.playbook;
    if (options?.stages || !options?.blind_pairs?.length) return next;
    const derived = controlStages(next);
    const keepDerived = options.blind_pairs.every((pair) => derived.some((stage) => pair.every((id) => stage.includes(id))));
    // A control edit can split an implicit stage. Keep the existing pair together.
    return keepDerived ? next : { ...next, playbook: { ...options, stages: previousStages } };
  }

  function changeEdges(edges: DeskEdge[]) {
    setNotice(false);
    setDocument(preservePairStages({ ...document, edges }, stages));
  }

  function removeNode(node: DeskNode) {
    if (isEndpoint(node)) return;
    setNotice(false);
    setAddedNode("");
    const id = node.node_id;
    const remaining = document.edges.filter((edge) => edge.source !== id && edge.target !== id);
    const predecessors = document.edges.filter((edge) => !edge.binding && edge.target === id);
    const successors = document.edges.filter((edge) => !edge.binding && edge.source === id);
    // Preserve reachability of surviving steps and their data bindings.
    for (const { source } of predecessors) {
      const following = reachable(remaining, source);
      for (const { target } of successors) {
        if (!following.has(target)) remaining.push({ source, target });
      }
    }
    const required = playbook?.required && Object.fromEntries(
      Object.entries(playbook.required).filter(([nodeId]) => nodeId !== id),
    );
    const previousStages = stages.map((stage) => stage.filter((item) => item !== id)).filter((stage) => stage.length);
    setDocument(preservePairStages({
      ...document, nodes: document.nodes.filter((item) => item !== node),
      edges: remaining,
      ...(playbook && { playbook: {
        ...playbook,
        ...(required && { required }),
        ...(playbook.deliver_by === id && { deliver_by: undefined, synthesis_only: undefined }),
        ...(playbook.locked && { locked: playbook.locked.filter((seat) => seat !== id) }),
        ...(playbook.stages && { stages: previousStages }),
        ...(playbook.pair_rounds && { pair_rounds: Object.fromEntries(
          Object.entries(playbook.pair_rounds).filter(([bull]) => bull !== pairOf(id)?.[0]),
        ) }),
        ...(playbook.blind_pairs && { blind_pairs: playbook.blind_pairs.filter((pair) => !pair.includes(id)) }),
      } }),
    }, previousStages));
    setSelected("");
    canvasHeading.current?.focus();
  }

  function requiredStep(node: DeskNode) {
    const override = document.playbook?.required;
    if (override && Object.prototype.hasOwnProperty.call(override, node.node_id)) return override[node.node_id];
    const roleId = node.role_ref?.role_id;
    return node.kind !== "role" || roleId === "builtin/independent_review" || roleId === "builtin/chair_decision" ||
      paired.has(node.node_id);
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

  return <div className={deskPage} dir={rtl ? "rtl" : "ltr"}>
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
    {goal && <label className="grid gap-1 text-sm font-semibold">{t("desk.playbook.task")}
      <textarea className={`${deskField} resize-y font-normal`} dir="auto" rows={2} required disabled={busy}
        value={String(goal.default)} onChange={(event) => setDocument({ ...document,
          variables: document.variables?.map((item) => item === goal ? { ...item, default: event.target.value } : item),
        })} />
    </label>}
    <fieldset disabled={busy} className="grid gap-3 rounded-lg border bg-card p-3 text-sm sm:grid-cols-2 sm:items-center">
      <label className="grid min-w-0 gap-1 font-medium">{t("desk.author")}
        <select className={deskField} value={playbook?.deliver_by ?? ""}
          onChange={(event) => updatePlaybook({ deliver_by: event.target.value || undefined, synthesis_only: undefined })}>
          <option value="">{t("desk.coordinator")}</option>
          {document.nodes.filter((node) => !isEndpoint(node) && node.kind !== "debate").map((node) =>
            <option key={node.node_id} value={node.node_id}>{label(node)}</option>)}
        </select>
      </label>
      <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-1" checked={!!playbook?.adaptive}
          onChange={(event) => updatePlaybook({ adaptive: event.target.checked })} />
        {t("desk.adaptive")}
      </label>
      {playbook?.deliver_by && <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-1" checked={!!playbook.synthesis_only}
          disabled={!playbook.synthesis_only && (paired.has(playbook.deliver_by) ||
            !document.nodes.some((n) => !isEndpoint(n) && n.node_id !== playbook.deliver_by) ||
            document.edges.some((edge) => edge.source === playbook.deliver_by &&
              document.nodes.some((n) => n.node_id === edge.target && !isEndpoint(n))))}
          onChange={(event) => updatePlaybook({ synthesis_only: event.target.checked || undefined })} />
        {t("desk.synthesisOnly")}
      </label>}
      <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-1" checked={!!playbook?.supplied_only}
          onChange={(event) => updatePlaybook({ supplied_only: event.target.checked || undefined })} />
        {t("desk.suppliedOnly")}
      </label>
    </fieldset>
    <fieldset disabled={busy} className="m-0 grid min-w-0 gap-4 p-0 lg:grid-cols-[minmax(0,12.5rem)_minmax(0,1fr)] lg:grid-rows-[auto_auto]">
      <section className="min-w-0 space-y-3 rounded-lg border bg-card p-3 lg:self-start" aria-labelledby="desk-library">
        <h2 id="desk-library" className="font-semibold">{t("desk.library")}</h2>
        <input type="search" className={deskField} dir="auto"
          aria-label={t("desk.searchRoles")} placeholder={t("desk.searchRoles")}
          value={search} onChange={(event) => setSearch(event.target.value)} />
        {debateSteps.length > 0 && library.max_debate_rounds >= 2 && (
          <div className="space-y-1 border-b pb-3">
            <button type="button" className={`${deskButton} w-full whitespace-normal text-start md:cursor-grab`}
              draggable={Boolean(addTarget)} disabled={!addTarget}
              onDragStart={(event) => {
                event.dataTransfer.effectAllowed = "copy";
                event.dataTransfer.setData(REBUTTAL_DRAG_TYPE, "2");
              }}
              onClick={() => {
                if (!addTarget) return;
                setSelected(addTarget.node_id);
                setDebateRounds(addTarget, 2);
              }}>
              {t("desk.playbook.addRebuttal")}
            </button>
            <p className="text-xs text-muted-foreground">{t("desk.playbook.rebuttalHint")}</p>
          </div>
        )}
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
      <section className="min-w-0 space-y-3 lg:col-start-2 lg:row-start-1" aria-labelledby="desk-canvas">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="desk-canvas" ref={canvasHeading} tabIndex={-1} className="font-semibold">{t("desk.canvas")}</h2>
          <button type="button" className={deskButton} disabled={!hasPositions && !canRestoreStages}
            onClick={autoArrange}>{t("desk.autoArrange")}</button>
        </div>
        <DeskCanvas nodes={document.nodes} stages={stages} paired={paired} addedNode={addedNode}
          label={label} stageLabel={stageLabel} selected={selected} disabled={busy} select={setSelected}
          add={add} move={move} rounds={debateRounds} setRounds={setDebateRounds} />
        <p className="hidden text-xs text-muted-foreground md:block">{t("desk.playbook.dragHint")}</p>
        {dirty && !staleDraft && <p role="status" className="break-words text-sm" aria-live="polite">
          {!settingsValid ? t("desk.execution.invalid") : incompleteReport ? t("desk.playbook.sectionRequired") :
            disconnected.length ? t("desk.disconnected", { nodes: disconnected.map(label).join(" / ") }) :
            validation?.document !== document ? t("desk.checking") : validation.error ? t(validation.error) : t("desk.valid")}
        </p>}
      </section>
      <section className="min-w-0 space-y-3 rounded-lg border bg-card p-3 lg:col-start-1 lg:row-start-2 lg:self-start" aria-labelledby="desk-properties">
        <h2 id="desk-properties" className="font-semibold">{t("desk.properties")}</h2>
        {!activeNode && <p className="text-sm text-muted-foreground">{t("desk.selectStep")}</p>}
        {activeNode && <>
          <p className="break-words text-sm font-medium"><bdi>{label(activeNode)}</bdi></p>
          {isEndpoint(activeNode) ? <p className="text-sm text-muted-foreground">{t("desk.fixed")}</p> : <>
            {playbook?.adaptive && activeNode.kind !== "debate" && <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-1" checked={playbook.locked?.includes(activeNode.node_id) ?? false}
                onChange={(event) => updatePlaybook({ locked: event.target.checked
                  ? [...(playbook.locked ?? []), activeNode.node_id]
                  : playbook.locked?.filter((id) => id !== activeNode.node_id) })} />
              {t("desk.lockSeat")}
            </label>}
            {activeStage >= 0 && <div className="space-y-2">
              <label className="grid min-w-0 gap-1 text-sm">{t("desk.playbook.moveToStage")}
                <select className={deskField} value={activeStage} onChange={(event) => {
                  const value = event.target.value;
                  move(activeNode.node_id, value === "new"
                    ? { index: activeStage + 1, insert: true } : { index: Number(value), insert: false });
                }}>
                  {stages.map((_, index) => <option key={index} value={index}>{stageLabel(index)}</option>)}
                  {stages[activeStage].length > (paired.has(activeNode.node_id) ? 2 : 1) &&
                    <option value="new">{t("desk.playbook.newStage")}</option>}
                </select>
              </label>
              <div className="flex gap-2">
                <button type="button" className={deskButton} aria-label={t("desk.playbook.earlierStage")}
                  disabled={activeStage === 0} onClick={() => shiftStage(activeStage, -1)}>
                  <ArrowLeft size={16} aria-hidden="true" className="rtl:rotate-180" />
                </button>
                <button type="button" className={deskButton} aria-label={t("desk.playbook.laterStage")}
                  disabled={activeStage === stages.length - 1} onClick={() => shiftStage(activeStage, 1)}>
                  <ArrowRight size={16} aria-hidden="true" className="rtl:rotate-180" />
                </button>
              </div>
            </div>}
            <label className="flex min-h-8 items-center gap-2 text-sm">
              <input type="checkbox" checked={requiredStep(activeNode)} onChange={(event) =>
                updatePlaybook({ required: { ...playbook?.required, [activeNode.node_id]: event.target.checked } })} />
              {t("desk.required")}
            </label>
            {Boolean(activeCard?.modes.length) && <label className="grid min-w-0 gap-1 text-sm">{t("desk.mode")}
              <select className={deskField} value={activeNode.mode ?? ""} onChange={(event) => updateNode(activeNode.node_id, { mode: event.target.value || null })}>
                <option value="">{t("desk.default")}</option>
                {activeCard?.modes.map(({ name }) => <option key={name} value={name}>{deskModeName(name, t)}</option>)}
              </select>
            </label>}
            {(activeNode.kind === "debate" || paired.has(activeNode.node_id)) &&
              <label className="grid min-w-0 gap-1 text-sm">{t("desk.rounds")}
                <select className={deskField} value={debateRounds(activeNode)}
                  onChange={(event) => setDebateRounds(activeNode, Number(event.target.value))}>
                  <option value="1">{t("desk.playbook.openingsOnly")}</option>
                  {library.max_debate_rounds >= 2 && <option value="2">{t("desk.playbook.withRebuttal")}</option>}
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
          {activeNode.kind !== "collect" && <DeskStepSettings node={activeNode} sources={sourceNodes(activeNode)} label={label}
            allowHandoffs={activeNode.kind !== "debate" && !paired.has(activeNode.node_id)} change={(changes) => updateNode(activeNode.node_id, changes)} />}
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
                <li key={need.need_id} className="flex flex-wrap items-baseline gap-2 break-all">
                  <bdi>{need.data_surface}</bdi>
                  {need.tool_name && <code>{need.tool_name}</code>}
                  {need.required && <span className="font-medium text-foreground">{t("desk.required")}</span>}
                </li>)}
            </ul>
          </div>}
        </>}
      </section>
      <div className="min-w-0 space-y-4 lg:col-start-2">
        <DeskPlaybookDetails definition={document} stages={stages} pairs={pairs} paired={paired}
          label={label} change={updatePlaybook} />
        <DeskConnections definition={document} cards={library.cards} label={label} change={changeEdges} />
      </div>
    </fieldset>
  </div>;
}
