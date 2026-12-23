import providerCatalog from "../../../../agent/src/providers/llm_providers.json";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Settings } from "../Settings";

const apiMock = vi.hoisted(() => ({
  getLLMSettings: vi.fn(),
  getDataSourceSettings: vi.fn(),
  listLLMModels: vi.fn(),
  updateLLMSettings: vi.fn(),
  updateDataSourceSettings: vi.fn(),
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    api: apiMock,
    isAuthRequiredError: vi.fn(() => false),
  };
});

vi.mock("@/lib/apiAuth", () => ({
  getApiAuthKey: vi.fn(() => ""),
  setApiAuthKey: vi.fn(),
}));

vi.mock("@/components/settings/ChannelSettings", () => ({ ChannelSettings: () => null }));
vi.mock("@/components/settings/SourcePrioritySettings", () => ({
  SourcePrioritySettings: () => null,
}));

const providers = [
  { name: "openai-codex", label: "OpenAI Codex", api_key_env: null, base_url_env: null,
    default_model: "openai-codex/gpt-6-sol", default_base_url: "https://chatgpt.com/backend-api/codex/responses",
    api_key_required: false, auth_type: "oauth", reasoning_efforts: ["low", "medium", "high", "ultra"] },
  {
    name: "claude-cli",
    label: "Claude Code CLI (local login)",
    api_key_env: null,
    base_url_env: "CLAUDE_CLI_BASE_URL",
    default_model: "claude-opus-5-5",
    default_base_url: "",
    api_key_required: false,
    auth_type: "claude_cli",
    reasoning_efforts: ["low", "medium", "high", "xhigh", "max"],
  },
  {
    name: "openrouter",
    label: "OpenRouter",
    api_key_env: "OPENROUTER_API_KEY",
    base_url_env: "OPENROUTER_BASE_URL",
    default_model: "deepseek/deepseek-v3.2",
    default_base_url: "https://openrouter.ai/api/v1",
    api_key_required: true,
    auth_type: "api_key",
    reasoning_efforts: ["none", "low", "medium", "high", "max"],
  },
];

function llmSettings(overrides = {}) {
  return {
    provider: "claude-cli",
    model_name: "claude-opus-5-5",
    base_url: "",
    api_key_env: null,
    api_key_configured: true,
    api_key_required: false,
    temperature: 0,
    timeout_seconds: 120,
    max_retries: 2,
    reasoning_effort: "",
    sse_timeout_seconds: 300,
    env_path: "agent/.env",
    providers,
    ...overrides,
  };
}

const modelList = {
  provider: "claude-cli",
  models: ["claude-opus-5-5", "claude-sonnet-4-6", "claude-haiku-4-5-20251001"],
  source: "provider",
  warning_code: null,
  effort_levels: {
    "claude-opus-5-5": ["low", "medium", "high", "xhigh", "max"],
    "claude-sonnet-4-6": ["low", "medium", "high", "max"],
    "claude-haiku-4-5-20251001": [],
  },
};

function effortSelect(): HTMLSelectElement {
  return screen.getByText("Reasoning Effort").closest("label")!.querySelector("select")!;
}

function effortOptions(): string[] {
  return Array.from(effortSelect().options).map((option) => option.value);
}

const catalogOnlyProvider = {
  ...providerCatalog.find((entry) => entry.name === "opencode")!,
  name: "catalog-test", label: "Catalog Test", api_key_env: "CATALOG_TEST_KEY",
  base_url_env: "CATALOG_TEST_URL", default_model: "catalog-model",
};

