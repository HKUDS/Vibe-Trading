import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18n from "@/i18n";
import { ApiError, request } from "@/lib/api";
import { SetupGuide } from "../SetupGuide";

vi.mock("@/lib/api", async () => ({
  ...await vi.importActual<typeof import("@/lib/api")>("@/lib/api"),
  request: vi.fn(),
}));

const row = (capability: string, state: string, reason_code?: string) => ({
  capability, action: capability, state, reason_code, checked_at: 1,
});
const initial = [
  row("model", "missing", "model_required"),
  row("data", "optional", "optional_credentials_absent"),
  row("broker", "optional", "no_connections"),
  row("notifications", "optional", "no_targets"),
];
const group = (key: string) => within(screen.getByRole("heading", { name: i18n.t(`setup.${key}`) }).parentElement!);

beforeEach(async () => {
  await i18n.changeLanguage("en");
  vi.mocked(request).mockReset().mockResolvedValue({ checks: initial });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("gives first-time users one required next step and keeps optional setup separate", async () => {
  render(<SetupGuide revision={0} />);
  const model = await screen.findByRole("link", { name: /Model Required Not configured Choose a provider and model/ });
  expect(group("nextStep").getByRole("link")).toBe(model);
  expect(model).toHaveAttribute("href", "#model");
  expect(group("optional").getAllByRole("link")).toHaveLength(3);
  expect(screen.getAllByRole("link")).toHaveLength(4);
  expect(screen.queryByRole("heading", { name: i18n.t("setup.attention") })).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: i18n.t("setup.available") })).not.toBeInTheDocument();
});

it("prioritizes the model ahead of other failures regardless of response order", async () => {
  vi.mocked(request).mockResolvedValue({ checks: [
    row("notifications", "incomplete", "target_not_ready"),
    row("broker", "incomplete", "select_account"),
    row("data", "incomplete", "invalid_market_order"),
    row("model", "missing", "credentials_required"),
  ] });
  render(<SetupGuide revision={0} />);
  await screen.findByText("Check provider credentials or sign in");
  expect(group("nextStep").getByRole("link")).toHaveAttribute("href", "#model");
  expect(group("attention").getAllByRole("link")).toHaveLength(3);
  expect(group("attention").getByRole("link", { name: /Select a broker account/ })).toHaveAttribute("href", "/portfolio#connections");
});

it("makes a broken optional configuration the next step while preserving unverified states", async () => {
  vi.mocked(request).mockResolvedValue({ checks: [
    row("model", "configured", "local_configuration"),
    row("data", "incomplete", "invalid_market_order"),
    row("broker", "optional", "no_connections"),
    row("notifications", "configured", "test_required"),
  ] });
  render(<SetupGuide revision={0} />);
  await screen.findByText("Check the data source order");
  expect(group("nextStep").getByRole("link")).toHaveAttribute("href", "#data");
  expect(group("available").getByRole("link", { name: /Model Required Configured, unverified/ })).toHaveAttribute("href", "#model");
  expect(group("available").getByRole("link", { name: /Send a test to each destination/ })).toHaveAttribute("href", "#notifications");
  expect(screen.queryByText("Test accepted")).not.toBeInTheDocument();
});

it("does not turn optional setup or an unverified local configuration into a blocker", async () => {
  vi.mocked(request).mockResolvedValue({ checks: [
    row("model", "configured", "local_configuration"),
    ...initial.slice(1),
  ] });
  render(<SetupGuide revision={0} />);
  await screen.findByText("Configured, unverified");
  expect(screen.queryByRole("heading", { name: i18n.t("setup.nextStep") })).not.toBeInTheDocument();
  expect(group("optional").getAllByRole("link")).toHaveLength(3);
  expect(group("available").getAllByRole("link")).toHaveLength(1);
});

