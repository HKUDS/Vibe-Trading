import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ConnectionCenter } from "@/components/portfolio/ConnectionCenter";
import { api, ApiError, type LocalConnection } from "@/lib/api";
import i18n from "@/i18n";

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    api: {
      ...actual.api,
      getConnections: vi.fn(),
      getConnectionAccounts: vi.fn(),
      selectConnectionAccount: vi.fn(),
      saveConnectionEndpoint: vi.fn(),
      checkConnection: vi.fn(),
      saveConnectionCredentials: vi.fn(),
      deleteConnection: vi.fn(),
    },
  };
});

const mocked = api as unknown as {
  getConnections: ReturnType<typeof vi.fn>;
  getConnectionAccounts: ReturnType<typeof vi.fn>;
  selectConnectionAccount: ReturnType<typeof vi.fn>;
  saveConnectionEndpoint: ReturnType<typeof vi.fn>;
  checkConnection: ReturnType<typeof vi.fn>;
  saveConnectionCredentials: ReturnType<typeof vi.fn>;
  deleteConnection: ReturnType<typeof vi.fn>;
};

function robinhood(accountRef: string): LocalConnection {
  return {
    id: "robinhood-live",
    profile_id: "robinhood-live-mcp-readonly",
    label: "Robinhood",
    account_ref: accountRef,
    account_selection_required: true,
    connector: "robinhood",
    environment: "live",
    transport: "remote_mcp",
    readonly: true,
    capabilities: ["account.read", "positions.read"],
    supports_reconnect: true,
    credential_fields: [],
    credential_status: {},
    credentials_configured: false,
    portfolio_compatibility: { level: "experimental", contract_version: 1, asset_scope: "stocks_etfs", note: "" },
  };
}

function checked(connection: LocalConnection, fields: Record<string, unknown> = {}) {
  return { status: "ok", connection_id: connection.id, report: {
    status: "ok", connection_id: connection.id, profile_id: connection.profile_id,
    connector: connection.connector, transport: connection.transport, environment: connection.environment,
    order_access_verified: false, ...fields,
  } };
}

function renderCenter(connection: LocalConnection, onChanged = vi.fn().mockResolvedValue(undefined)) {
  mocked.getConnections.mockResolvedValue({
    status: "ok",
    connections: [connection],
    profiles: [],
    plugin_directory: "/tmp/connectors",
  });
  render(<ConnectionCenter open onClose={() => undefined} onChanged={onChanged} />);
  return onChanged;
}