it.each([
  { provider: providerCatalog.find((entry) => entry.name === "opencode")!, isDesktop: true },
  { provider: catalogOnlyProvider, isDesktop: true },
  { provider: catalogOnlyProvider, isDesktop: false },
])("saves $provider.name credentials (desktop=$isDesktop)", async ({ provider, isDesktop }) => {
  const name = provider.name;
  const settings = llmSettings({ provider: name, providers: [provider], model_name: provider.default_model });
  const desktop = { isDesktop: true, setCredential: vi.fn().mockResolvedValue({}), restartBackend: vi.fn().mockResolvedValue(true) };
  vi.stubGlobal("vibeDesktop", isDesktop ? desktop : undefined);
  try {
    apiMock.getLLMSettings.mockResolvedValue(settings);
    apiMock.getDataSourceSettings.mockResolvedValue({});
    apiMock.updateLLMSettings.mockResolvedValue(settings);
    render(<Settings />);
    const form = (await screen.findByDisplayValue(provider.label)).closest("form")!;
    fireEvent.change(form.querySelector('input[type="password"]')!, { target: { value: "desktop-test-secret" } });
    fireEvent.click(form.querySelector('button[type="submit"]')!);
    await waitFor(() => expect(apiMock.updateLLMSettings).toHaveBeenCalled());
    expect(apiMock.updateLLMSettings).toHaveBeenLastCalledWith(expect.objectContaining({
      provider: name, api_key: isDesktop ? undefined : "desktop-test-secret", clear_api_key: false,
    }));
    if (isDesktop) {
      await waitFor(() => expect(desktop.restartBackend).toHaveBeenCalled());
      expect(desktop.setCredential).toHaveBeenCalledWith(provider.api_key_env, "desktop-test-secret");
    } else {
      expect(desktop.setCredential).not.toHaveBeenCalled();
    }
  } finally {
    vi.unstubAllGlobals();
  }
});

