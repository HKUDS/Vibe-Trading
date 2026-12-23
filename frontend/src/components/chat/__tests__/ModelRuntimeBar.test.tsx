import { MemoryRouter } from "react-router";
import { fireEvent, render as renderView, screen, waitFor } from "@testing-library/react";
import { ModelRuntimeBar } from "../ModelRuntimeBar";
import type { LLMReadiness, LLMSettings } from "@/lib/api";

const render = (view: React.ReactElement) => renderView(view, { wrapper: MemoryRouter });

const settings: LLMSettings = {
  provider: "deepseek",
  model_name: "deepseek-v4-flash",
  base_url: "https://api.deepseek.com",
  api_key_configured: true,
  api_key_required: true,
  temperature: 0,
  timeout_seconds: 120,
  max_retries: 2,
  reasoning_effort: "high",
  sse_timeout_seconds: 90,
  env_path: "agent/.env",
  providers: [{
    name: "deepseek",
    label: "DeepSeek",
    base_url_env: "LANGCHAIN_BASE_URL",
    default_model: "deepseek-chat",
    default_base_url: "https://api.deepseek.com",
    api_key_required: true,
  }],
};

const ready: LLMReadiness = { ready: true, provider: "deepseek", model: "deepseek-chat", source: "saved_settings", reason: null };

function openModel() {
  fireEvent.click(screen.getByRole("button", { name: /^Change model/ }));
}

describe("ModelRuntimeBar", () => {
  it("keeps a failed preflight visible and explains the effective selection in the popover", () => {
    render(<ModelRuntimeBar settings={settings} runtimeProvider="old-provider" runtimeModel="old-model"
      readiness={{ ready: false, provider: "moonshot", model: "kimi", source: "process_environment", reason: "missing_key" }} />);
    const trigger = screen.getByRole("button", { name: "Model not ready" });
    expect(trigger).toBeVisible();
    expect(trigger).toHaveAttribute("title", "No API key for moonshot");
    expect(trigger).toHaveAccessibleDescription("No API key for moonshot");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("kimi")).not.toBeInTheDocument();
    fireEvent.click(trigger);
    expect(screen.getByText("moonshot")).toBeVisible();
    expect(screen.getByText("kimi")).toBeVisible();
    expect(screen.getByText("No API key for moonshot")).toBeVisible();
    expect(screen.getByRole("link", { name: "LLM Settings" })).toHaveAttribute("href", "/settings#llm");
    fireEvent.keyDown(trigger, { key: "Escape" });
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("preserves a missing runtime model even when saved settings name one", () => {
    render(<ModelRuntimeBar settings={settings} readiness={{...ready, ready: false, model: "", reason: "missing_model"}} />);
    fireEvent.click(screen.getByRole("button", {name: "Model not ready"}));
    expect(screen.getByText("No model selected for deepseek")).toBeVisible();
    expect(screen.queryByText(settings.model_name)).not.toBeInTheDocument();
  });

  it("shows provider, provider-reported model and configured reasoning effort", () => {
    render(
      <ModelRuntimeBar readiness={ready}
        settings={settings}
        runtimeProvider="deepseek"
        runtimeModel="deepseek-v4-flash-202607"
      />,
    );
    openModel();

    expect(screen.getByText("DeepSeek")).toBeInTheDocument();
    expect(screen.getByText("deepseek-v4-flash-202607")).toBeInTheDocument();
    expect(screen.getByText(/Reasoning Effort: High/)).toBeInTheDocument();
  });

  it("distinguishes explicit no-reasoning from the provider default", () => {
    render(
      <ModelRuntimeBar readiness={ready}
        settings={{ ...settings, reasoning_effort: "none" }}
      />,
    );
    openModel();

    expect(screen.getByText(/Reasoning Effort: None \(explicit\)/)).toBeInTheDocument();
  });

  it("labels the claude-cli xhigh level instead of falling back to the default", () => {
    render(
      <ModelRuntimeBar readiness={ready}
        settings={settings}
        runtimeProvider="claude-cli"
        runtimeModel="claude-opus-5-5"
        runtimeReasoningEffort="xhigh"
      />,
    );
    openModel();

    expect(screen.getByText(/Reasoning Effort: Extra high/)).toBeInTheDocument();
  });

  it("shows the persisted historical reasoning effort instead of current settings", () => {
    render(
      <ModelRuntimeBar readiness={ready}
        settings={{ ...settings, reasoning_effort: "low" }}
        runtimeProvider="deepseek"
        runtimeModel="deepseek-v4-flash-202607"
        runtimeReasoningEffort="high"
      />,
    );
    openModel();

    expect(screen.getByText(/Reasoning Effort: High/)).toBeInTheDocument();
    expect(screen.queryByText(/Reasoning Effort: Low/)).not.toBeInTheDocument();
  });

  it("changes provider, model and effort and can restore the inherited selection", async () => {
    const change = vi.fn(), clear = vi.fn();
    render(<ModelRuntimeBar readiness={ready} settings={{...settings, providers: [
      {...settings.providers[0], model_options: ["deepseek-chat"], reasoning_efforts: ["low", "high"]},
      {...settings.providers[0], name: "example", label: "Example", default_model: "alternate"},
    ]}} sessionModel={{ session_id: "s", source: "session", provider: "deepseek", model: "session-model", reasoning_effort: "high",
      error: null, turn_running: false, applies_from: "next_turn" }} onSelectionChange={change} onClearSelection={clear} />);
    openModel();
    expect(screen.getByRole("radio", { name: /session-model/ })).toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: /alternate/ }));
    expect(change).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(change).toHaveBeenLastCalledWith({provider: "example", model: "alternate", reasoning_effort: ""});
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    openModel();
    fireEvent.click(screen.getByRole("radio", { name: /deepseek-chat/ }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(change).toHaveBeenLastCalledWith({provider: "deepseek", model: "deepseek-chat", reasoning_effort: "high"});
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    openModel();
    fireEvent.change(screen.getByLabelText("Reasoning Effort"), {target: {value: "low"}});
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(change).toHaveBeenLastCalledWith({provider: "deepseek", model: "session-model", reasoning_effort: "low"});
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    openModel();
    fireEvent.click(screen.getByRole("button", {name: "Use inherited model"}));
    expect(clear).toHaveBeenCalledOnce();
  });
});