describe("ConnectionCenter deletion", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocked.deleteConnection.mockReset().mockResolvedValue({ status: "ok" });
  });

  it.each([
    ["en", "Remove this connection from Account holdings and save your changes before deleting it."],
    ["zh-CN", "请先从账户持仓中移除此连接并保存，再删除连接。"],
  ])("localizes an in-use connection error in %s", async (language, message) => {
    try {
      await i18n.changeLanguage(language);
      renderCenter(robinhood(""));
      mocked.deleteConnection.mockRejectedValueOnce(new ApiError("Server fallback message", 400, "connection_in_use"));
      fireEvent.click(await screen.findByRole("button", { name: language === "zh-CN" ? "删除" : "Delete" }));
      fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: i18n.t("portfolio.connections.delete") }));
      expect(await screen.findByRole("alert")).toHaveTextContent(message);
      expect(screen.queryByText("Server fallback message")).not.toBeInTheDocument();
    } finally {
      await act(async () => { await i18n.changeLanguage("en"); });
    }
  });

  it("updates an existing deletion error when the language changes", async () => {
    renderCenter(robinhood(""));
    mocked.deleteConnection.mockRejectedValueOnce(new ApiError("Server fallback message", 400, "connection_in_use"));
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.connections.delete") }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: i18n.t("portfolio.connections.delete") }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Remove this connection from Account holdings");
    try {
      await act(async () => { await i18n.changeLanguage("zh-CN"); });
      await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("请先从账户持仓中移除此连接并保存，再删除连接。"));
      expect(mocked.deleteConnection).toHaveBeenCalledTimes(1);
    } finally {
      await act(async () => { await i18n.changeLanguage("en"); });
    }
  });

  it("starts on cancel and Escape leaves the connection intact", async () => {
    renderCenter(robinhood(""));
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.connections.delete") }));
    expect(mocked.deleteConnection).not.toHaveBeenCalled();
    const dialog = screen.getByRole("alertdialog");
    expect(within(dialog).getByRole("button", { name: i18n.t("layout.cancel") })).toHaveFocus();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(mocked.deleteConnection).not.toHaveBeenCalled();
  });

  it("deletes the connection and refreshes the list", async () => {
    const onChanged = renderCenter(robinhood(""));
    const button = await screen.findByRole("button", { name: i18n.t("portfolio.connections.delete") });
    mocked.getConnections.mockResolvedValue({ status: "ok", connections: [], profiles: [] });
    fireEvent.click(button);
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: i18n.t("portfolio.connections.delete") }));
    await waitFor(() => expect(mocked.deleteConnection).toHaveBeenCalledWith("robinhood-live"));
    expect(await screen.findByText(i18n.t("portfolio.connections.empty"))).toBeInTheDocument();
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
  });

  it("shows deletion errors on the affected card and clears them on retry", async () => {
    mocked.getConnections.mockResolvedValue({ status: "ok", connections: [robinhood(""), ibkr()], profiles: [] });
    render(<ConnectionCenter open onClose={() => undefined} onChanged={vi.fn().mockResolvedValue(undefined)} />);
    const label = await screen.findByText("Robinhood");
    const button = within(label.closest("article")!).getByRole("button", { name: i18n.t("portfolio.connections.delete") });
    mocked.deleteConnection.mockRejectedValueOnce(new Error("remove this connection from the portfolio before deleting it"));
    fireEvent.click(button);
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: i18n.t("portfolio.connections.delete") }));
    const alert = await screen.findByRole("alert");
    const card = alert.closest("article")!;
    expect(within(card).getByText("Robinhood")).toBeInTheDocument();
    expect(alert).toHaveTextContent("remove this connection from the portfolio before deleting it");
    expect(within(screen.getByText("IBKR Paper").closest("article")!).queryByRole("alert")).not.toBeInTheDocument();
    expect(mocked.getConnections).toHaveBeenCalledTimes(1);
    mocked.getConnections.mockResolvedValue({ status: "ok", connections: [ibkr()], profiles: [] });
    fireEvent.click(within(card).getByRole("button", { name: i18n.t("portfolio.connections.delete") }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: i18n.t("portfolio.connections.delete") }));
    await waitFor(() => expect(mocked.deleteConnection).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });
});

