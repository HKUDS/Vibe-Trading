import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { useTranslation } from "react-i18next";
import { api } from "@/lib/api";
import { STATUS_TRANSLATION_KEYS } from "@/lib/swarmI18n";
import { deskButton, deskField, deskPage, deskPrimary, deskTemplateCopy } from "@/components/desk/ui";
import type { DeskCatalog, DeskPlan, DeskRunSummary } from "@/components/desk/types";

function definitionName(id: string): string {
  return (id.split("/")[1] ?? id).replace(/[_-]/g, " ");
}

export function Desk() {
  const { t, i18n } = useTranslation();
  const [query, setQuery] = useSearchParams();
  const selected = query.get("definition") ?? "";
  const [catalog, setCatalog] = useState<DeskCatalog>();
  const [runs, setRuns] = useState<DeskRunSummary[]>();
  const [loadError, setLoadError] = useState("");
  const [runError, setRunError] = useState("");
  const [plan, setPlan] = useState<DeskPlan>();
  const [planError, setPlanError] = useState("");
  const [copyError, setCopyError] = useState("");
  const [asOf, setAsOf] = useState("");
  const [values, setValues] = useState<Record<string, string>>({});
  const [copyName, setCopyName] = useState("");
  const [copyBusy, setCopyBusy] = useState(false);
  const [planBusy, setPlanBusy] = useState(false);
  const planHeading = useRef<HTMLHeadingElement>(null);
  const formatNumber = new Intl.NumberFormat(i18n.resolvedLanguage);

  function runStatus(status: DeskRunSummary["status"]) {
    const key = Object.prototype.hasOwnProperty.call(STATUS_TRANSLATION_KEYS, status)
      ? status as keyof typeof STATUS_TRANSLATION_KEYS
      : "unknown";
    return t(STATUS_TRANSLATION_KEYS[key]);
  }

  useEffect(() => {
    let active = true;
    api.desk.catalog().then((data) => { if (active) setCatalog(data); })
      .catch((error: Error) => { if (active) setLoadError(error.message); });
    api.desk.runs().then((data) => { if (active) setRuns(data); })
      .catch((error: Error) => { if (active) setRunError(error.message); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    setPlan(undefined);
    setPlanError("");
    setCopyError("");
    setAsOf("");
    setCopyName("");
    if (!selected) return;
    let active = true;
    api.desk.plan(selected).then((data) => {
      if (!active) return;
      setPlan(data);
      setValues(Object.fromEntries(data.variables.map((item) => [item.name, String(item.default ?? "")])));
    }).catch((error: Error) => { if (active) setPlanError(error.message); });
    return () => { active = false; };
  }, [selected]);

  async function refreshPlan(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPlanBusy(true);
    setPlanError("");
    try {
      const data = await api.desk.plan(selected, asOf ? new Date(asOf).toISOString() : undefined);
      setPlan((current) => current?.definition_id === data.definition_id ? data : current);
    } catch (error) {
      setPlanError((error as Error).message);
    } finally {
      setPlanBusy(false);
    }
  }

  async function copyTemplate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setCopyBusy(true);
    setCopyError("");
    try {
      const definition = await api.desk.copy(selected, `user/${copyName.trim()}`);
      setCatalog((current) => current && { ...current, definitions: [...current.definitions, definition.definition_id] });
      setQuery({ definition: definition.definition_id });
    } catch (error) {
      setCopyError((error as Error).message);
    } finally {
      setCopyBusy(false);
    }
  }

  const selectedTemplate = deskTemplateCopy(selected, t);

  return (
    <div className={deskPage}>
      <header className="space-y-1 border-b pb-4">
        <h1 className="text-2xl font-semibold tracking-tight">{t("desk.title")}</h1>
        <p className="text-sm text-muted-foreground">{t("desk.description")}</p>
      </header>
      <div className="grid min-w-0 gap-5 md:grid-cols-[minmax(12rem,1fr)_minmax(0,2fr)]">
        <div className="min-w-0 space-y-5">
          {loadError && <p role="alert">{loadError}</p>}
          {!catalog && !loadError && <p role="status">{t("desk.loading")}</p>}
          {catalog && ([["templates", catalog.templates], ["saved", catalog.definitions]] as const).map(([label, ids]) =>
            <section key={label} className="space-y-2">
              <h2 className="text-sm font-semibold">{t(`desk.${label}`)}</h2>
              {ids.length === 0 && <p className="text-sm text-muted-foreground">{t("desk.empty")}</p>}
              <ul className="max-h-60 divide-y overflow-y-auto rounded-lg border bg-card">
                {ids.map((id) => {
                  const template = deskTemplateCopy(id, t);
                  return <li key={id}>
                    <button type="button" aria-pressed={id === selected} disabled={copyBusy || planBusy}
                      aria-label={template?.title} aria-description={template?.description}
                      onClick={() => {
                        setQuery({ definition: id });
                        planHeading.current?.focus();
                      }}
                      className="min-h-11 w-full px-3 py-2 text-start text-sm hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary aria-pressed:bg-primary/10">
                      <bdi className={`break-words font-medium ${template ? "" : "capitalize"}`}>{template?.title ?? definitionName(id)}</bdi>
                      {template && <span className="mt-0.5 block text-xs text-muted-foreground" dir="auto">{template.description}</span>}
                    </button>
                  </li>;
                })}
              </ul>
            </section>,
          )}
          <section className="space-y-2">
            <h2 className="text-sm font-semibold">{t("desk.runs")}</h2>
            {runError && <p role="alert">{runError}</p>}
            {runs?.length === 0 && <p className="text-sm text-muted-foreground">{t("desk.empty")}</p>}
            {runs?.map((run) => <Link key={run.id} to={`/desk/runs/${encodeURIComponent(run.id)}`}
              className="flex min-h-11 flex-wrap items-center justify-between gap-2 rounded-md border bg-card px-3 py-2 text-sm hover:bg-muted">
              <bdi className="break-words">{deskTemplateCopy(run.definition_id, t)?.title ?? definitionName(run.definition_id)}</bdi>
              <span className="text-xs text-muted-foreground">{runStatus(run.status)}</span>
            </Link>)}
          </section>
        </div>
        <section className="min-w-0 space-y-4 rounded-xl border bg-card p-3 sm:p-5">
          <h2 ref={planHeading} tabIndex={-1} className="text-lg font-semibold">{t("desk.plan")}</h2>
          {!selected && <p className="text-sm text-muted-foreground">{t("desk.choose")}</p>}
          {selected && !plan && !planError && <p role="status">{t("desk.loading")}</p>}
          {planError && <p role="alert" className="break-words text-sm text-destructive">{planError}</p>}
          {plan && plan.definition_id === selected && <>
            <div className="space-y-1">
              <h3 className="break-words font-semibold"><bdi>{selectedTemplate?.title ?? definitionName(selected)}</bdi></h3>
              {selectedTemplate && <p className="text-sm text-muted-foreground" dir="auto">{selectedTemplate.description}</p>}
              <p className="text-sm text-muted-foreground">
                {t("desk.version", { revision: plan.revision, schema: plan.schema_version })}
              </p>
            </div>
            <form onSubmit={refreshPlan} className="grid min-w-0 gap-3 sm:grid-cols-2">
              {plan.variables.map((variable) => <label key={variable.name} className="grid min-w-0 gap-1 text-sm">
                {variable.name === "target" ? t("desk.target") : variable.name === "market" ? t("desk.market") : <bdi>{variable.name}</bdi>}
                <input className={deskField} dir="auto" required={variable.required ?? true}
                  value={values[variable.name] ?? ""} onChange={(event) => setValues({ ...values, [variable.name]: event.target.value })} />
              </label>)}
              <label className="grid min-w-0 gap-1 text-sm">
                {t("desk.asOf")}
                <input type="datetime-local" className={deskField} value={asOf} onChange={(event) => setAsOf(event.target.value)} />
              </label>
              <button className={`${deskButton} self-end justify-self-start`} disabled={planBusy}>{t("desk.refreshPlan")}</button>
            </form>
            <dl className="grid gap-2 border-y py-3 text-sm [grid-template-columns:minmax(0,1fr)_minmax(0,1fr)]">
              <dt>{t("desk.asOf")}</dt><dd><bdi>{plan.as_of ? new Date(plan.as_of).toLocaleString(i18n.resolvedLanguage) : t("desk.runTime")}</bdi></dd>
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
            <div className="space-y-2">
              <button type="button" disabled className={deskPrimary}>{t("desk.run")}</button>
              <p className="text-sm text-muted-foreground">{t("desk.launchUnavailable")}</p>
            </div>
            {selected.startsWith("user/") ? (
              <Link to={`/desk/edit?${new URLSearchParams({ id: selected })}`} className={deskButton}>{t("desk.edit")}</Link>
            ) : (
              <form onSubmit={copyTemplate} className="flex flex-wrap items-end gap-2 border-t pt-4">
                <label className="grid min-w-0 flex-1 basis-40 gap-1 text-sm">
                  {t("desk.copyName")}
                  <input className={deskField} dir="ltr" value={copyName} onChange={(event) => setCopyName(event.target.value)}
                    pattern="[A-Za-z0-9_\-]+" required disabled={copyBusy} />
                </label>
                <button disabled={copyBusy} className={deskButton}>{t("desk.copy")}</button>
              </form>
            )}
            {copyError && <p role="alert" className="break-words text-sm text-destructive">{copyError}</p>}
          </>}
        </section>
      </div>
    </div>
  );
}