describe("Settings with the claude-cli provider", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getDataSourceSettings.mockResolvedValue({
      tushare_token_configured: false,
      baostock_supported: true,
      baostock_installed: true,
      baostock_message: "BaoStock available",
      env_path: "agent/.env",
    });
    apiMock.listLLMModels.mockResolvedValue(modelList);
  });

  it("finds a translated label without searching or updating field values", async () => {
    apiMock.getLLMSettings.mockResolvedValue(llmSettings());
    render(<Settings />);
    const field = await screen.findByRole("combobox", { name: "Model" });
    const search = screen.getByRole("searchbox", { name: "Find a setting" });
    fireEvent.change(search, { target: { value: "claude-opus-5-5" } });
    expect(screen.queryByRole("button", { name: "claude-opus-5-5" })).toBeNull();
    fireEvent.change(search, { target: { value: "model" } });
    fireEvent.click(await screen.findByRole("button", { name: "Model" }));
    expect(field).toHaveFocus();
    expect(search).toHaveValue("");
    expect(apiMock.updateLLMSettings).not.toHaveBeenCalled();
  });

  it("offers registry model candidates before online discovery and saves the selection", async () => {
    const provider = {
      ...providers.find((entry) => entry.name === "openrouter")!,
      ...providerCatalog.find((entry) => entry.name === "openrouter")!,
    };
    const candidate = provider.model_options!.find((model) => model !== provider.default_model)!;
    const settings = llmSettings({
      provider: provider.name,
      model_name: provider.default_model,
      base_url: provider.default_base_url,
      providers: [provider],
    });
    apiMock.getLLMSettings.mockResolvedValue(settings);
    apiMock.updateLLMSettings.mockResolvedValue({ ...settings, model_name: candidate });
    render(<Settings />);
    const input = await screen.findByRole("combobox", { name: "Model" });
    expect(effortOptions()).toEqual(["", "none", "low", "medium", "high", "max"]);
    fireEvent.click(input);
    expect(await screen.findByText(candidate)).toBeInTheDocument();
    fireEvent.change(input, { target: { value: candidate } });
    fireEvent.click(effortSelect().closest("form")!.querySelector('button[type="submit"]')!);
    await waitFor(() => expect(apiMock.updateLLMSettings).toHaveBeenCalledWith(
      expect.objectContaining({ provider: provider.name, model_name: candidate,
        base_url: provider.default_base_url }),
    ));
    expect(apiMock.listLLMModels).not.toHaveBeenCalled();
  });

  it("honors registry discovery policy without guessing from the provider name", async () => {
    apiMock.getLLMSettings.mockResolvedValue(llmSettings({
      providers: providers.map((provider) => ({ ...provider, automatic_model_list: false })),
    }));
    render(<Settings />);
    await screen.findByRole("combobox", { name: "Model" });
    expect(apiMock.listLLMModels).not.toHaveBeenCalled();
  });

  it("loads the CLI model list on open and offers the selected model's levels", async () => {
    apiMock.getLLMSettings.mockResolvedValue(llmSettings());
    render(<Settings />);

    await waitFor(() =>
      expect(apiMock.listLLMModels).toHaveBeenCalledWith(
        expect.objectContaining({ provider: "claude-cli", refresh: false }),
      ),
    );
    await waitFor(() => expect(effortOptions()).toContain("xhigh"));
    expect(effortOptions()).toEqual(["", "low", "medium", "high", "xhigh", "max"]);
  });

  it("narrows the levels when a model without them is picked", async () => {
    apiMock.getLLMSettings.mockResolvedValue(llmSettings());
    render(<Settings />);
    // xhigh is also offered by the provider fallback while the per-model
    // levels are still loading, so wait for the fetch to actually land.
    expect(await screen.findByText("Loaded 3 available models.")).toBeInTheDocument();

    fireEvent.change(screen.getByRole("combobox", { name: "Model" }), {
      target: { value: "claude-haiku-4-5-20251001" },
    });

    expect(effortOptions()).toEqual([""]);
  });

  it("resets a level the selected model does not accept and says why", async () => {
    apiMock.getLLMSettings.mockResolvedValue(
      llmSettings({ model_name: "claude-sonnet-4-6", reasoning_effort: "xhigh" }),
    );
    render(<Settings />);

    // The hint appears once the model list says sonnet-4-6 has no xhigh.
    // The hint names the level by its label, as the menu does, not by its id.
    expect(await screen.findByText(/does not support Extra high/)).toBeInTheDocument();
    expect(effortSelect().value).toBe("");
    expect(effortOptions()).not.toContain("xhigh");

    apiMock.updateLLMSettings.mockResolvedValue(llmSettings({ model_name: "claude-sonnet-4-6" }));
    fireEvent.click(effortSelect().closest("form")!.querySelector('button[type="submit"]')!);
    await waitFor(() =>
      expect(apiMock.updateLLMSettings).toHaveBeenCalledWith(
        expect.objectContaining({ reasoning_effort: "" }),
      ),
    );
  });

  it("drops a model list that arrives after the provider was switched", async () => {
    let answer: (value: typeof modelList) => void = () => {};
    apiMock.listLLMModels.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    apiMock.getLLMSettings.mockResolvedValue(llmSettings());
    render(<Settings />);
    await waitFor(() => expect(apiMock.listLLMModels).toHaveBeenCalled());

    fireEvent.change(screen.getByDisplayValue("Claude Code CLI (local login)"), {
      target: { value: "openrouter" },
    });
    expect(screen.getByPlaceholderText("Leave blank to keep the current key")).toBeEnabled();
    answer(modelList);
    await new Promise((resolve) => setTimeout(resolve, 0));

    fireEvent.click(screen.getByRole("combobox", { name: "Model" }));
    expect(screen.queryByText("claude-sonnet-4-6")).not.toBeInTheDocument();
  });
});