describe("ConnectionCenter account selection", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocked.getConnectionAccounts.mockResolvedValue({
      status: "ok",
      connection_id: "robinhood-live",
      account_ref: "",
      accounts: [
        { account_ref: "5QR12345", label: "Main ····2345", is_default: true, agentic_allowed: true, deactivated: false },
        { account_ref: "5QR55555", label: "Old ····5555", is_default: false, agentic_allowed: true, deactivated: true },
      ],
    });
    mocked.selectConnectionAccount.mockResolvedValue({ status: "ok", connection: robinhood("5QR12345") });
  });

  it("warns that an unscoped connection reads nothing", async () => {
    renderCenter(robinhood(""));

    expect(await screen.findByText(i18n.t("portfolio.connections.accountNone"))).toBeInTheDocument();
  });

  it("picks from the broker's list with nothing preselected and saves the choice", async () => {
    const onChanged = renderCenter(robinhood(""));

    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.connections.accountLoad") }));
    const select = await screen.findByLabelText(i18n.t("portfolio.connections.accountPicker"));
    const save = screen.getByRole("button", { name: i18n.t("portfolio.connections.accountSave") });

    expect(select).toHaveValue("");
    expect(save).toBeDisabled();
    const deactivated = within(select).getByRole("option", { name: /Old ····5555/ });
    expect(deactivated).toBeDisabled();

    fireEvent.change(select, { target: { value: "5QR12345" } });
    expect(save).toBeEnabled();
    fireEvent.click(save);

    await waitFor(() => expect(mocked.selectConnectionAccount).toHaveBeenCalledWith("robinhood-live", "5QR12345"));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it("shows the selected account by its last four digits", async () => {
    renderCenter(robinhood("5QR12345"));

    expect(
      await screen.findByText(i18n.t("portfolio.connections.accountCurrent", { last4: "2345" })),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: i18n.t("portfolio.connections.accountChange") })).toBeInTheDocument();
  });

  it("reports an account list the broker could not return", async () => {
    mocked.getConnectionAccounts.mockRejectedValue(new Error("token expired"));
    renderCenter(robinhood(""));

    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.connections.accountLoad") }));

    expect(await screen.findByRole("alert")).toHaveTextContent("token expired");
    expect(mocked.selectConnectionAccount).not.toHaveBeenCalled();
  });

  it("invalidates prior authorization feedback after selecting a different account", async () => {
    let finishAccounts!: (value: unknown) => void;
    mocked.getConnectionAccounts.mockImplementation(() => new Promise((resolve) => { finishAccounts = resolve; }));
    mocked.checkConnection.mockResolvedValue(checked(robinhood(""), { oauth_token_present: true, configured: true }));
    const onChanged = renderCenter(robinhood(""));
    const test = await screen.findByRole("button", { name: i18n.t("portfolio.connections.test") });
    fireEvent.click(test);
    expect(await screen.findByRole("status")).toHaveTextContent("Robinhood");
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.accountLoad") }));
    expect(test).toBeDisabled();
    finishAccounts({ accounts: [{ account_ref: "5QR12345", label: "Main", deactivated: false }] });
    const select = await screen.findByLabelText(i18n.t("portfolio.connections.accountPicker"));
    fireEvent.change(select, { target: { value: "5QR12345" } });
    mocked.getConnections.mockResolvedValue({ status: "ok", connections: [robinhood("5QR12345")], profiles: [] });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.accountSave") }));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(screen.queryByRole("status")).toBeNull();
  });
});

function ibkr(): LocalConnection {
  return {
    ...robinhood(""),
    id: "ibkr-paper",
    profile_id: "ibkr-paper-local",
    label: "IBKR Paper",
    connector: "ibkr",
    environment: "paper",
    transport: "local_tws",
    account_selection_required: false,
    effective_endpoint: { host: "127.0.0.1", port: 7497 },
  };
}

