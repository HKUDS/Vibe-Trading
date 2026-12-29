import { useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { useTranslation } from "react-i18next";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, type ApiError } from "@/lib/api";
import { STATUS_TRANSLATION_KEYS } from "@/lib/deskRunI18n";
import { deskDisplayName } from "@/components/desk/labels";
import { deskButton, deskDefinitionIdClass, deskErrorKey, deskField, deskPage, deskPrimary, deskTemplateCopy, type DeskErrorKey } from "@/components/desk/ui";
import { deskDefinitionRef, useDeskDisplayNames } from "@/components/desk/useDeskDisplayNames";
import { useDeskOperation } from "@/components/desk/useDeskOperation";
import type { DeskCatalog, DeskPlan, DeskRunSummary } from "@/components/desk/types";

function definitionName(id: string): string {
  return (id.split("/")[1] ?? id).replace(/[_-]/g, " ");
}

const launchErrors = {
  desk_custom_provider_unavailable: { key: "desk.launchErrors.customProvider", showSettings: true },
  desk_model_configuration_invalid: { key: "desk.launchErrors.invalidConfiguration", showSettings: true },
  desk_model_provider_unsupported: { key: "desk.launchErrors.unsupportedProvider", showSettings: true },
  desk_model_missing: { key: "desk.launchErrors.missingModel", showSettings: true },
  desk_model_key_missing: { key: "desk.launchErrors.missingKey", showSettings: true },
  desk_undeclared_user_vars: { key: "desk.launchErrors.undeclaredInputs", showSettings: false },
  desk_missing_user_vars: { key: "desk.launchErrors.missingInputs", showSettings: false },
} as const;

