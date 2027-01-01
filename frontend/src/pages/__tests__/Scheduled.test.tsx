import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Scheduled } from "@/pages/Scheduled";
import { ApiError, api, type ScheduledRun, type VerdictRecord } from "@/lib/api";

const getTargets = vi.hoisted(() => vi.fn());

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    request: async (path: string) => {
      if (path.startsWith("/api/notifications?")) return getTargets();
      if (path.startsWith("/api/inbox?")) return { total: 0, worker: false, items: [], rules: [], counts: {} };
      if (path.startsWith("/api/automations")) return { total: 0, tasks: [], research: {} };
      throw new Error("Unexpected endpoint " + path);
    },
    api: {
      ...actual.api,
      listScheduledRuns: vi.fn(),
      createScheduledRun: vi.fn(),
      updateScheduledRun: vi.fn(),
      deleteScheduledRun: vi.fn(),
      getChannelStatus: vi.fn(),
      getChannelsConfig: vi.fn(),
      listProjects: vi.fn(),
    },
  };
});

const mocked = api as unknown as {
  listScheduledRuns: ReturnType<typeof vi.fn>;
  createScheduledRun: ReturnType<typeof vi.fn>;
  updateScheduledRun: ReturnType<typeof vi.fn>;
  deleteScheduledRun: ReturnType<typeof vi.fn>;
  getChannelStatus: ReturnType<typeof vi.fn>;
  getChannelsConfig: ReturnType<typeof vi.fn>;
  listProjects: ReturnType<typeof vi.fn>;
};

function run(overrides: Partial<ScheduledRun> = {}): ScheduledRun {
  return {
    id: "auckland-scan",
    revision: "reviewed",
    prompt: "pre-open scan of NZX names",
    title: "",
    source_type: "prompt",
    playbook_slug: null,
    end_at: null,
    schedule: "30 23 * * 1-5",
    next_run_at: 1_790_000_000_000,
    status: "pending",
    created_at: 1_780_000_000_000,
    last_run_at: null,
    consecutive_failures: 0,
    last_error: null,
    failure_kind: null,
    config: {},
    timezone: "Pacific/Auckland",
    delivery_channel: null,
    delivery_target: null,
    delivery_target_ref: null,
    delivery_target_label: null,
    delivery_format: null,
    delivery_status: "none",
    delivery_error: null,
    delivery_updated_at: null,
    delivery_attempts: 0,
    delivery_provider_message_id: null,
    last_verdict: null,
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  getTargets.mockResolvedValue({ targets: [] });
  mocked.listScheduledRuns.mockResolvedValue([]);
  mocked.listProjects.mockResolvedValue({ projects: [] });
  mocked.getChannelsConfig.mockResolvedValue({
    channels: { email: { pdf_password_configured: true } },
  });
  mocked.getChannelStatus.mockResolvedValue({
    running: true,
    inbound_queue: 0,
    outbound_queue: 0,
    session_count: 0,
    channels: {
      email: {
        name: "email",
        display_name: "Email",
        configured: true,
        enabled: true,
        available: true,
        loaded: true,
        running: true,
        delivery_target_label: "Recipient email address",
        delivery_target_kind: "email_address",
        delivery_target_placeholder: "name@example.com",
        delivery_target_input_type: "email",
      },
      telegram: {
        name: "telegram",
        display_name: "Telegram",
        configured: true,
        enabled: true,
        available: true,
        loaded: true,
        running: true,
        delivery_target_label: "Telegram chat",
        delivery_target_kind: "chat",
        delivery_target_placeholder: "Chat, group, or user ID",
        delivery_target_input_type: "text",
        delivery_target_suggestions: [
          { kind: "private_chat", target: "1381234567" },
          { kind: "private_chat", target: "123456" },
        ],
      },
      discord: {
        name: "discord",
        display_name: "Discord",
        configured: true,
        enabled: false,
        available: true,
        loaded: false,
        running: false,
      },
    },
  });
});

