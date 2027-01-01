import { ArchivedChats } from "@/components/settings/ArchivedChats";
import { NewsSettings } from "@/components/chat/NewsPlayer";
import { SettingsSearch } from "@/components/settings/SettingsSearch";
import { SetupGuide } from "@/components/settings/SetupGuide";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Database, KeyRound, Loader2, RefreshCw, RotateCcw, Save, Server, SlidersHorizontal } from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { SoftwareUpdateSettings } from "@/components/settings/SoftwareUpdateSettings";
import { NotificationSettings } from "@/components/settings/NotificationPanel";
import { ChannelSettings } from "@/components/settings/ChannelSettings";
import { CustomProviderManager } from "@/components/settings/CustomProviderManager";
import { ModelPicker } from "@/components/settings/ModelPicker";
import { HistoryStorageSettings } from "@/components/settings/HistoryStorageSettings";
import { IndexRefreshToggle } from "@/components/IndexRefreshToggle";
import { TimeDisplaySettings } from "@/components/settings/TimeDisplaySettings";
import { SourcePrioritySettings } from "@/components/settings/SourcePrioritySettings";
import { api, gildataFeatures, type GildataFeature, isAuthRequiredError, type DataSourceSettings, type LLMProviderOption, type LLMSettings } from "@/lib/api";
import { getApiAuthKey, setApiAuthKey } from "@/lib/apiAuth";
import { allowedEfforts, effortLabelKey } from "@/lib/reasoningEffort";

interface LLMFormState {
  provider: string;
  model_name: string;
  base_url: string;
  temperature: number;
  timeout_seconds: number;
  max_retries: number;
  reasoning_effort: string;
}

const fieldClass =
  "w-full rounded-md border bg-background px-3 py-2 text-sm outline-none transition focus:border-primary focus:ring-2 focus:ring-primary/20 disabled:cursor-not-allowed disabled:opacity-60";
const labelClass = "text-sm font-medium";
const hintClass = "text-xs text-muted-foreground";

function toForm(settings: LLMSettings): LLMFormState {
  return {
    provider: settings.provider,
    model_name: settings.model_name,
    base_url: settings.base_url,
    temperature: settings.temperature,
    timeout_seconds: settings.timeout_seconds,
    max_retries: settings.max_retries,
    reasoning_effort: settings.reasoning_effort || "",
  };
}