describe("ConnectionCenter IBKR address", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocked.saveConnectionEndpoint.mockResolvedValue({ status: "ok" });
    mocked.checkConnection.mockResolvedValue(checked(ibkr()));
  });

  it("localizes gateway field labels", async () => {
    try {
      await i18n.changeLanguage("zh-CN");
      renderCenter(ibkr());
      expect(await screen.findByLabelText("主机")).toHaveValue("127.0.0.1");
      expect(screen.getByLabelText("端口")).toHaveValue("7497");
    } finally {
      await i18n.changeLanguage("en");
    }
  });

  it("saves the edited address before testing, without a separate save button", async () => {
    const connection = ibkr();
    const onChanged = renderCenter(connection);
    expect(await screen.findByLabelText("Host")).toHaveValue("127.0.0.1");
    expect(screen.getByLabelText("Port")).toHaveValue("7497");
    expect(screen.queryByRole("button", { name: /Save address|保存地址/ })).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Host"), { target: { value: "host.docker.internal" } });
    fireEvent.change(screen.getByLabelText("Port"), { target: { value: "4002" } });
    expect(mocked.saveConnectionEndpoint).not.toHaveBeenCalled();
    mocked.getConnections.mockResolvedValue({ status: "ok", connections: [{ ...connection, effective_endpoint: { host: "host.docker.internal", port: 4002 } }], profiles: [] });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.test") }));

    await waitFor(() => expect(mocked.saveConnectionEndpoint).toHaveBeenCalledWith("ibkr-paper", { host: "host.docker.internal", port: 4002 }));
    await waitFor(() => expect(mocked.checkConnection).toHaveBeenCalledWith("ibkr-paper"));
    expect(mocked.saveConnectionEndpoint.mock.invocationCallOrder[0]).toBeLessThan(mocked.checkConnection.mock.invocationCallOrder[0]);
    expect(onChanged).toHaveBeenCalled();
    expect(await screen.findByRole("status")).toHaveTextContent(i18n.t("portfolio.connections.testOk", { label: "IBKR Paper" }));
  });

  it.each(["", "0", "65536", "1.5"])("disables testing invalid port %s", async (port) => {
    renderCenter(ibkr());
    fireEvent.change(await screen.findByLabelText("Port"), { target: { value: port } });
    expect(screen.getByLabelText("Port")).toHaveValue(port);
    expect(screen.getByRole("button", { name: i18n.t("portfolio.connections.test") })).toBeDisabled();
    expect(mocked.checkConnection).not.toHaveBeenCalled();
  });

  it("keeps the draft and skips testing when saving fails", async () => {
    mocked.saveConnectionEndpoint.mockRejectedValue(new Error("address rejected"));
    await act(async () => { renderCenter(ibkr()); });
    fireEvent.change(await screen.findByLabelText("Host"), { target: { value: "gateway.local" } });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.test") }));
    expect(await screen.findByRole("alert")).toHaveTextContent("address rejected");
    expect(screen.getByLabelText("Host")).toHaveValue("gateway.local");
    expect(mocked.checkConnection).not.toHaveBeenCalled();
  });

  it("waits for persistence before testing and prevents duplicate clicks", async () => {
    let finishSave!: () => void;
    mocked.saveConnectionEndpoint.mockImplementation(() => new Promise<void>((resolve) => { finishSave = resolve; }));
    renderCenter(ibkr());
    const test = await screen.findByRole("button", { name: i18n.t("portfolio.connections.test") });
    fireEvent.click(test);
    expect(test).toBeDisabled();
    fireEvent.click(test);
    expect(mocked.saveConnectionEndpoint).toHaveBeenCalledTimes(1);
    expect(mocked.checkConnection).not.toHaveBeenCalled();
    finishSave();
    await waitFor(() => expect(mocked.checkConnection).toHaveBeenCalledTimes(1));
  });

  it("keeps the saved address when the subsequent connection test fails", async () => {
    const connection = ibkr();
    renderCenter(connection);
    fireEvent.change(await screen.findByLabelText("Port"), { target: { value: "4002" } });
    mocked.getConnections.mockResolvedValue({ status: "ok", connections: [{ ...connection, effective_endpoint: { host: "127.0.0.1", port: 4002 } }], profiles: [] });
    mocked.checkConnection.mockResolvedValue({ status: "ok", report: { status: "error", error_code: "network_unreachable", error: "gateway unavailable" } });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.test") }));
    expect(await screen.findByRole("status")).toHaveTextContent(i18n.t("runtime.diagnosticNetworkUnreachable"));
    expect(mocked.saveConnectionEndpoint).toHaveBeenCalledWith("ibkr-paper", { host: "127.0.0.1", port: 4002 });
    expect(screen.getByLabelText("Port")).toHaveValue("4002");
  });

  it("distinguishes missing credentials from a missing SDK", async () => {
    renderCenter({ ...ibkr(), transport: "broker_sdk", connector: "zerodha" });
    mocked.checkConnection.mockResolvedValue({
      status: "ok", report: { status: "error", error_code: "credentials_missing", sdk_installed: true },
    });
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.connections.test") }));
    expect(await screen.findByRole("status")).toHaveTextContent(i18n.t("runtime.diagnosticCredentialsMissing"));
  });

  it("tests remote MCP connections without saving a socket address", async () => {
    renderCenter({ ...ibkr(), transport: "remote_mcp" });
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.connections.test") }));
    await waitFor(() => expect(mocked.checkConnection).toHaveBeenCalledWith("ibkr-paper"));
    expect(screen.queryByLabelText("Host")).not.toBeInTheDocument();
    expect(mocked.saveConnectionEndpoint).not.toHaveBeenCalled();
  });
});