describe("Scheduled page", () => {
  it("focuses the exact scheduled job linked from a notification", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run({ id: "another" }), run()]);
    render(<MemoryRouter initialEntries={["/scheduled?job=auckland-scan&created=1780000000000"]}><Scheduled /></MemoryRouter>);
    const rows = await screen.findAllByRole("listitem");
    expect(rows[1]).toHaveFocus();
    expect(rows[0]).not.toHaveAttribute("tabindex");
  });

  it("does not select a recreated job with the same id", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run()]);
    render(<MemoryRouter initialEntries={["/scheduled?job=auckland-scan&created=123"]}><Scheduled /></MemoryRouter>);
    expect(await screen.findByText("Result unavailable")).toBeVisible();
    expect(screen.getByRole("listitem")).not.toHaveAttribute("tabindex");
  });

  it("does not announce another run for a cancelled job", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run({ status: "cancelled", paused: false })]);
    render(<Scheduled />, { wrapper: MemoryRouter });
    expect(await screen.findByText("No further runs")).toBeVisible();
  });

  it("renders the stored local cadence and timezone without UTC conversion", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run()]);
    render(<Scheduled />, { wrapper: MemoryRouter });

    expect(await screen.findByText("Mon–Fri at 23:30")).toBeInTheDocument();
    const row = screen.getByRole("listitem");
    expect(within(row).getByText("Pacific/Auckland")).toBeInTheDocument();
    expect(within(row).getByText("pre-open scan of NZX names")).toBeInTheDocument();
  });

  it("shows legacy timezone-less jobs as UTC", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run({ timezone: null, schedule: "0 9 * * *" })]);
    render(<Scheduled />, { wrapper: MemoryRouter });

    expect(await screen.findByText("Daily at 09:00")).toBeInTheDocument();
    expect(within(screen.getByRole("listitem")).getByText("UTC")).toBeInTheDocument();
  });

  it("keeps the draft and its review across views without starting any run", async () => {
    mocked.createScheduledRun.mockResolvedValue(run());
    render(
      <MemoryRouter initialEntries={["/scheduled?project=prj_test&review=note_abcdef012345_r2"]}>
        <Scheduled />
      </MemoryRouter>,
    );
    const prompt = await screen.findByLabelText("Research prompt");
    expect((prompt as HTMLTextAreaElement).value).not.toContain("note_");
    fireEvent.change(prompt, { target: { value: "Check latest margins" } });
    fireEvent.click(screen.getByRole("link", { name: "Task inbox" }));
    expect(prompt).not.toBeVisible();
    fireEvent.click(screen.getByRole("link", { name: "Scheduled runs" }));
    expect(prompt).toBeVisible();
    expect(prompt).toHaveValue("Check latest margins");
    expect(mocked.createScheduledRun).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Schedule run" }));
    await waitFor(() =>
      expect(mocked.createScheduledRun).toHaveBeenCalledWith(
        expect.objectContaining({
          project_id: "prj_test",
          prompt:
            "review:note_abcdef012345_r2\nCheck latest margins\nWhen citing a saved financial revision, use facts:note_ID_rN.",
        }),
      ),
    );
  });

  it("sends the exact watch binding with no editable control code", async () => {
    mocked.createScheduledRun.mockResolvedValue(run());
    render(
      <MemoryRouter initialEntries={["/scheduled?project=prj_test&watch=note_abcdef012345_r3"]}>
        <Scheduled />
      </MemoryRouter>,
    );
    await screen.findByText(/No scheduled runs yet/);
    expect(screen.getByLabelText("Research prompt")).not.toBeVisible();
    expect(screen.queryByText(/note_abcdef/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Schedule run" }));
    await waitFor(() =>
      expect(mocked.createScheduledRun).toHaveBeenCalledWith(
        expect.objectContaining({
          project_id: "prj_test",
          prompt: "watch:note_abcdef012345_r3",
        }),
      ),
    );
  });

  it("creates a job from the wall-clock composer", async () => {
    mocked.createScheduledRun.mockResolvedValue(run());
    render(<Scheduled />, { wrapper: MemoryRouter });
    await screen.findByText(/No scheduled runs yet/);

    fireEvent.change(screen.getByLabelText("Research prompt"), {
      target: { value: "scan the pre-open movers" },
    });
    fireEvent.change(screen.getByLabelText("Local time"), { target: { value: "23:30" } });
    fireEvent.submit(screen.getByRole("button", { name: /Schedule run/ }));

    await waitFor(() =>
      expect(mocked.createScheduledRun).toHaveBeenCalledWith(
        expect.objectContaining({
          prompt: "scan the pre-open movers",
          schedule: "30 23 * * 1-5",
          timezone: expect.any(String),
        }),
      ),
    );
  });

  it("offers PDF protection only for PDF email delivery and sends the boolean choice", async () => {
    mocked.createScheduledRun.mockResolvedValue(run({
      delivery_channel: "email",
      delivery_format: "pdf",
      protect_pdf: true,
    }));
    render(<Scheduled />, { wrapper: MemoryRouter });
    await screen.findByText(/No scheduled runs yet/);
    fireEvent.change(screen.getByLabelText("Research prompt"), {
      target: { value: "send a protected report" },
    });
    fireEvent.change(screen.getByLabelText("Delivery channel"), { target: { value: "email" } });
    fireEvent.change(screen.getByLabelText("Recipient email address"), {
      target: { value: "reader@example.test" },
    });
    expect(screen.queryByLabelText("Protect PDF with password")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Email report format"), { target: { value: "pdf" } });
    const protect = await screen.findByLabelText("Protect PDF with password");
    fireEvent.click(protect);
    fireEvent.submit(screen.getByRole("button", { name: /Schedule run/ }));

    await waitFor(() => expect(mocked.createScheduledRun).toHaveBeenCalledWith(
      expect.objectContaining({ delivery_format: "pdf", protect_pdf: true }),
    ));
  });

  it("keeps PDF protection unavailable until the Email secret is configured", async () => {
    mocked.getChannelsConfig.mockResolvedValue({
      channels: { email: { pdf_password_configured: false } },
    });
    render(<Scheduled />, { wrapper: MemoryRouter });
    await screen.findByText(/No scheduled runs yet/);
    fireEvent.change(screen.getByLabelText("Research prompt"), {
      target: { value: "send a report" },
    });
    fireEvent.change(screen.getByLabelText("Delivery channel"), { target: { value: "email" } });
    fireEvent.change(screen.getByLabelText("Recipient email address"), {
      target: { value: "reader@example.test" },
    });
    fireEvent.change(screen.getByLabelText("Email report format"), { target: { value: "pdf" } });

    expect(await screen.findByLabelText("Protect PDF with password")).toBeDisabled();
    expect(screen.getByText(/No PDF password is configured/)).toBeInTheDocument();
  });


  it("edits prompt, wall-clock schedule, and delivery without recreating the job", async () => {
    mocked.listScheduledRuns.mockResolvedValue([
      run({
        prompt: "old briefing",
        schedule: "20 10 * * 1-5",
        timezone: "America/Buenos_Aires",
        delivery_channel: "email",
        delivery_target: "old@example.com",
      }),
    ]);
    mocked.updateScheduledRun.mockResolvedValue(run());
    render(<Scheduled />, { wrapper: MemoryRouter });

    fireEvent.click(await screen.findByRole("button", { name: /Edit scheduled run/ }));
    expect(screen.getByLabelText("Research prompt")).toHaveValue("old briefing");
    expect(screen.getByLabelText("Local time")).toHaveValue("10:20");
    expect(screen.getByLabelText("Delivery channel")).toHaveValue("email");
    expect(await screen.findByLabelText("Recipient email address")).toHaveValue("old@example.com");

    fireEvent.change(screen.getByLabelText("Research prompt"), {
      target: { value: "updated briefing" },
    });
    fireEvent.change(screen.getByLabelText("Local time"), { target: { value: "10:35" } });
    fireEvent.change(screen.getByLabelText("Recipient email address"), {
      target: { value: "new@example.com" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() =>
      expect(mocked.updateScheduledRun).toHaveBeenCalledWith(
        "auckland-scan",
        expect.objectContaining({
          prompt: "updated briefing",
          schedule: "35 10 * * 1-5",
          timezone: "America/Buenos_Aires",
          delivery_channel: "email",
          delivery_target: "new@example.com",
        }),
        "reviewed",
      ),
    );
    expect(mocked.createScheduledRun).not.toHaveBeenCalled();
  });

  it("lists only enabled configured channels and adapts the destination field", async () => {
    render(<Scheduled />, { wrapper: MemoryRouter });
    await screen.findByText(/No scheduled runs yet/);

    const channel = screen.getByLabelText("Delivery channel");
    await within(channel).findByRole("option", { name: "Email" });
    expect(within(channel).getByRole("option", { name: "Email" })).toBeInTheDocument();
    expect(within(channel).getByRole("option", { name: "Telegram" })).toBeInTheDocument();
    expect(within(channel).queryByRole("option", { name: "Discord" })).not.toBeInTheDocument();

    fireEvent.change(channel, { target: { value: "email" } });
    const target = screen.getByLabelText("Recipient email address");
    expect(target).toHaveAttribute("type", "email");
    expect(target).toHaveAttribute("placeholder", "name@example.com");
  });

  it("submits only the saved reference without offering raw chat suggestions", async () => {
    getTargets.mockResolvedValue({
      targets: [{ ref: "team", label: "Research team", channel: "telegram", send_only: true }],
    });
    mocked.createScheduledRun.mockResolvedValue(run());
    render(<Scheduled />, { wrapper: MemoryRouter });
    const channel = screen.getByLabelText("Delivery channel");
    await within(channel).findByRole("option", { name: "Research team · telegram" });
    fireEvent.change(channel, { target: { value: "ref:team" } });
    expect(screen.getByLabelText("Chat")).toBeDisabled();
    expect(screen.getByLabelText("Chat")).toHaveValue("Research team");
    expect(screen.queryByLabelText("Known destination")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Research prompt"), { target: { value: "scan" } });
    fireEvent.submit(screen.getByRole("button", { name: /Schedule run/ }));
    await waitFor(() => expect(mocked.createScheduledRun).toHaveBeenCalledWith(expect.objectContaining({
      delivery_channel: "telegram", delivery_target: null, delivery_target_ref: "team",
    })));
  });

  it("keeps a saved-target error visible when the adapter list loads later", async () => {
    getTargets.mockRejectedValueOnce(new Error("unavailable"));
    let finish!: (status: unknown) => void;
    mocked.getChannelStatus.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    render(<Scheduled />, { wrapper: MemoryRouter });
    await screen.findByText("Could not load configured delivery channels.");
    finish({ channels: { telegram: { name: "telegram", display_name: "Test adapter", configured: true, enabled: true, available: true } } });
    await within(screen.getByLabelText("Delivery channel")).findByRole("option", { name: "Test adapter" });
    expect(screen.getByText("Could not load configured delivery channels.")).toBeInTheDocument();
  });

  it("keeps manual target entry and can fill it from a known Telegram destination", async () => {
    render(<Scheduled />, { wrapper: MemoryRouter });
    await screen.findByText(/No scheduled runs yet/);

    const channel = screen.getByLabelText("Delivery channel");
    await within(channel).findByRole("option", { name: "Telegram" });
    fireEvent.change(channel, { target: { value: "telegram" } });

    const target = await screen.findByLabelText("Chat");
    expect(target).toHaveValue("");
    expect(target).toHaveAttribute("placeholder", "Chat, group, or user ID");

    const knownTarget = screen.getByLabelText("Known destination");
    fireEvent.change(knownTarget, { target: { value: "1381234567" } });

    expect(target).toHaveValue("1381234567");
    expect(
      within(knownTarget).getByRole("option", { name: "Private chat · 138••••67" }),
    ).toBeInTheDocument();
    expect(
      within(knownTarget).getByRole("option", { name: "Private chat · 1••••6" }),
    ).toBeInTheDocument();
    expect(within(knownTarget).queryByRole("option", { name: /123456/ })).not.toBeInTheDocument();
  });

  it("surfaces a validation error from the backend", async () => {
    mocked.createScheduledRun.mockRejectedValue(
      new ApiError("timezone 'Not/AZone' is not a recognized IANA timezone key", 422),
    );
    render(<Scheduled />, { wrapper: MemoryRouter });
    await screen.findByText(/No scheduled runs yet/);

    fireEvent.change(screen.getByLabelText("Research prompt"), {
      target: { value: "scan" },
    });
    fireEvent.submit(screen.getByRole("button", { name: /Schedule run/ }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "not a recognized IANA timezone",
    );
  });

  it("deletes only after an explicit confirm click, and cancel disarms", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run()]);
    mocked.deleteScheduledRun.mockResolvedValue(undefined);
    render(<Scheduled />, { wrapper: MemoryRouter });

    fireEvent.click(await screen.findByRole("button", { name: /Delete scheduled run/ }));
    expect(mocked.deleteScheduledRun).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("button", { name: /Confirm deleting/ })).not.toBeInTheDocument();
    expect(mocked.deleteScheduledRun).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /Delete scheduled run/ }));
    fireEvent.click(screen.getByRole("button", { name: /Confirm deleting/ }));
    await waitFor(() =>
      expect(mocked.deleteScheduledRun).toHaveBeenCalledWith("auckland-scan", "reviewed"),
    );
  });

  it("blocks a whitespace-only prompt client-side", async () => {
    render(<Scheduled />, { wrapper: MemoryRouter });
    await screen.findByText(/No scheduled runs yet/);

    fireEvent.change(screen.getByLabelText("Research prompt"), {
      target: { value: "   " },
    });
    fireEvent.submit(screen.getByRole("button", { name: /Schedule run/ }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Enter a research prompt",
    );
    expect(mocked.createScheduledRun).not.toHaveBeenCalled();
  });
});