export function Settings() {
  const { t } = useTranslation();
  const isDesktop = window.vibeDesktop?.isDesktop === true;
  const [settings, setSettings] = useState<LLMSettings | null>(null);
  const [dataSettings, setDataSettings] = useState<DataSourceSettings | null>(null);
  const [form, setForm] = useState<LLMFormState | null>(null);
  const [apiKey, setApiKey] = useState("");
  const [modelOptions, setModelOptions] = useState<string[]>([]);
  const [modelsLoading, setModelsLoading] = useState(false);
  const modelRequest = useRef(0);
  const [modelListHint, setModelListHint] = useState<string | null>(null);
  const [effortLevelsByModel, setEffortLevelsByModel] = useState<Record<string, string[]> | null>(null);
  const [modelLabels, setModelLabels] = useState<Record<string, string>>({});
  const [defaultEffortsByModel, setDefaultEffortsByModel] = useState<Record<string, string>>({});
  const [localApiKey, setLocalApiKeyState] = useState(() => getApiAuthKey());
  const [clearApiKey, setClearApiKey] = useState(false);
  const [tushareToken, setTushareToken] = useState("");
  const [clearTushareToken, setClearTushareToken] = useState(false);
  const [features, setFeatures] = useState<GildataFeature[]>([]);
  const [gildataToken, setGildataToken] = useState("");
  const [clearGildataToken, setClearGildataToken] = useState(false);
  const [saving, setSaving] = useState(false);
  const [dataSaving, setDataSaving] = useState(false);
  const [revision, setRevision] = useState(0);
  const refreshSetup = useCallback(() => setRevision(n => n + 1), []);
  const [modelRetry, retryModel] = useState(0);
  const [dataRetry, retryData] = useState(0);
  const [modelError, setModelError] = useState<unknown>(null);
  const [dataError, setDataError] = useState<unknown>(null);

  useEffect(() => {
    let alive = true;
    setModelError(null);
    api.getLLMSettings().then(value => {
      if (!alive) return;
      const provider = value.providers.find(p => p.name === value.provider);
      setSettings(value);
      setForm(toForm(value));
      setModelOptions(Array.from(new Set([
        value.model_name, provider?.default_model ?? "", ...(provider?.model_options ?? []),
      ].filter(Boolean))));
    }).catch(error => { if (alive) setModelError(error ?? true); });
    return () => { alive = false; };
  }, [modelRetry]);

  useEffect(() => {
    let alive = true;
    setDataError(null);
    api.getDataSourceSettings().then(value => {
      if (!alive) return;
      setDataSettings(value);
      setFeatures(value.gildata_features ?? []);
    }).catch(error => { if (alive) setDataError(error ?? true); });
    return () => { alive = false; };
  }, [dataRetry]);

  const providers = settings?.providers ?? [];
  const selectedProvider = useMemo<LLMProviderOption | undefined>(
    () => providers.find((provider) => provider.name === form?.provider),
    [form?.provider, providers],
  );

  const resetDiscovery = () => {
    modelRequest.current++;
    setModelsLoading(false);
    setModelListHint(null);
    setEffortLevelsByModel(null);
    setModelLabels({});
    setDefaultEffortsByModel({});
  };

  const applyProviderDefaults = (provider = selectedProvider) => {
    if (!provider || !form) return;
    if (form.base_url !== provider.default_base_url) setApiKey("");
    setForm({
      ...form,
      model_name: provider.default_model,
      base_url: provider.default_base_url,
    });
    setModelOptions(Array.from(new Set([provider.default_model, ...(provider.model_options ?? [])])));
    resetDiscovery();
  };

  const onProviderChange = (name: string) => {
    const provider = providers.find((item) => item.name === name);
    if (!provider || !form) return;
    setForm({
      ...form,
      provider: provider.name,
      model_name: provider.default_model,
      base_url: settings?.provider === provider.name
        ? settings.base_url
        : settings?.saved_base_urls?.[provider.name] ?? provider.default_base_url,
    });
    setApiKey("");
    setClearApiKey(false);
    setModelOptions(Array.from(new Set([provider.default_model, ...(provider.model_options ?? [])])));
    resetDiscovery();
  };

  const refreshModels = async ({ refresh }: { refresh: boolean }) => {
    if (!form || !selectedProvider) return;
    // Returning to the same provider must not revive an older discovery.
    const requestId = ++modelRequest.current;
    setModelsLoading(true);
    setModelListHint(null);
    try {
      const result = await api.listLLMModels({
        provider: form.provider,
        base_url: form.base_url,
        api_key: apiKey.trim() || undefined,
        refresh,
      });
      if (modelRequest.current !== requestId) return;
      setModelOptions(Array.from(new Set([
        form.model_name,
        selectedProvider.default_model,
        ...(selectedProvider.model_options ?? []),
        ...result.models,
      ].filter(Boolean))));
      setEffortLevelsByModel(result.effort_levels ?? null);
      setModelLabels(result.model_labels ?? {});
      setDefaultEffortsByModel(result.default_effort_levels ?? {});
      const warningMessages = {
        oauth_discovery_unsupported: t("settings.modelDiscoveryOauthUnsupported"),
        api_key_required: t("settings.modelDiscoveryApiKeyRequired"),
        model_list_unavailable: t("settings.modelDiscoveryUnavailable"),
      };
      setModelListHint(
        result.warning_code
          ? warningMessages[result.warning_code]
          : t("settings.modelsLoaded", { count: result.models.length }),
      );
    } catch (error) {
      if (modelRequest.current !== requestId) return;
      setModelListHint(error instanceof Error ? error.message : t("settings.modelsLoadFailed"));
    } finally {
      if (modelRequest.current === requestId) setModelsLoading(false);
    }
  };

  // The CLI reports which models the login can run and the levels each accepts,
  // so fetch that as soon as the provider is shown rather than on a button press.
  const hasAutomaticModelList = selectedProvider?.automatic_model_list
    ?? (selectedProvider?.auth_type === "claude_cli" || selectedProvider?.name === "openai-codex");
  // A catalog request can rotate OAuth tokens after a 401, even when
  // local expiry is in the future. Defer it until the user opens the picker.
  const oauthPicker = selectedProvider?.auth_type === "oauth";
  const discoverOnOpen = oauthPicker && hasAutomaticModelList && !modelsLoading && !modelListHint
    && settings?.provider === selectedProvider.name && settings.api_key_configured;
  useEffect(() => {
    if (hasAutomaticModelList && !oauthPicker) void refreshModels({ refresh: false });
    // refreshModels reads the form at call time; re-run only when the provider changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasAutomaticModelList, selectedProvider?.name, oauthPicker]);

  // A model's own levels when the provider reports them, else the provider's.
  const visibleEffortLevels =
    (form && effortLevelsByModel?.[form.model_name])
    ?? allowedEfforts(settings, selectedProvider, form?.model_name ?? "", form?.base_url);
  // A level the selected model does not accept would be saved but never take
  // effect, so it is shown and saved as the provider default, with the reason.
  const unsupportedEffort =
    form?.reasoning_effort && !visibleEffortLevels.includes(form.reasoning_effort)
      ? form.reasoning_effort
      : null;
  const unsupportedEffortKey = unsupportedEffort ? effortLabelKey(unsupportedEffort) : undefined;

  const submitLocalApiKey = (event: FormEvent) => {
    event.preventDefault();
    setApiAuthKey(localApiKey);
    toast.success(t("settings.localApiKeySaved"));
    window.location.reload();
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!form) return;
    setSaving(true);
    try {
      const desktop = window.vibeDesktop;
      const savedBase = settings?.provider === form.provider
        ? settings.base_url : settings?.saved_base_urls?.[form.provider] ?? selectedProvider?.default_base_url;
      const endpoint = (url?: string) => (url?.trim() || selectedProvider?.default_base_url || "").replace(/\/+$/, "");
      // Desktop sends secrets over IPC only. Drop the old in-process key
      // before applying a new URL, then restart with its encrypted replacement.
      const replaceEndpoint = !!desktop?.setCredential && !!apiKey.trim() && endpoint(form.base_url) !== endpoint(savedBase);
      const updated = await api.updateLLMSettings({
        ...form,
        reasoning_effort: unsupportedEffort ? "" : form.reasoning_effort,
        api_key: desktop?.setCredential ? undefined : apiKey.trim() || undefined,
        clear_api_key: clearApiKey || replaceEndpoint,
      });
      if (desktop?.setCredential && selectedProvider?.api_key_env && (apiKey.trim() || clearApiKey)) {
        if (selectedProvider.backend === "anthropic" && (clearApiKey || replaceEndpoint)) {
          await desktop.setCredential("ANTHROPIC_AUTH_TOKEN", null);
        }
        await desktop.setCredential(
          selectedProvider.api_key_env,
          clearApiKey ? null : apiKey.trim(),
        );
      }
      setSettings(updated);
      setRevision(n => n + 1);
      setForm(toForm(updated));
      setApiKey("");
      setClearApiKey(false);
      toast.success(t("settings.llmSettingsSaved"));
      if (desktop?.setCredential && selectedProvider?.api_key_env && (apiKey.trim() || clearApiKey)) {
        toast.info(t("settings.desktopCredentialRestarting"));
        await desktop.restartBackend();
      }
    } catch (error) {
      toast.error(t("settings.saveLlmSettingsFailed", {
        message: error instanceof Error
          ? error.message
          : t("settings.unknownError", { defaultValue: "Unknown error" }),
      }));
    } finally {
      setSaving(false);
    }
  };

  const submitDataSources = async (event: FormEvent) => {
    event.preventDefault();
    setDataSaving(true);
    try {
      const desktop = window.vibeDesktop;
      const updated = await api.updateDataSourceSettings({
        tushare_token: desktop?.setCredential ? undefined : tushareToken.trim() || undefined,
        clear_tushare_token: desktop?.setCredential ? false : clearTushareToken,
        gildata_features: features,
        gildata_token: desktop?.setCredential ? undefined : gildataToken.trim() || undefined,
        clear_gildata_token: desktop?.setCredential ? false : clearGildataToken,
      });
      if (desktop?.setCredential && (tushareToken.trim() || clearTushareToken)) {
        await desktop.setCredential(
          "TUSHARE_TOKEN",
          clearTushareToken ? null : tushareToken.trim(),
        );
      }
      if (desktop?.setCredential && (gildataToken.trim() || clearGildataToken)) {
        await desktop.setCredential(
          "GILDATA_TOKEN",
          clearGildataToken ? null : gildataToken.trim(),
        );
      }
      setDataSettings(updated);
      setRevision(n => n + 1);
      setTushareToken("");
      setClearTushareToken(false);
      setGildataToken("");
      setClearGildataToken(false);
      toast.success(t("settings.dataSourceSettingsSaved"));
      if (desktop?.setCredential && (tushareToken.trim() || clearTushareToken || gildataToken.trim() || clearGildataToken)) {
        toast.info(t("settings.desktopCredentialRestarting"));
        await desktop.restartBackend();
      }
    } catch (error) {
      toast.error(t("settings.saveDataSourceSettingsFailed", {
        message: error instanceof Error
          ? error.message
          : t("settings.unknownError", { defaultValue: "Unknown error" }),
      }));
    } finally {
      setDataSaving(false);
    }
  };

  const localApiAccessSection = (
    <form onSubmit={submitLocalApiKey} className="rounded-lg border bg-card p-5 shadow-sm">
      <div className="mb-4 space-y-1">
        <div className="flex items-center gap-2">
          <KeyRound className="h-4 w-4 text-primary" />
          <h2 className="text-base font-semibold">{t("settings.localApiAccess")}</h2>
        </div>
        <p className="text-sm text-muted-foreground">{t("settings.localApiAccessDesc")}</p>
      </div>
      <div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_auto]">
        <label className="grid gap-2">
          <span data-setting-label className={labelClass}>{t("settings.serverApiKey")}</span>
          <input
            type="password"
            value={localApiKey}
            onChange={(event) => setLocalApiKeyState(event.target.value)}
            className={fieldClass}
            placeholder={t("settings.storedInBrowser")}
            autoComplete="current-password"
          />
        </label>
        <button
          type="submit"
          className="inline-flex items-center justify-center gap-2 self-end rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition hover:opacity-90"
        >
          <Save className="h-4 w-4" />
          {t("settings.save")}
        </button>
      </div>
      <p className="mt-2 text-xs text-muted-foreground">{t("settings.storedInBrowser")}</p>
    </form>
  );

  const partnerSection = (
    <section className="rounded-lg border bg-card p-5">
      <h2 className="text-lg font-semibold">{t("gildata.partner")}</h2>
      <div className="mt-2 flex flex-wrap gap-4 text-sm text-primary underline">
        <a href="https://www.gildata.com/products/datamap" target="_blank" rel="noreferrer">{t("gildata.website")}</a>
        {dataSettings && <a href="#gildata-settings">{t("gildata.features")}</a>}
      </div>
    </section>
  );

  const placeholder = (section: "model" | "data", error: unknown, retry: () => void) => {
    const message = error instanceof Error ? error.message : t("settings.unknownError");
    return <div className="space-y-2 border-b py-4 text-sm">
      <h2 className="font-semibold">{t(section === "model" ? "settings.llmSettings" : "settings.dataSourceSettings")}</h2>
      {error == null ? <p role="status">{t("settings.loading")}</p> : <>
        <p role="alert" className="text-destructive">{isAuthRequiredError(error) ? message :
          t(section === "model" ? "settings.loadLlmSettingsFailed" : "settings.loadDataSourceSettingsFailed", { message })}</p>
        <button type="button" className="text-primary" onClick={retry}>{t("reports.refresh")}</button>
      </>}
    </div>;
  };

  const usesManagedAuth = Boolean(
    selectedProvider?.auth_type && selectedProvider.auth_type !== "api_key",
  );
  const keyStatus = settings?.provider === selectedProvider?.name && settings?.api_key_configured
    ? t("settings.configured")
    : selectedProvider?.api_key_required
      ? t("settings.keepCurrentKey")
      : usesManagedAuth && selectedProvider?.login_command
        ? t("settings.providerUsesManagedAuth", { command: selectedProvider.login_command })
        : t("settings.noApiKeyRequired");
  const apiKeyDisabled = !selectedProvider?.api_key_required || clearApiKey;
  const tushareStatus = dataSettings?.tushare_token_configured
    ? t("settings.configured")
    : t("settings.keepCurrentToken");
  const gildataStatus = dataSettings?.gildata_token_configured
    ? t("settings.configured")
    : t("settings.keepCurrentToken");

  return (
    <div data-settings className="mx-auto max-w-5xl space-y-6 p-6">
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">{t("settings.title")}</h1>
        <p className="max-w-3xl text-sm text-muted-foreground">{t("settings.subtitle")}</p>
        <SettingsSearch />
      </div>

      <ArchivedChats />
      <SetupGuide revision={revision} />
      {!isDesktop && localApiAccessSection}
      <section id="model" className="scroll-mt-6 space-y-6">
      {form && settings ? <>
      <div className="space-y-2">
        <h2 className="text-lg font-semibold tracking-tight">{t("settings.llmSettings")}</h2>
        <p className="max-w-3xl text-sm text-muted-foreground">{t("settings.llmSettingsDesc")}</p>
      </div>

      {/* Column ratio matches the data-source section so the
          card seams align down the page. */}
      <form onSubmit={submit} className="grid gap-5 lg:grid-cols-[minmax(0,1.1fr)_minmax(280px,0.9fr)]">
        <section className="rounded-lg border bg-card p-5 shadow-sm">
          <div className="mb-5 flex items-center gap-2">
            <Server className="h-4 w-4 text-primary" />
            <h2 className="text-base font-semibold">{t("settings.connection")}</h2>
          </div>

          <div className="grid gap-4">
            <label className="grid gap-2">
              <span data-setting-label className={labelClass}>{t("settings.provider")}</span>
              <select
                value={form.provider}
                onChange={(event) => onProviderChange(event.target.value)}
                className={fieldClass}
              >
                {providers.map((provider) => (
                  <option key={provider.name} value={provider.name}>{provider.label}</option>
                ))}
              </select>
              <span className={hintClass}>
                {t("settings.providerChangeHint", {
                  defaultValue: "Changing providers updates the recommended model and endpoint.",
                })}
              </span>
            </label>

            <label className="grid gap-2">
              <span data-setting-label className={labelClass}>{t("settings.model")}</span>
              <div className="flex flex-wrap gap-2">
                <ModelPicker
                  value={form.model_name}
                  options={modelOptions}
                  labels={modelLabels}
                  onOpen={discoverOnOpen ? () => void refreshModels({ refresh: false }) : undefined}
                  onChange={(modelName) => setForm({ ...form, model_name: modelName })}
                  ariaLabel={t("settings.model")}
                  optionsAriaLabel={t("settings.modelOptions")}
                />
                <button
                  type="button"
                  onClick={() => void refreshModels({ refresh: true })}
                  disabled={modelsLoading}
                  className="inline-flex shrink-0 items-center gap-2 rounded-md border px-3 py-2 text-sm text-muted-foreground transition hover:bg-muted hover:text-foreground disabled:cursor-not-allowed disabled:opacity-60"
                  title={t("settings.loadModels")}
                >
                  {modelsLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
                  <span className="hidden sm:inline">{t("settings.loadModels")}</span>
                </button>
                <button
                  type="button"
                  onClick={() => applyProviderDefaults()}
                  className="inline-flex shrink-0 items-center gap-2 rounded-md border px-3 py-2 text-sm text-muted-foreground transition hover:bg-muted hover:text-foreground"
                  title={t("settings.useProviderDefaults")}
                >
                  <RotateCcw className="h-4 w-4" />
                  <span className="hidden sm:inline">{t("settings.useProviderDefaults")}</span>
                </button>
              </div>
              <span className={hintClass}>
                {modelListHint || t("settings.modelPickerHint")}
              </span>
            </label>

            <label className="grid gap-2">
              <span data-setting-label className={labelClass}>{t("settings.baseUrl")}</span>
              <input
                value={form.base_url}
                onChange={(event) => {
                  resetDiscovery();
                  setApiKey("");
                  setModelOptions(selectedProvider?.model_options ?? []);
                  setForm({ ...form, base_url: event.target.value });
                }}
                className={fieldClass}
                placeholder={selectedProvider?.default_base_url}
                list={selectedProvider?.base_url_options?.length ? "llm-base-url-options" : undefined}
                disabled={usesManagedAuth}
              />
              {selectedProvider?.base_url_options?.length ? (
                <datalist id="llm-base-url-options">
                  {selectedProvider.base_url_options.map((baseUrl) => (
                    <option key={baseUrl} value={baseUrl} />
                  ))}
                </datalist>
              ) : null}
            </label>

            <label className="grid gap-2">
              <span data-setting-label className={labelClass}>
                {usesManagedAuth
                  ? t("settings.authentication", { defaultValue: "Authentication" })
                  : t("settings.apiKey", { defaultValue: "API key" })}
              </span>
              <div className="relative">
                <KeyRound className="pointer-events-none absolute start-3 top-2.5 h-4 w-4 text-muted-foreground" />
                <input
                  type="password"
                  value={apiKey}
                  onChange={(event) => {
                    resetDiscovery();
                    setApiKey(event.target.value);
                  }}
                  className={`${fieldClass} ps-9`}
                  placeholder={keyStatus}
                  autoComplete="current-password"
                  disabled={apiKeyDisabled}
                />
              </div>
              <div className="flex items-start justify-between gap-3">
                <span className={hintClass}>{keyStatus}</span>
                {selectedProvider?.api_key_required ? (
                  <label className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
                    <input
                      type="checkbox"
                      checked={clearApiKey}
                      onChange={(event) => {
                        setClearApiKey(event.target.checked);
                        if (event.target.checked) setApiKey("");
                      }}
                      className="h-3.5 w-3.5 accent-primary"
                    />
                    {t("settings.clearApiKey")}
                  </label>
                ) : null}
              </div>
            </label>
          </div>
        </section>

        <section className="rounded-lg border bg-card p-5 shadow-sm">
          <div className="mb-5 flex items-center gap-2">
            <SlidersHorizontal className="h-4 w-4 text-primary" />
            <h2 className="text-base font-semibold">{t("settings.generation")}</h2>
          </div>

          <div className="grid gap-4">
            <label className="grid gap-2">
              <span data-setting-label className={labelClass}>{t("settings.temperature")}</span>
              <input
                type="number"
                min={0}
                max={2}
                step={0.1}
                value={form.temperature}
                onChange={(event) => setForm({ ...form, temperature: Number(event.target.value) })}
                className={fieldClass}
              />
              <span className={hintClass}>{t("settings.temperatureDesc")}</span>
            </label>

            <label className="grid gap-2">
              <span data-setting-label className={labelClass}>{t("settings.timeoutSeconds")}</span>
              <input
                type="number"
                min={1}
                max={3600}
                step={1}
                value={form.timeout_seconds}
                onChange={(event) => setForm({ ...form, timeout_seconds: Number(event.target.value) })}
                className={fieldClass}
              />
            </label>

            <label className="grid gap-2">
              <span data-setting-label className={labelClass}>{t("settings.maxRetries")}</span>
              <input
                type="number"
                min={0}
                max={20}
                step={1}
                value={form.max_retries}
                onChange={(event) => setForm({ ...form, max_retries: Number(event.target.value) })}
                className={fieldClass}
              />
            </label>

            <label className="grid gap-2">
              <span data-setting-label className={labelClass}>{t("settings.reasoningEffort")}</span>
              <select
                value={unsupportedEffort ? "" : form.reasoning_effort}
                onChange={(event) => setForm({ ...form, reasoning_effort: event.target.value })}
                className={fieldClass}
              >
                <option value="">{t("settings.providerDefault")}</option>
                {visibleEffortLevels.map((level) => {
                  const labelKey = effortLabelKey(level);
                  return (
                    <option key={level} value={level}>
                      {labelKey ? t(labelKey) : level}
                    </option>
                  );
                })}
              </select>
              <span className={hintClass}>{t("settings.reasoningEffortDesc")}</span>
              {form.provider === "openai-codex" && defaultEffortsByModel[form.model_name] && (
                <span className={hintClass}>
                  {t("settings.providerDefault")}:
                  {" "}{effortLabelKey(defaultEffortsByModel[form.model_name])
                    ? t(effortLabelKey(defaultEffortsByModel[form.model_name])!)
                    : defaultEffortsByModel[form.model_name]}
                </span>
              )}
              {unsupportedEffort && (
                <span className={hintClass}>
                  {t("settings.reasoningEffortReset", {
                    level: unsupportedEffortKey ? t(unsupportedEffortKey) : unsupportedEffort,
                  })}
                </span>
              )}
            </label>

            <div className="rounded-md border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
              <span className="font-medium text-foreground">{t("settings.saved")}: </span>
              <span className="break-all font-mono">{settings.env_path}</span>
            </div>

            <button
              type="submit"
              disabled={saving}
              className="inline-flex items-center justify-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-70"
            >
              {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
              {saving ? t("settings.saving") : t("settings.save")}
            </button>
          </div>
        </section>
      </form>

      <CustomProviderManager activeProvider={settings.provider} onActivated={() => {
        resetDiscovery();
        setApiKey("");
        setClearApiKey(false);
        setSettings(null);
        setForm(null);
        retryModel(n => n + 1);
        setRevision(n => n + 1);
      }} />
      </> : placeholder("model", modelError, () => retryModel(n => n + 1))}
      </section>

      <section id="data" className="scroll-mt-6 space-y-6">
      <div className="space-y-2 rounded-lg border bg-card px-5 py-3 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-semibold">{t("home.marketPulse")}</h2>
          <IndexRefreshToggle />
        </div>
        <NewsSettings/>
      </div>
      {partnerSection}
      {dataSettings ? (
      <form onSubmit={submitDataSources} className="rounded-lg border bg-card p-5 shadow-sm">
        <div className="mb-5 space-y-1">
          <div className="flex items-center gap-2">
            <Database className="h-4 w-4 text-primary" />
            <h2 className="text-base font-semibold">{t("settings.dataSourceSettings")}</h2>
          </div>
          <p className="text-sm text-muted-foreground">{t("settings.dataSourceSettingsDesc")}</p>
        </div>

        <div className="grid gap-5 lg:grid-cols-[minmax(0,1.1fr)_minmax(280px,0.9fr)]">
          <div className="grid gap-4">
            <label className="grid gap-2">
              <span data-setting-label className={labelClass}>{t("settings.tushareToken")}</span>
              <div className="relative">
                <KeyRound className="pointer-events-none absolute start-3 top-2.5 h-4 w-4 text-muted-foreground" />
                <input
                  type="password"
                  value={tushareToken}
                  onChange={(event) => setTushareToken(event.target.value)}
                  className={`${fieldClass} ps-9`}
                  placeholder={tushareStatus}
                  autoComplete="current-password"
                  disabled={clearTushareToken}
                />
              </div>
              <div className="flex items-start justify-between gap-3">
                <span className={hintClass}>
                  {t("settings.tushareTokenDesc", {
                    defaultValue: "Used for China A-share, futures, fund, and macro data. If unset, the project falls back to AKShare where available.",
                  })}
                </span>
                <label className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
                  <input
                    type="checkbox"
                    checked={clearTushareToken}
                    onChange={(event) => {
                      setClearTushareToken(event.target.checked);
                      if (event.target.checked) setTushareToken("");
                    }}
                    className="h-3.5 w-3.5 accent-primary"
                  />
                  {t("settings.clearTushareToken")}
                </label>
              </div>
            </label>

            <label className="grid gap-2">
              <span data-setting-label className={labelClass}>{t("settings.gildataToken")}</span>
              <div className="relative">
                <KeyRound className="pointer-events-none absolute start-3 top-2.5 h-4 w-4 text-muted-foreground" />
                <input
                  type="password"
                  value={gildataToken}
                  onChange={(event) => setGildataToken(event.target.value)}
                  className={`${fieldClass} ps-9`}
                  placeholder={gildataStatus}
                  autoComplete="current-password"
                  disabled={clearGildataToken}
                />
              </div>
              <div className="flex items-start justify-between gap-3">
                <span className={hintClass}>
                  {t("settings.gildataTokenDesc", {
                    defaultValue: "Optional Gildata data credentials.",
                  })}
                </span>
                <label className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
                  <input
                    type="checkbox"
                    checked={clearGildataToken}
                    onChange={(event) => {
                      setClearGildataToken(event.target.checked);
                      if (event.target.checked) setGildataToken("");
                    }}
                    className="h-3.5 w-3.5 accent-primary"
                  />
                  {t("settings.clearGildataToken")}
                </label>
              </div>
            </label>

            <fieldset id="gildata-settings" disabled={dataSaving} className="grid gap-2 rounded-md border p-3">
              <legend className="px-1 text-sm font-medium">{t("gildata.features")}</legend>
              <p className="text-sm text-muted-foreground">{t("gildata.optInHelp")}</p>
              {gildataFeatures.map(feature => <label key={feature} className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={features.includes(feature)}
                  onChange={event => setFeatures(event.target.checked
                    ? [...features, feature] : features.filter(item => item !== feature))} />
                {t(`gildata.${feature}`)}
              </label>)}
            </fieldset>
            <div className="rounded-md border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
              <span className="font-medium text-foreground">{t("settings.saved")}: </span>
              <span className="break-all font-mono">{dataSettings.env_path}</span>
            </div>

            <button
              type="submit"
              disabled={dataSaving}
              className="inline-flex items-center justify-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-70"
            >
              {dataSaving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
              {dataSaving ? t("settings.saving") : t("settings.saveDataSourceSettings")}
            </button>
          </div>

          <div className="rounded-md border bg-muted/20 p-4">
            <div className="mb-3 flex items-center justify-between gap-3">
              <span className="text-sm font-medium">{t("settings.baostock")}</span>
              <span className={`rounded-full px-2 py-0.5 text-xs ${dataSettings.baostock_supported ? "bg-success/10 text-success" : "bg-warning/10 text-warning"}`}>
                {dataSettings.baostock_supported ? t("settings.loaderAvailable") : t("settings.noProjectLoader")}
              </span>
            </div>
            <div className="space-y-2 text-sm text-muted-foreground">
              <p>{dataSettings.baostock_message}</p>
              <p>
                {dataSettings.baostock_installed
                  ? t("settings.pythonPackageInstalled")
                  : t("settings.pythonPackageNotInstalled")}
              </p>
            </div>
          </div>
        </div>
      </form>

      ) : placeholder("data", dataError, () => retryData(n => n + 1))}
      {dataSettings && <SourcePrioritySettings settings={dataSettings} onChanged={saved => {
        setDataSettings(saved);
        refreshSetup();
      }} />}
      </section>

      <section id="channels" className="scroll-mt-6 space-y-6">
        <ChannelSettings onChanged={refreshSetup} />
        <NotificationSettings onChanged={refreshSetup} />
      </section>
      <TimeDisplaySettings />
      <SoftwareUpdateSettings />
      <HistoryStorageSettings />
    </div>
  );
}