describe("Futu socket configuration", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocked.saveConnectionEndpoint.mockResolvedValue({ status: "ok" });
    mocked.checkConnection.mockResolvedValue(checked(ibkr()));
  });

  it.each(["ibkr", "futu"])("selects a %s account exactly and clears choices when the gateway changes", async (broker) => {
    const ref = broker === "ibkr" ? "DU10993" : "9007199254740993";
    const connection: LocalConnection = broker === "ibkr" ? ibkr() : {
      ...ibkr(), id: "futu-paper", connector: "futu", profile_id: "futu-paper-sdk",
      label: "Futu", transport: "broker_sdk", effective_endpoint: { host: "127.0.0.1", port: 11111 },
    };
    mocked.getConnectionAccounts.mockResolvedValue({
      status: "ok", connection_id: connection.id, account_ref: "",
      accounts: [{ account_ref: ref, label: "SIMULATE · …0993", is_default: false,
        agentic_allowed: false, deactivated: false }],
    });
    mocked.selectConnectionAccount.mockResolvedValue({ status: "ok", connection: { ...connection, account_ref: ref } });
    renderCenter(connection);
    const load = i18n.t("portfolio.connections.accountLoad");
    fireEvent.click(await screen.findByRole("button", { name: load }));
    const select = await screen.findByLabelText(i18n.t("portfolio.connections.accountPicker"));
    expect(select).toHaveValue("");
    fireEvent.change(select, { target: { value: ref } });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.accountSave") }));
    await waitFor(() => expect(mocked.selectConnectionAccount).toHaveBeenCalledWith(connection.id, ref));
    await screen.findByText(i18n.t("portfolio.connections.accountSaved"));
    fireEvent.change(screen.getByLabelText("Host"), { target: { value: "new.local" } });
    expect(screen.queryByRole("button", { name: load })).not.toBeInTheDocument();
  });

  it.each(["paper", "live"] as const)("shows original Futu %s defaults and saves before testing", async (environment) => {
    const connection: LocalConnection = {
      ...ibkr(), id: `futu-${environment}`, connector: "futu", environment,
      profile_id: environment === "paper" ? "futu-paper-sdk" : "futu-live-sdk-readonly",
      label: "Futu", transport: "broker_sdk", effective_endpoint: { host: "127.0.0.1", port: 11111 },
    };
    renderCenter(connection);
    expect(await screen.findByLabelText("Host")).toHaveValue("127.0.0.1");
    const port = screen.getByRole("textbox", { name: "Port" });
    expect(port).toHaveValue("11111");
    expect(port).toHaveAttribute("inputmode", "numeric");
    expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
    fireEvent.wheel(port, { deltaY: -100 });
    expect(port).toHaveValue("11111");
    fireEvent.change(screen.getByLabelText("Host"), { target: { value: "host.docker.internal" } });
    fireEvent.change(port, { target: { value: "11112" } });
    mocked.getConnections.mockResolvedValue({ status: "ok", connections: [{ ...connection, effective_endpoint: { host: "host.docker.internal", port: 11112 } }], profiles: [] });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.test") }));
    await waitFor(() => expect(mocked.checkConnection).toHaveBeenCalledWith(connection.id));
    expect(mocked.saveConnectionEndpoint).toHaveBeenCalledWith(connection.id, { host: "host.docker.internal", port: 11112 });
    expect(mocked.saveConnectionEndpoint.mock.invocationCallOrder[0]).toBeLessThan(mocked.checkConnection.mock.invocationCallOrder[0]);
  });
});