describe("briefing delivery", () => {
  it("keeps delivery off unless a channel is selected", async () => {
    render(<Scheduled />, { wrapper: MemoryRouter });
    fireEvent.change(screen.getByLabelText(/prompt/i), {
      target: { value: "pre-open scan" },
    });
    fireEvent.click(screen.getByRole("button", { name: /schedule|create/i }));

    await waitFor(() => expect(mocked.createScheduledRun).toHaveBeenCalled());
    const body = mocked.createScheduledRun.mock.calls[0][0];
    expect(body.delivery_channel).toBeNull();
    expect(body.delivery_target).toBeNull();
  });

  it("refuses a channel with no target instead of sending nowhere", async () => {
    render(<Scheduled />, { wrapper: MemoryRouter });
    fireEvent.change(screen.getByLabelText(/prompt/i), {
      target: { value: "pre-open scan" },
    });
    const channel = screen.getByLabelText(/delivery channel/i);
    await within(channel).findByRole("option", { name: "Telegram" });
    fireEvent.change(channel, {
      target: { value: "telegram" },
    });
    fireEvent.click(screen.getByRole("button", { name: /schedule|create/i }));

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(mocked.createScheduledRun).not.toHaveBeenCalled();
  });

  it("sends the channel and target it was given", async () => {
    render(<Scheduled />, { wrapper: MemoryRouter });
    fireEvent.change(screen.getByLabelText(/prompt/i), {
      target: { value: "pre-open scan" },
    });
    const channel = screen.getByLabelText(/delivery channel/i);
    await within(channel).findByRole("option", { name: "Telegram" });
    fireEvent.change(channel, {
      target: { value: "telegram" },
    });
    fireEvent.change(await screen.findByLabelText(/^chat$/i), {
      target: { value: " chat-9 " },
    });
    fireEvent.click(screen.getByRole("button", { name: /schedule|create/i }));

    await waitFor(() => expect(mocked.createScheduledRun).toHaveBeenCalled());
    const body = mocked.createScheduledRun.mock.calls[0][0];
    expect(body.delivery_channel).toBe("telegram");
    expect(body.delivery_target).toBe("chat-9");
  });

  it("offers HTML and PDF presentation only for email delivery", async () => {
    render(<Scheduled />, { wrapper: MemoryRouter });
    fireEvent.change(screen.getByLabelText(/prompt/i), {
      target: { value: "daily report" },
    });
    expect(screen.queryByLabelText(/email report format/i)).not.toBeInTheDocument();

    const channel = screen.getByLabelText(/delivery channel/i);
    await within(channel).findByRole("option", { name: "Email" });
    fireEvent.change(channel, {
      target: { value: "email" },
    });
    fireEvent.change(screen.getByLabelText(/recipient email address/i), {
      target: { value: "reader@example.test" },
    });
    fireEvent.change(screen.getByLabelText(/email report format/i), {
      target: { value: "pdf" },
    });
    fireEvent.click(screen.getByRole("button", { name: /schedule|create/i }));

    await waitFor(() => expect(mocked.createScheduledRun).toHaveBeenCalled());
    const body = mocked.createScheduledRun.mock.calls[0][0];
    expect(body.delivery_format).toBe("pdf");
  });

  it("shows a monitor's delivery state, and shows nothing when it has none", async () => {
    mocked.listScheduledRuns.mockResolvedValue([
      run({ id: "with", delivery_channel: "telegram", delivery_status: "sent" }),
      run({ id: "without" }),
    ]);
    render(<Scheduled />, { wrapper: MemoryRouter });

    expect(await screen.findByText(/delivered to telegram/i)).toBeInTheDocument();
    expect(screen.queryAllByText(/delivered to/i)).toHaveLength(1);
  });

  it("surfaces why a delivery failed rather than only that it did", async () => {
    mocked.listScheduledRuns.mockResolvedValue([
      run({
        delivery_channel: "telegram",
        delivery_status: "failed",
        delivery_error: "channel unreachable",
      }),
    ]);
    render(<Scheduled />, { wrapper: MemoryRouter });

    expect(await screen.findByText(/channel unreachable/i)).toBeInTheDocument();
  });
});