it("restores a saved provider URL while keeping the catalog reset available", async () => {
  apiMock.getLLMSettings.mockResolvedValue(llmSettings({
    saved_base_urls: {openrouter: "https://saved.invalid/v1"},
  }));
  apiMock.getDataSourceSettings.mockResolvedValue({});
  apiMock.listLLMModels.mockResolvedValue(modelList);
  render(<Settings />);
  fireEvent.change(await screen.findByDisplayValue("Claude Code CLI (local login)"), {
    target: { value: "openrouter" },
  });
  expect(screen.getByDisplayValue("https://saved.invalid/v1")).toBeInTheDocument();
  fireEvent.click(screen.getByTitle("Use provider defaults"));
  expect(screen.getByDisplayValue("https://openrouter.ai/api/v1")).toBeInTheDocument();
});

it("rejects stale discovery even after switching back to the same provider", async () => {
  vi.clearAllMocks();
  apiMock.getDataSourceSettings.mockResolvedValue({});
  apiMock.getLLMSettings.mockResolvedValue(llmSettings());
  let answer!: (result: typeof modelList) => void;
  apiMock.listLLMModels.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }))
    .mockResolvedValueOnce({ ...modelList, models: ["current-model"] });
  render(<Settings />);
  const select = await screen.findByDisplayValue("Claude Code CLI (local login)");
  await waitFor(() => expect(apiMock.listLLMModels).toHaveBeenCalledTimes(1));
  fireEvent.change(select, { target: { value: "openrouter" } });
  fireEvent.change(select, { target: { value: "claude-cli" } });
  await waitFor(() => expect(apiMock.listLLMModels).toHaveBeenCalledTimes(2));
  answer(modelList);
  await new Promise(resolve => setTimeout(resolve, 0));
  fireEvent.click(screen.getByRole("combobox", { name: "Model" }));
  expect(screen.getByText("current-model")).toBeInTheDocument();
  expect(screen.queryByText("claude-sonnet-4-6")).not.toBeInTheDocument();
});

describe("Settings with Codex OAuth discovery", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getDataSourceSettings.mockResolvedValue({});
    apiMock.getLLMSettings.mockResolvedValue(llmSettings({
      provider: "openai-codex", model_name: "openai-codex/saved-model",
    }));
  });

  it("keeps expired OAuth logins untouched until the user requests discovery", async () => {
    apiMock.getLLMSettings.mockResolvedValue(llmSettings({
      provider: "openai-codex", model_name: "openai-codex/saved-model", api_key_configured: false,
    }));
    render(<Settings />);
    fireEvent.click(await screen.findByDisplayValue("openai-codex/saved-model"));
    expect(apiMock.listLLMModels).not.toHaveBeenCalled();
  });

  it("automatically discovers account models, labels and efforts when the picker opens", async () => {
    apiMock.listLLMModels.mockResolvedValue({
      provider: "openai-codex", models: ["openai-codex/available"], source: "provider",
      model_labels: {"openai-codex/available": "Available model"},
      effort_levels: {"openai-codex/available": ["medium", "ultra"]},
      default_effort_levels: {"openai-codex/available": "medium"},
    });
    render(<Settings />);
    const input = await screen.findByRole("combobox", {name: "Model"});
    expect(apiMock.listLLMModels).not.toHaveBeenCalled();
    fireEvent.click(input);
    await waitFor(() => expect(apiMock.listLLMModels).toHaveBeenCalledWith(
      expect.objectContaining({provider: "openai-codex", refresh: false}),
    ));
    expect(await screen.findByText("Loaded 1 available models.")).toBeInTheDocument();
    expect(input).toHaveValue("openai-codex/saved-model");
    fireEvent.click(screen.getByRole("option", {name: /Available model/}));
    expect(input).toHaveValue("openai-codex/available");
    expect(effortOptions()).toEqual(["", "medium", "ultra"]);
    expect(screen.getByText(/Provider default: Medium/)).toBeInTheDocument();
  });

  it("retains the saved model and manual entry after unavailable discovery", async () => {
    apiMock.listLLMModels.mockResolvedValue({
      provider: "openai-codex", models: ["openai-codex/gpt-6-sol"],
      source: "default", warning_code: "model_list_unavailable",
    });
    render(<Settings />);
    const input = await screen.findByRole("combobox", {name: "Model"});
    fireEvent.click(input);
    await waitFor(() => expect(apiMock.listLLMModels).toHaveBeenCalled());
    expect(input).toHaveValue("openai-codex/saved-model");
    fireEvent.change(input, {target: {value: "openai-codex/manual-model"}});
    expect(input).toHaveValue("openai-codex/manual-model");
  });
});