export function Desk() {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const { key: locationKey } = useLocation();
  const [query, setQuery] = useSearchParams();
  const selected = query.get("definition") ?? "";
  const startOperation = useDeskOperation(selected);
  const [catalog, setCatalog] = useState<DeskCatalog>();
  const [runs, setRuns] = useState<DeskRunSummary[]>();
  const definitionIds = useMemo(() => [
    ...(catalog?.templates ?? []),
    ...(catalog?.definitions ?? []),
    ...(runs?.filter((run) => run.revision === undefined).map((run) => deskDefinitionRef(run.definition_id)) ?? []),
  ], [catalog, runs]);
  const displayNames = useDeskDisplayNames(definitionIds);
  const [loadError, setLoadError] = useState<DeskErrorKey>();
  const [runError, setRunError] = useState<DeskErrorKey>();
  const [plan, setPlan] = useState<DeskPlan>();
  const [planError, setPlanError] = useState<DeskErrorKey>();
  const [createError, setCreateError] = useState<DeskErrorKey>();
  const [copyError, setCopyError] = useState<DeskErrorKey>();
  const [launchError, setLaunchError] = useState<ApiError>();
  const [asOf, setAsOf] = useState("");
  const [pinnedAsOf, setPinnedAsOf] = useState<string | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const copied = useRef<{ id: string; asOf: string; values: typeof values } | null>(null);
  const [copyName, setCopyName] = useState("");
  const [task, setTask] = useState("");
  const [composing, setComposing] = useState(false);
  const [composeError, setComposeError] = useState(false);
  const [copyBusy, setCopyBusy] = useState(false);
  const [planBusy, setPlanBusy] = useState(false);
  const [launchBusy, setLaunchBusy] = useState(false);
  const busy = composing || copyBusy || planBusy || launchBusy;
  const planHeading = useRef<HTMLHeadingElement>(null);
  const formatNumber = new Intl.NumberFormat(i18n.resolvedLanguage);

  function runStatus(status: DeskRunSummary["status"]) {
    const key = Object.prototype.hasOwnProperty.call(STATUS_TRANSLATION_KEYS, status)
      ? status as keyof typeof STATUS_TRANSLATION_KEYS
      : "unknown";
    return t(STATUS_TRANSLATION_KEYS[key]);
  }

  useEffect(() => {
    if (loadError) return;
    let active = true;
    api.desk.catalog().then((data) => { if (active) setCatalog(data); })
      .catch((error) => { if (active) setLoadError(deskErrorKey(error)); });
    return () => { active = false; };
  }, [loadError]);

  useEffect(() => {
    if (runError) return;
    let active = true;
    let timer: number | undefined;
    function load() {
      api.desk.runs().then((data) => {
        if (!active) return;
        setRuns(data);
        if (data.some(run => ["pending","running"].includes(run.status))) timer = window.setTimeout(load, 8000);
      }).catch((error) => { if (active) setRunError(deskErrorKey(error)); });
    }
    load();
    return () => { active = false; window.clearTimeout(timer); };
  }, [runError]);

  useEffect(() => {
    setPlan(undefined);
    setPlanError(undefined);
    setCopyError(undefined);
    setLaunchError(undefined);
    const inputs = copied.current?.id === selected ? copied.current : null;
    copied.current = null;
    setAsOf(inputs?.asOf ?? "");
    setPinnedAsOf(null);
    setCopyName("");
    if (!selected) return;
    let active = true;
    const preview = inputs?.asOf
      ? api.desk.plan(selected, new Date(inputs.asOf).toISOString())
      : api.desk.plan(selected);
    preview.then((data) => {
      if (!active) return;
      setPlan(data);
      setPinnedAsOf(data.as_of);
      setValues(Object.fromEntries(data.variables.map((item) => [item.name, inputs?.values[item.name] ?? String(item.default ?? "")])));
    }).catch((error) => { if (active) setPlanError(deskErrorKey(error)); });
    return () => { active = false; };
  }, [selected]);

  useLayoutEffect(() => {
    setCopyBusy(false);
    setComposing(false);
    setPlanBusy(false);
    setLaunchBusy(false);
  }, [locationKey]);

  async function submitPlan(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!plan || plan.definition_id !== selected || busy) return;
    const isCurrent = startOperation();
    const submitter = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null;
    if (submitter?.value === "launch") {
      setLaunchBusy(true);
      setLaunchError(undefined);
      try {
        const run = await api.desk.launch({
          definition_id: plan.definition_id,
          revision: plan.revision,
          as_of: asOf ? new Date(asOf).toISOString() : undefined,
          language: i18n.resolvedLanguage,
          user_vars: Object.fromEntries(plan.variables.map(({ name }) => [name, values[name] ?? ""])),
        });
        if (isCurrent()) void navigate(`/desk/runs/${encodeURIComponent(run.id)}`);
      } catch (error) {
        if (isCurrent()) setLaunchError(error as ApiError);
      } finally {
        if (isCurrent()) setLaunchBusy(false);
      }
      return;
    }
    setPlanBusy(true);
    setPlanError(undefined);
    setLaunchError(undefined);
    try {
      const data = await api.desk.plan(selected, asOf ? new Date(asOf).toISOString() : undefined);
      if (!isCurrent() || data.definition_id !== selected) return;
      setPlan(data);
      if (!asOf) setPinnedAsOf(data.as_of);
      setValues((current) => Object.fromEntries(data.variables.map(({ name, default: fallback }) =>
        [name, current[name] ?? String(fallback ?? "")],
      )));
    } catch (error) {
      if (isCurrent()) setPlanError(deskErrorKey(error));
    } finally {
      if (isCurrent()) setPlanBusy(false);
    }
  }

  async function composeWorkflow(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!task.trim() || busy) return;
    const isCurrent = startOperation();
    setCopyBusy(true);
    setComposing(true);
    setComposeError(false);
    try {
      const { definition } = await api.desk.compose(task.trim());
      if (isCurrent()) {
        setCatalog(current=>current && {...current, definitions:[...new Set([...current.definitions, definition.definition_id])]});
        setQuery({ definition: definition.definition_id });
        planHeading.current?.focus();
        planHeading.current?.scrollIntoView?.({block:"start"});
      }
    } catch {
      if (isCurrent()) setComposeError(true);
    } finally {
      if (isCurrent()) {
        setComposing(false);
        setCopyBusy(false);
      }
    }
  }

  async function createWorkflow(event: FormEvent<HTMLFormElement>, blank = false) {
    event.preventDefault();
    if (busy) return;
    const isCurrent = startOperation();
    setCopyBusy(true);
    setCopyError(undefined);
    setCreateError(undefined);
    try {
      if (blank) {
        const slug = String(new FormData(event.currentTarget).get("slug") ?? "").trim();
        const created = await api.desk.create(`user/${slug}`);
        if (isCurrent()) void navigate(`/desk/edit?${new URLSearchParams({ id: created.definition_id })}`);
        return;
      }
      const definition = await api.desk.copy(selected, `user/${copyName.trim()}`);
      if (!isCurrent()) return;
      setCatalog((current) => current && { ...current, definitions: [...current.definitions, definition.definition_id] });
      copied.current = { id: definition.definition_id, asOf, values };
      setQuery({ definition: definition.definition_id });
    } catch (error) {
      if (isCurrent()) (blank ? setCreateError : setCopyError)(deskErrorKey(error));
    } finally {
      if (isCurrent()) setCopyBusy(false);
    }
  }

  const selectedTemplate = deskTemplateCopy(selected, t);
  const selectedDisplayName = displayNames.get(selected);
  const cutoff = asOf || pinnedAsOf;
  const launchErrorCopy = launchError?.code && Object.prototype.hasOwnProperty.call(launchErrors, launchError.code)
    ? launchErrors[launchError.code as keyof typeof launchErrors]
    : undefined;

  return (
    <div className={deskPage}>
      <header className="space-y-1 border-b pb-4">
        <h1 className="text-2xl font-semibold tracking-tight">{t("desk.title")}</h1>
        <p className="text-sm text-muted-foreground">{t("desk.description")}</p>
      </header>
      <div className="grid min-w-0 gap-5 md:grid-cols-[minmax(12rem,1fr)_minmax(0,2fr)]">
        <div className="min-w-0 space-y-5">
          {loadError && <p role="alert" className="text-sm text-destructive">{t(loadError)} <button type="button" className="underline" onClick={() => setLoadError(undefined)}>{t("runtime.retry")}</button></p>}
          {!catalog && !loadError && <p role="status">{t("desk.loading")}</p>}
          {catalog && <form className="grid gap-2" onSubmit={composeWorkflow} aria-busy={composing}>
            <label className="grid gap-2 text-sm font-semibold">{t("desk.playbook.task")}
              <textarea className={`${deskField} resize-y font-normal`} dir="auto" rows={3} required
                value={task} disabled={composing} onChange={(event) => setTask(event.target.value)} />
            </label>
            <p className="text-xs leading-relaxed text-muted-foreground">{t("desk.playbook.composeHint")}</p>
            <button type="submit" className={deskPrimary} disabled={!task.trim() || busy}>
              {t(composing ? "desk.playbook.composing" : "desk.playbook.compose")}
            </button>
            {composeError && <p role="alert" className="text-sm text-destructive">{t("desk.playbook.composeError")}</p>}
          </form>}
          <section className="max-h-60 space-y-2 overflow-y-auto">
            <h2 className="text-sm font-semibold">{t("desk.runs")}</h2>
            {runError && <p role="alert" className="text-sm text-destructive">{t(runError)} <button type="button" className="underline" onClick={() => setRunError(undefined)}>{t("runtime.retry")}</button></p>}
            {runs?.length === 0 && <p className="text-sm text-muted-foreground">{t("desk.empty")}</p>}
            {runs?.map((run) => {
              const definitionId = deskDefinitionRef(run.definition_id);
              const displayName = deskDisplayName(run) ?? (run.revision === undefined ? displayNames.get(definitionId) : undefined);
              return <Link key={run.id} to={`/desk/runs/${encodeURIComponent(run.id)}`}
                className="flex min-h-11 flex-wrap items-center justify-between gap-2 rounded-md border bg-card px-3 py-2 text-sm hover:bg-muted">
                <div className="min-w-0">
                  <bdi className="break-words">{displayName ?? deskTemplateCopy(run.definition_id, t)?.title ?? definitionName(run.definition_id)}</bdi>
                  {displayName && <bdi className={deskDefinitionIdClass+" sr-only"}>{definitionId}</bdi>}
                </div>
                <span className="text-xs text-muted-foreground">{run.created_at && new Date(run.created_at).toLocaleString(i18n.language) + " · "}{runStatus(run.status)}</span>
              </Link>;
            })}
          </section>
          {catalog && <details className="rounded-lg border bg-card p-3">
            <summary className="cursor-pointer text-sm font-semibold">{t("desk.playbook.startBlank")}</summary>
            <form className="mt-3 grid gap-3" onSubmit={(event) => createWorkflow(event, true)}>
              <label className="grid gap-1 text-sm">{t("desk.playbook.workflowId")}
                <input className={deskField} dir="ltr" name="slug" pattern="[A-Za-z0-9_\-]+" required />
              </label>
              <button type="submit" className={deskPrimary} disabled={busy}>
                {t("desk.playbook.createBlank")}
              </button>
              {createError && <p role="alert" className="text-sm text-destructive">{t(createError)}</p>}
            </form>
          </details>}
          {catalog && ([["templates", catalog.templates], ["saved", catalog.definitions]] as const).map(([label, ids]) =>
            <section key={label} className="space-y-2">
              <h2 className="text-sm font-semibold">{t(`desk.${label}`)}</h2>
              {ids.length === 0 && <p className="text-sm text-muted-foreground">{t("desk.empty")}</p>}
              <ul className="max-h-60 divide-y overflow-y-auto rounded-lg border bg-card">
                {ids.map((id) => {
                  const template = deskTemplateCopy(id, t);
                  const displayName = displayNames.get(id);
                  return <li key={id}>
                    <button type="button" aria-pressed={id === selected} disabled={busy}
                      aria-label={displayName ?? template?.title}
                      aria-description={displayName ? id : template?.description}
                      onClick={() => {
                        setQuery({ definition: id });
                        planHeading.current?.focus();
                      }}
                      className="min-h-11 w-full px-3 py-2 text-start text-sm hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary aria-pressed:bg-primary/10">
                      <bdi className={`break-words font-medium ${displayName || template ? "" : "capitalize"}`}>
                        {displayName ?? template?.title ?? definitionName(id)}
                      </bdi>
                      {displayName && <bdi className={deskDefinitionIdClass+" sr-only"}>{id}</bdi>}
                      {template && <span className="mt-0.5 block text-xs text-muted-foreground" dir="auto">{template.description}</span>}
                    </button>
                  </li>;
                })}
              </ul>
            </section>,
          )}
          {catalog?.migration_report && (
            <details className="min-w-0 rounded-lg border bg-card px-3">
              <summary className="cursor-pointer py-2 text-sm font-medium">{t("desk.migrationReport")}</summary>
              <div className="prose prose-sm max-h-80 max-w-none overflow-auto break-words pb-3 dark:prose-invert" dir="auto">
                <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml disallowedElements={["h1", "img", "a"]}>
                  {catalog.migration_report}
                </ReactMarkdown>
              </div>
            </details>
          )}
        </div>
        <section className="min-w-0 space-y-4 rounded-xl border bg-card p-3 [container-type:inline-size] sm:p-5">
          <h2 ref={planHeading} tabIndex={-1} className="text-lg font-semibold">{t("desk.plan")}</h2>
          {!selected && <p role="status" className="text-sm text-muted-foreground">
            {t(composing ? "desk.playbook.composing" : "desk.choose")}
          </p>}
          {selected && !plan && !planError && <p role="status">{t("desk.loading")}</p>}
          {planError && <p role="alert" className="break-words text-sm text-destructive">{t(planError)}</p>}
          {plan && plan.definition_id === selected && <>
            <div className="space-y-1">
              <h3 className="break-words font-semibold"><bdi>{selectedDisplayName ?? selectedTemplate?.title ?? definitionName(selected)}</bdi></h3>
              {selectedDisplayName && <bdi className={deskDefinitionIdClass+" sr-only"}>{selected}</bdi>}
              {selectedTemplate && <p className="text-sm text-muted-foreground" dir="auto">{selectedTemplate.description}</p>}

            </div>
            <form id="desk-plan" onSubmit={submitPlan} className="grid min-w-0 gap-3 [@container_(min-width:36rem)]:grid-cols-2">
              {plan.variables.map((variable) => {
                const goal = variable.name === "goal";
                const props = {
                  className: deskField, required: variable.required ?? true, disabled: launchBusy || copyBusy,
                  value: values[variable.name] ?? "",
                  onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
                    setValues({ ...values, [variable.name]: event.target.value }),
                };
                return <label key={variable.name} className={"grid min-w-0 gap-1 text-sm" + (goal ? " col-span-full" : "")}>
                  {goal ? t("inbox.objective") : variable.name === "target" ? t("desk.target") : variable.name === "market" ? t("desk.market") : <bdi>{variable.name}</bdi>}
                  {goal ? <textarea dir="auto" rows={3} {...props} /> : <input dir="auto" {...props} />}
                </label>;
              })}
              <label className="grid min-w-0 gap-1 text-sm">
                {t("desk.asOf")}
                <input type="datetime-local" className={deskField} value={asOf}
                  disabled={busy} onChange={(event) => setAsOf(event.target.value)} />
              </label>
              <button type="submit" className={`${deskButton} self-end justify-self-start`}
                disabled={busy}>{t("desk.refreshPlan")}</button>
            </form>
            <details className="space-y-2 text-sm">
              <summary className="cursor-pointer text-muted-foreground">{t("desk.planDetails")}</summary>
            <p className="text-xs text-muted-foreground">{t("desk.version", { revision: plan.revision, schema: plan.schema_version })}</p>
            <dl className="grid gap-2 border-y py-3 text-sm [grid-template-columns:minmax(0,1fr)_minmax(0,1fr)]">
              <dt>{t("desk.asOf")}</dt><dd><bdi>{cutoff ? new Date(cutoff).toLocaleString(i18n.resolvedLanguage) : t("desk.runTime")}</bdi></dd>
              {(["tokens", "requests", "seconds"] as const).map((key) => <div key={key} className="contents">
                <dt>{t(`desk.${key}`)}</dt>
                <dd className="tabular-nums">{plan.budget[key] == null ? t("desk.uncapped") : formatNumber.format(plan.budget[key])}</dd>
              </div>)}
            </dl>
            <div className="space-y-2">
              <h3 className="text-sm font-semibold">{t("desk.data")}</h3>
              {plan.data_requirements.length === 0 && <p className="text-sm text-muted-foreground">{t("desk.empty")}</p>}
              <ul className="space-y-1 text-sm">
                {plan.data_requirements.map((item) => <li key={JSON.stringify([item.data_surface, item.tool_name])}
                  className="flex flex-wrap gap-x-2 break-all">
                  <bdi>{item.data_surface}</bdi>
                  {item.tool_name && <bdi className="text-muted-foreground">{item.tool_name}</bdi>}
                  {item.required && <span className="text-muted-foreground">{t("desk.required")}</span>}
                </li>)}
              </ul>
            </div>
            </details>
            <div className="space-y-2">
              <p className="text-xs text-muted-foreground">{t("automation.hint")}</p>
              <button type="submit" value="launch" form="desk-plan" disabled={busy}
                className={deskPrimary}>{t(launchBusy ? "desk.launching" : "desk.run")}</button>
              {launchError && (
                <div className="space-y-1">
                  <p role="alert" className="break-words text-sm text-destructive">
                    {t(launchErrorCopy?.key ?? (
                      launchError.status === 400 && launchError.message.startsWith("Historical Desk runs require frozen collectors.")
                        ? "desk.historicalCollectorsRequired"
                        : deskErrorKey(launchError)
                    ))}
                  </p>
                  {launchErrorCopy?.showSettings && <Link to="/settings" className="inline-block text-sm text-primary underline underline-offset-4">
                    {t("desk.openModelSettings")}
                  </Link>}
                </div>
              )}
            </div>
            {selected.startsWith("user/") ? (
              <Link to={`/desk/edit?${new URLSearchParams({ id: selected })}`} className={deskButton}>{t("desk.edit")}</Link>
            ) : (
              <form onSubmit={createWorkflow} className="flex flex-wrap items-end gap-2 border-t pt-4">
                <label className="grid min-w-0 flex-1 basis-40 gap-1 text-sm">
                  {t("desk.copyName")}
                  <input className={deskField} dir="ltr" value={copyName} onChange={(event) => setCopyName(event.target.value)}
                    pattern="[A-Za-z0-9_\-]+" required disabled={busy} />
                </label>
                <button disabled={busy} className={deskButton}>{t("desk.copy")}</button>
              </form>
            )}
            {copyError && <p role="alert" className="break-words text-sm text-destructive">{t(copyError)}</p>}
          </>}
        </section>
      </div>
    </div>
  );
}