function verdict(overrides: Partial<VerdictRecord> = {}): VerdictRecord {
  return {
    session_id: "sess-1",
    recorded_at: 1_789_000_000_000,
    parse: "ok",
    outcome: "FLAT",
    items: [{ symbol: "600519.SH", state: "FLAT", reason: "band held" }],
    previous: null,
    ...overrides,
  };
}

describe("Scheduled page verdict cell", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  getTargets.mockResolvedValue({ targets: [] });
    mocked.listScheduledRuns.mockResolvedValue([]);
  });

  it("renders the latest verdict with its delta and the recorded time", async () => {
    mocked.listScheduledRuns.mockResolvedValue([
      run({
        last_verdict: verdict({
          outcome: "DRIFT",
          items: [{ symbol: "600519.SH", state: "DRIFT", reason: "band crossed" }],
          previous: verdict({ session_id: "sess-0", outcome: "FLAT", recorded_at: 1_788_000_000_000 }),
        }),
      }),
    ]);
    render(<Scheduled />, { wrapper: MemoryRouter });

    expect(await screen.findByText(/600519.SH DRIFT/)).toBeInTheDocument();
    expect(screen.getByText(/FLAT → DRIFT/)).toBeInTheDocument();
    expect(screen.getByText(/as of/)).toBeInTheDocument();
  });

  it("shows an explicit empty state when no run has recorded one", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run({ last_verdict: null })]);
    render(<Scheduled />, { wrapper: MemoryRouter });

    expect(await screen.findByText("No verdict yet")).toBeInTheDocument();
  });

  it("renders nothing for ad-hoc monitors permanently at no_verdict_section", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run({ last_verdict: verdict({ parse: "no_verdict_section", items: [] }) })]);
    render(<Scheduled />, { wrapper: MemoryRouter });

    await screen.findByRole("listitem");
    expect(screen.queryByText(/No verdict yet/)).not.toBeInTheDocument();
    expect(screen.queryByTestId("verdict-line-auckland-scan")).toBeNull();
  });

  it("never shows a wrong verdict: a malformed section reads as unreadable", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run({ last_verdict: verdict({ parse: "contract_violation", items: [] }) })]);
    render(<Scheduled />, { wrapper: MemoryRouter });

    expect(await screen.findByText("Latest verdict unreadable")).toBeInTheDocument();
  });

  it("reads an empty item list as a real 'no calls' answer", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run({ last_verdict: verdict({ items: [] }) })]);
    render(<Scheduled />, { wrapper: MemoryRouter });

    expect(await screen.findByText(/No calls/)).toBeInTheDocument();
  });
});