it("keeps a typed model selectable and offers the same effort levels as Settings", () => {
  const current = {
    ...settings, provider: "moonshot", model_name: "kimi-k3.1-pro", base_url: "https://api.moonshot.ai/v1",
    providers: [{ ...settings.providers[0], name: "moonshot", label: "Moonshot", default_model: "kimi-k2.6",
      reasoning_efforts: ["none", "low", "medium", "high", "max"] }],
    effort_rules: { moonshot: { prefixes: ["kimi-k3.1-pro"], hosts: ["api.moonshot.ai"], levels: ["low", "high", "max"] } },
  };
  render(<ModelRuntimeBar settings={current} readiness={{...ready, provider: current.provider, model: current.model_name}} onSelectionChange={vi.fn()} />);
  openModel();
  const model = screen.getByRole("radio", {name: /kimi-k3.1-pro/});
  const effort = screen.getByLabelText<HTMLSelectElement>("Reasoning Effort");
  expect(model).toBeChecked();
  expect(Array.from(effort.options, option => option.value)).toEqual(["", "low", "high", "max"]);
});

it("keeps the draft unchanged on dismissal and a failed model check", async () => {
  const change = vi.fn().mockResolvedValue({...ready, ready:false, reason:"missing_key"});
  render(<ModelRuntimeBar compact readiness={ready} settings={settings} onSelectionChange={change} />);
  openModel();
  const search = screen.getByRole("searchbox");
  fireEvent.change(search, {target: {value: "nothing-matches"}});
  expect(screen.getByText("No matching models")).toBeVisible();
  fireEvent.change(search, {target: {value: "DEEPSEEK"}});
  fireEvent.click(screen.getByRole("radio", {name:/deepseek-v4-flash/}));
  fireEvent.keyDown(search, {key:"Escape"});
  expect(change).not.toHaveBeenCalled();
  openModel();
  expect(screen.getByRole("radio", {name:/deepseek-chat/})).toBeChecked();
  fireEvent.click(screen.getByRole("radio", {name:/deepseek-v4-flash/}));
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("No API key for DeepSeek");
  expect(screen.getByRole("dialog")).toBeVisible();
});

it("does not announce a failed model while checking the selection", () => {
  render(<ModelRuntimeBar compact checking settings={null}/>);
  expect(screen.queryByText("Model not ready")).toBeNull();
  expect(screen.getByRole("button")).toHaveAccessibleName("Loading…");
});