it("moves keyboard focus to local settings while retaining native fragment navigation", async () => {
  const user = userEvent.setup();
  render(<><SetupGuide revision={0} /><section id="model"><select aria-label="Provider"><option>Provider</option></select></section></>);
  const model = await screen.findByRole("link", { name: /Choose a provider and model/ });
  model.focus();
  await user.keyboard("{Enter}");
  expect(document.getElementById("model")).toHaveFocus();
  await user.tab();
  expect(screen.getByRole("combobox", { name: "Provider" })).toHaveFocus();
  expect(model).toHaveAttribute("href", "#model");
});

it("does not move focus when users open a settings link in another tab", async () => {
  render(<><SetupGuide revision={0} /><section id="model" /></>);
  const model = await screen.findByRole("link", { name: /Choose a provider and model/ });
  model.focus();
  fireEvent.click(model, { ctrlKey: true });
  expect(model).toHaveFocus();
  expect(document.getElementById("model")).not.toHaveAttribute("tabindex");
});

it("keeps the checklist visible while refreshing and labels stale results on failure", async () => {
  let rejectRefresh!: (error: Error) => void;
  render(<SetupGuide revision={0} />);
  await screen.findByRole("link", { name: /Choose a provider and model/ });
  vi.mocked(request).mockImplementationOnce(() => new Promise((_, reject) => { rejectRefresh = reject; }));
  const refresh = screen.getByRole("button", { name: "Check again" });
  fireEvent.click(refresh);
  expect(refresh).toBeDisabled();
  expect(screen.getByRole("region", { name: "Setup checklist" })).toHaveAttribute("aria-busy", "true");
  expect(screen.getAllByRole("link")).toHaveLength(4);
  rejectRefresh(new Error("unavailable"));
  expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("setup.refreshError"));
  expect(screen.getAllByRole("link")).toHaveLength(4);
  expect(refresh).toBeEnabled();
  vi.mocked(request).mockResolvedValueOnce({ checks: [row("model", "configured", "local_configuration")] });
  fireEvent.click(refresh);
  await screen.findByText("Configured, unverified");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("offers a working retry after the initial check fails instead of showing completion", async () => {
  vi.mocked(request).mockRejectedValueOnce(new Error("unavailable"));
  render(<SetupGuide revision={0} />);
  expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("setup.loadError"));
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check again" }));
  await screen.findByRole("link", { name: /Choose a provider and model/ });
  expect(request).toHaveBeenCalledTimes(2);
});

it.each([401, 403])("clears previous setup details when local API access is denied (%i)", async status => {
  render(<SetupGuide revision={0} />);
  await screen.findByRole("link", { name: /Choose a provider and model/ });
  vi.mocked(request).mockRejectedValueOnce(new ApiError("Do not render server details", status));
  fireEvent.click(screen.getByRole("button", { name: "Check again" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("agent.authRequired"));
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  expect(screen.queryByText("Do not render server details")).not.toBeInTheDocument();
});

it("rechecks failed checks directly rather than linking a retry instruction to a form", async () => {
  vi.mocked(request).mockResolvedValueOnce({ checks: [row("model", "unavailable", "check_failed"), ...initial.slice(1)] });
  render(<SetupGuide revision={0} />);
  fireEvent.click(await screen.findByRole("button", { name: /Run the check again/ }));
  await screen.findByRole("link", { name: /Choose a provider and model/ });
  expect(request).toHaveBeenCalledTimes(2);
});

it("ignores a stale response when saved settings trigger a newer check", async () => {
  let resolveOld!: (value: unknown) => void;
  vi.mocked(request).mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }));
  const view = render(<SetupGuide revision={0} />);
  const signal = vi.mocked(request).mock.calls[0][1]?.signal;
  vi.mocked(request).mockResolvedValueOnce({ checks: [row("model", "configured", "local_configuration")] });
  view.rerender(<SetupGuide revision={1} />);
  await screen.findByText("Configured, unverified");
  expect(signal?.aborted).toBe(true);
  resolveOld({ checks: initial });
  await waitFor(() => expect(screen.queryByText("Not configured")).not.toBeInTheDocument());
});

it("does not treat an empty response as successful setup", async () => {
  vi.mocked(request).mockResolvedValueOnce({ checks: [] });
  render(<SetupGuide revision={0} />);
  expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("setup.loadError"));
});