describe("connection check evidence", () => {
  const saved = { ...robinhood(""), transport: "broker_sdk" as const, connector: "zerodha",
    id: "local", profile_id: "zerodha-paper-sdk", label: "Local", environment: "paper" as const };

  it.each([
    ["setup_checked", "runtime.setupChecked"],
    ["account_checked", "runtime.accountChecked"],
    ["positions_checked", "runtime.positionsChecked"],
    ["sandbox_positions_checked", "runtime.sandboxPositionsChecked"],
    ["connected", "runtime.connectedReadOnly"],
  ] as const)("labels the scope of %s without implying order access", async (connection_state, key) => {
    mocked.checkConnection.mockResolvedValue(checked(saved, { connection_state, paper_reads_unverified: true }));
    renderCenter(saved);
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.connections.test") }));
    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent(i18n.t(key));
    expect(status).toHaveTextContent(i18n.t("runtime.unverifiedPaperReads"));
  });

  it("does not retain a check after a settings conflict", async () => {
    mocked.checkConnection.mockRejectedValue(new ApiError("sensitive error", 409));
    renderCenter(saved);
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.connections.test") }));
    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent(i18n.t("portfolio.connections.checkChanged"));
    expect(status).not.toHaveTextContent("sensitive error");
  });

  it.each([
    { connection_id: "elsewhere" }, { profile_id: "another" }, { environment: "live" },
    { connector: "other" }, { transport: "remote_mcp" }, { order_access_verified: true },
    { error_code: "unexpected_error" }, { check_scope: "override" },
  ])("rejects mismatched check evidence %j", async (fields) => {
    mocked.checkConnection.mockResolvedValue(checked(saved, { connection_state: "account_checked", ...fields }));
    renderCenter(saved);
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.connections.test") }));
    const status = await screen.findByRole("status");
    expect(status).not.toHaveTextContent(i18n.t("runtime.accountChecked"));
    expect(status).toHaveClass("text-danger");
  });

  it.each([true, false])("invalidates a prior account check after a failed save, reload=%s", async (reload) => {
    const connection = { ...saved, account_selection_required: false, credentials_configured: true, credential_status: { api_key: true },
      credential_fields: [{ name: "api_key", label: "API Key", required: true, secret: true }] };
    mocked.checkConnection.mockResolvedValue(checked(saved, { connection_state: "account_checked" }));
    mocked.saveConnectionCredentials.mockRejectedValue(new Error("private backend detail"));
    const changed = renderCenter(connection);
    fireEvent.click(await screen.findByRole("button", { name: i18n.t("portfolio.connections.test") }));
    expect(await screen.findByRole("status")).toHaveTextContent(i18n.t("runtime.accountChecked"));
    if (reload) {
      mocked.getConnections.mockResolvedValueOnce({ status: "ok", profiles: [], connections: [
        { ...connection, credentials_configured: false, credential_status: { api_key: false } },
      ] });
    } else {
      mocked.getConnections.mockRejectedValueOnce(new Error("reload failed"));
    }
    const key = screen.getByLabelText(/API Key/);
    fireEvent.change(key, { target: { value: "replacement" } });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.saveVault") }));
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(i18n.t("portfolio.connections.vaultUnconfirmed"))).toBeVisible();
    expect(screen.queryByText("private backend detail")).toBeNull();
    if (reload) expect(key).toHaveValue("");
    expect(screen.queryByText(i18n.t("portfolio.connections.configured"))).toBeNull();
    expect(screen.queryByText(i18n.t("portfolio.connections.credentialSaved"))).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("does not test saved credentials while replacement fields are pending", async () => {
    const connection = { ...saved, account_selection_required: false, credentials_configured: true, credential_status: { api_key: true },
      credential_fields: [{ name: "api_key", label: "API Key", required: true, secret: true }] };
    mocked.checkConnection.mockClear().mockResolvedValue(checked(connection, { connection_state: "account_checked" }));
    mocked.saveConnectionCredentials.mockResolvedValue({ status: "ok" });
    const changed = renderCenter(connection);
    const test = await screen.findByRole("button", { name: i18n.t("portfolio.connections.test") });
    fireEvent.click(test);
    await screen.findByRole("status");
    const key = screen.getByLabelText(/API Key/);
    fireEvent.change(key, { target: { value: "replacement" } });
    expect(screen.queryByRole("status")).toBeNull();
    expect(test).toBeDisabled();
    expect(screen.queryByText(i18n.t("portfolio.connections.credentialSaved"))).toBeNull();
    expect(screen.getByText(i18n.t("portfolio.connections.saveBeforeTest"))).toBeVisible();
    fireEvent.click(test);
    expect(mocked.checkConnection).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: i18n.t("portfolio.connections.saveVault") }));
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(key).toHaveValue("");
    expect(test).toBeEnabled();
    expect(screen.queryByRole("status")).toBeNull();
  });
});