it("saves only the explicitly selected Gildata feature for an existing token", async () => {
  const saved = { gildata_token_configured: true, gildata_features: [] };
  apiMock.getLLMSettings.mockResolvedValue(llmSettings());
  apiMock.getDataSourceSettings.mockResolvedValue(saved);
  apiMock.updateDataSourceSettings.mockResolvedValue({ ...saved, gildata_features: ["fin_query"] });
  render(<Settings />);
  const query = await screen.findByRole("checkbox", { name: "Combined financial queries" });
  expect(query).not.toBeChecked();
  fireEvent.click(query);
  fireEvent.click(screen.getByRole("button", { name: /save data source settings/i }));
  await waitFor(() => expect(apiMock.updateDataSourceSettings).toHaveBeenCalledWith(
    expect.objectContaining({ gildata_features: ["fin_query"] }),
  ));
});

it("limits a model's effort choices only at its official service", async () => {
  const provider = {
    ...providers.find((entry) => entry.name === "openrouter")!,
    ...providerCatalog.find((entry) => entry.name === "moonshot")!,
  };
  const settings = llmSettings({
    provider: provider.name, model_name: "kimi-k3.1-pro", base_url: provider.default_base_url,
    providers: [provider],
    effort_rules: { moonshot: { prefixes: ["kimi-k3.1-pro"], hosts: ["api.moonshot.ai"], levels: ["low", "high", "max"] } },
  });
  apiMock.getLLMSettings.mockResolvedValue(settings);
  render(<Settings />);
  const url = await screen.findByDisplayValue(provider.default_base_url);
  expect(effortOptions()).toEqual(["", "low", "high", "max"]);
  fireEvent.change(url, { target: { value: "https://relay.invalid/v1" } });
  expect(effortOptions()).toEqual(["", "none", "low", "medium", "high", "max"]);
});

it("drops the backend's old key before replacing an endpoint through Desktop", async () => {
  vi.clearAllMocks();
  const provider = providers.find(p => p.name === "openrouter")!;
  const settings = llmSettings({
    provider: provider.name, model_name: provider.default_model, api_key_env: provider.api_key_env,
    api_key_required: true, base_url: provider.default_base_url, api_key_configured: true,
  });
  const desktop = { isDesktop: true, setCredential: vi.fn().mockResolvedValue({}), restartBackend: vi.fn() };
  vi.stubGlobal("vibeDesktop", desktop);
  try {
    apiMock.getLLMSettings.mockResolvedValue(settings);
    apiMock.getDataSourceSettings.mockResolvedValue({});
    const base = "https://gateway.invalid/v1";
    apiMock.updateLLMSettings.mockResolvedValue({ ...settings, base_url: base, api_key_configured: false });
    render(<Settings />);
    const address = await screen.findByDisplayValue(provider.default_base_url);
    const form = address.closest("form")!;
    fireEvent.change(address, { target: { value: base } });
    fireEvent.change(form.querySelector('input[type="password"]')!, { target: { value: "synthetic-replacement" } });
    fireEvent.click(form.querySelector('button[type="submit"]')!);
    await waitFor(() => expect(desktop.restartBackend).toHaveBeenCalled());
    expect(apiMock.updateLLMSettings).toHaveBeenCalledWith(expect.objectContaining({
      base_url: base, api_key: undefined, clear_api_key: true,
    }));
    expect(desktop.setCredential).toHaveBeenCalledWith(provider.api_key_env, "synthetic-replacement");
  } finally {
    vi.unstubAllGlobals();
  }
});