describe("email format editing", () => {
  it("loads, changes and resets the stored format", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run({ delivery_channel: "email", delivery_target: "reader@example.test", delivery_format: "pdf" })]);
    mocked.updateScheduledRun.mockResolvedValue(run());
    render(<Scheduled />, { wrapper: MemoryRouter });
    fireEvent.click(await screen.findByRole("button", { name: /Edit scheduled run/ }));
    expect(document.getElementById("scheduled-prompt")).toHaveFocus();
    expect(screen.getByLabelText("Email report format")).toHaveValue("pdf");
    fireEvent.change(screen.getByLabelText("Email report format"), { target: { value: "html" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(mocked.updateScheduledRun).toHaveBeenCalledWith("auckland-scan", expect.objectContaining({ delivery_format: "html" }), "reviewed"));
    const channel = screen.getByLabelText("Delivery channel");
    await waitFor(() => expect(channel).toHaveValue(""));
    fireEvent.change(channel, { target: { value: "email" } });
    expect(screen.getByLabelText("Email report format")).toHaveValue("");
  });

  it("disables editing while a briefing is sending", async () => {
    mocked.listScheduledRuns.mockResolvedValue([run({ delivery_status: "sending" })]);
    render(<Scheduled />, { wrapper: MemoryRouter });
    expect(await screen.findByRole("button", { name: /Edit scheduled run/ })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /^Pause$/ })).toBeNull();
  });

  it("drafts a pinned project review without scheduling or enabling delivery", async () => {
    mocked.listProjects.mockResolvedValue({
      projects: [{ project_id: "prj_demo", name: "Review demo", status: "active" }],
    });
    render(
      <MemoryRouter initialEntries={["/scheduled?project=prj_demo"]}>
        <Scheduled />
      </MemoryRouter>,
    );
    const project = screen.getByLabelText("Research project (optional)");
    await within(project).findByRole("option", { name: "Review demo" });
    expect(project).toHaveValue("prj_demo");
    const prompt = screen.getByLabelText("Research prompt") as HTMLTextAreaElement;
    expect(prompt.value).toMatch(/pinned project.*confirmed Paper closes.*Do not trade/);
    fireEvent.change(prompt, { target: { value: "Custom review" } });
    expect(prompt).toHaveValue("Custom review");
    expect(document.getElementById("scheduled-delivery-channel")).toHaveValue("");
    expect(mocked.createScheduledRun).not.toHaveBeenCalled();
  });

  it("sends the chosen research project, shows it in the list, and removes it on edit", async () => {
    mocked.listProjects.mockResolvedValue({ projects: [
      { project_id: "prj_1", name: "Momentum study", status: "active" },
      { project_id: "prj_old", name: "Old study", status: "archived" },
    ] });
    mocked.createScheduledRun.mockResolvedValue(run({ project_id: "prj_1" }));
    render(<MemoryRouter><Scheduled /></MemoryRouter>);
    await screen.findByText(/No scheduled runs yet/);
    await waitFor(() => expect(mocked.listProjects).toHaveBeenCalledWith("all"));

    const picker = screen.getByLabelText("Research project (optional)");
    expect(within(picker).queryByRole("option", { name: /Old study/ })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Research prompt"), { target: { value: "weekly momentum check" } });
    fireEvent.change(picker, { target: { value: "prj_1" } });
    fireEvent.submit(screen.getByRole("button", { name: /Schedule run/ }));
    await waitFor(() => expect(mocked.createScheduledRun).toHaveBeenCalledWith(
      expect.objectContaining({ prompt: "weekly momentum check", project_id: "prj_1" }),
    ));
  });

  it("shows a project filing retry separately from the completed session", async () => {
    const entry = { at: 1000, result: "completed", session_id: "s1", tokens: 20 };
    mocked.listScheduledRuns.mockResolvedValue([run({
      status: "completed", execution_result: "completed", project_id: "prj_old",
      run_history: [
        { ...entry, project_filing: "pending", filing_retry_at: 90000 },
        { ...entry, session_id: "s0", project_filing: "failed" },
      ],
    })]);
    render(<MemoryRouter><Scheduled /></MemoryRouter>);
    expect(await screen.findByText(/Waiting to save the project note · Retry after/)).toBeVisible();
    fireEvent.click(screen.getByText("Run history", { selector: "summary" }));
    expect(screen.getByText(/Could not save the project note/)).toBeVisible();
  });

  it("opens a past review in its original project after the job changes targets", async () => {
    const ref = "note_000000000001_r1@" + "c".repeat(64);
    mocked.listScheduledRuns.mockResolvedValue([run({
      project_id: "prj_new",
      run_history: [{ at: 1000, result: "completed", tokens: 20, session_id: "first",
        project_filing: "filed", filed_project_id: "prj_old", project_revision: ref }],
    })]);
    render(<MemoryRouter><Scheduled /></MemoryRouter>);
    fireEvent.click(await screen.findByText("Run history", { selector: "summary" }));
    expect(screen.getByRole("link", { name: "Filed review" })).toHaveAttribute(
      "href", "/projects/prj_old?note=" + encodeURIComponent(ref));
  });

  it("lists a job's project and lets an edit clear it", async () => {
    mocked.listProjects.mockResolvedValue({ projects: [
      { project_id: "prj_old", name: "Old study", status: "archived" },
    ] });
    mocked.listScheduledRuns.mockResolvedValue([run({ project_id: "prj_old", project_note_id: "note_7" })]);
    mocked.updateScheduledRun.mockResolvedValue(run());
    render(<MemoryRouter><Scheduled /></MemoryRouter>);

    const link = await screen.findByRole("link", { name: "Old study" });
    expect(link).toHaveAttribute("href", "/projects/prj_old?note=note_7");

    fireEvent.click(screen.getByRole("button", { name: /Edit scheduled run/ }));
    const picker = screen.getByLabelText("Research project (optional)");
    expect(picker).toHaveValue("prj_old");
    expect(within(picker).getByRole("option", { name: "Old study · Archived" })).toBeInTheDocument();
    fireEvent.change(picker, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(mocked.updateScheduledRun).toHaveBeenCalledWith(
      "auckland-scan", expect.objectContaining({ project_id: null }), "reviewed",
    ));
  });
});

it("distinguishes an unattached session from a failed write", async () => {
  mocked.listScheduledRuns.mockResolvedValue([run({
    status: "completed", execution_result: "completed", project_id: "prj_old",
    run_history: [{ at: 1000, result: "completed", session_id: "s1", tokens: 20, project_attachment_failed: true }],
  })]);
  render(<MemoryRouter><Scheduled /></MemoryRouter>);
  expect(await screen.findByText(/This run could not attach to the project/)).toBeVisible();
});
