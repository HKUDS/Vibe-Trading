import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router";
import i18n from "@/i18n";
import { request } from "@/lib/api";
import { NotificationHistory, NotificationSettings } from "../NotificationPanel";

vi.mock("@/lib/api", () => ({ request: vi.fn() }));

const feed = {
  targets: [{ ref: "team", label: "Research team", channel: "discord", send_only: true }],
  rules: [],
  items: [{
    id: "a963b3ad1234", source: "inbox", resource: "task1", kind: "completed", occurred: 1,
    deliveries: [{ id: "send1", ref: "team", channel: "discord", state: "unknown", updated: 3 }],
  }],
  pending: 0,
  host: { online: true, errors: [] },
};

function Location() {
  const location = useLocation();
  return <output data-testid="location">{location.pathname + location.search}</output>;
}

it("can render settings with unbound notifications without a router", async () => {
  render(<NotificationSettings />);
  expect(await screen.findByText("#a963b3ad")).toBeInTheDocument();
  expect(screen.getByText("Result unavailable")).toBeInTheDocument();
});

it.each([
  ["desk", "/desk/runs/desk1"],
  ["inbox", "/scheduled?task=task1"],
  ["paper", "/paper-trading?account=account1"],
  ["shadow", "/paper-trading?account=account2"],
  ["scheduled", "/agent?session=original"],
  ["duplex", "/agent?session=background"],
])("resolves the current %s result on click without guessing from the resource", async (source, href) => {
  vi.mocked(request).mockImplementation(async path => {
    if (path === "/api/notifications") return { ...feed, items: [{ ...feed.items[0], source,
      resource: "must-not-be-used", result_available: true, result_type: ["paper", "shadow"].includes(source) ? "account" : "result" }] };
    if (path === "/api/notifications/events/a963b3ad1234/result") return { href };
    throw new Error(path);
  });
  render(<MemoryRouter initialEntries={["/scheduled"]}><NotificationHistory /><Location /></MemoryRouter>);
  fireEvent.click(screen.getByText("Notification history"));
  fireEvent.click(await screen.findByRole("button", { name: ["paper", "shadow"].includes(source) ? "Account snapshot" : "Open result" }));
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent(href));
  expect(request).toHaveBeenCalledWith("/api/notifications/events/a963b3ad1234/result");
});

it("labels an unbound scheduled firing as a task and preserves its creation identity", async () => {
  const href = "/scheduled?job=daily&created=1000";
  vi.mocked(request).mockImplementation(async path => path.endsWith("/result") ? { href } : {
    ...feed, items: [{...feed.items[0], source: "scheduled", result_available: true, result_type: "task"}],
  });
  render(<MemoryRouter><NotificationHistory /><Location /></MemoryRouter>);
  fireEvent.click(screen.getByText("Notification history"));
  fireEvent.click(await screen.findByRole("button", { name: "Open task" }));
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent(href));
});

it("does not manufacture links for missing, revoked or legacy results, including Desk", async () => {
  vi.mocked(request).mockResolvedValue({ ...feed, items: ["desk", "paper", "scheduled", "duplex", "inbox", "test"].map(
    source => ({ ...feed.items[0], id: source, source, result_available: false }),
  ) });
  render(<MemoryRouter><NotificationHistory /></MemoryRouter>);
  fireEvent.click(screen.getByText("Notification history"));
  expect(await screen.findAllByText("Result unavailable")).toHaveLength(5);
  expect(screen.queryByRole("button", { name: "Open result" })).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Open report" })).not.toBeInTheDocument();
});

it.each([null, "https://example.invalid", "//example.invalid", "/agent?session=../private", "/settings"])(
  "keeps history visible if a result is withdrawn or the resolver returns %s", async href => {
    vi.mocked(request).mockImplementation(async path => {
      if (path === "/api/notifications") return { ...feed, items: [{...feed.items[0], result_available: true}] };
      if (href === null) throw new Error("404");
      return { href };
    });
    render(<MemoryRouter initialEntries={["/scheduled"]}><NotificationHistory /><Location /></MemoryRouter>);
    fireEvent.click(screen.getByText("Notification history"));
    fireEvent.click(await screen.findByRole("button", { name: "Open result" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("notices.openError"));
    expect(screen.getByTestId("location")).toHaveTextContent("/scheduled");
    expect(screen.getByText("#a963b3ad")).toBeInTheDocument();
  },
);

beforeEach(async () => {
  await i18n.changeLanguage("en");
  vi.mocked(request).mockResolvedValue(feed);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

it("saves an explicit digest using the selected reference only", async () => {
  render(<MemoryRouter><NotificationSettings /></MemoryRouter>);
  const mode = await screen.findByLabelText("Frequency");
  expect((mode as HTMLSelectElement).value).toBe("off");
  fireEvent.change(mode, { target: { value: "daily" } });
  fireEvent.change(screen.getByLabelText("Daily digest"), { target: { value: "17" } });
  fireEvent.click(screen.getByRole("checkbox", { name: /Research team/ }));
  fireEvent.click(screen.getByRole("button", { name: i18n.t("settings.save") }));
  await screen.findByText("Saved");
  const [path, opts] = vi.mocked(request).mock.calls[1];
  expect(path).toBe("/api/notifications/rules");
  expect(JSON.parse(String(opts?.body))).toEqual({
    mode: "daily", scope: "research", targets: ["team"], hour: 17, timezone: expect.any(String), language: "en",
  });
});

it("queues the fixed test without passing message text or a raw destination", async () => {
  render(<MemoryRouter><NotificationSettings /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Send test" }));
  await screen.findByText("Queued. Check the receipt below.");
  expect(request).toHaveBeenCalledWith("/api/notifications/test/team", { method: "POST", body: "{}" });
});

it("refreshes setup when a test receipt becomes verified", async () => {
  const onChanged = vi.fn();
  render(<MemoryRouter><NotificationSettings onChanged={onChanged} /></MemoryRouter>);
  const test = await screen.findByRole("button", { name: "Send test" });
  expect(onChanged).not.toHaveBeenCalled();
  vi.mocked(request).mockResolvedValue({...feed, targets: [{...feed.targets[0], test_accepted: true}]});
  fireEvent.click(test);
  await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
});

it("requires duplicate acknowledgement and retries only delivery from the task inbox", async () => {
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  render(<MemoryRouter><NotificationHistory /></MemoryRouter>);
  expect(request).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Notification history"));
  const retry = await screen.findByRole("button", { name: "Resend notification" });
  fireEvent.click(retry);
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(request).toHaveBeenCalledTimes(1);
  fireEvent.click(retry);
  await waitFor(() => expect(request).toHaveBeenCalledWith("/api/notifications/retry/send1", {
    method: "POST", body: JSON.stringify({ confirm_duplicate: true }),
  }));
  expect(vi.mocked(request).mock.calls.every(([path]) => path.startsWith("/api/notifications"))).toBe(true);
});

it("reserves the in-app-only label for events that have finished routing", async () => {
  vi.mocked(request).mockResolvedValue({
    ...feed,
    items: [false, true].map(processed => ({
      ...feed.items[0], id: processed ? "routed01" : "queued01", processed, deliveries: [],
    })),
  });
  render(<MemoryRouter><NotificationHistory /></MemoryRouter>);
  fireEvent.click(screen.getByText("Notification history"));
  expect((await screen.findByText("#queued01")).closest("li")).toHaveTextContent(i18n.t("notices.checkingRules"));
  expect(screen.getByText("#routed01").closest("li")).toHaveTextContent(i18n.t("scheduled.proposalInApp"));
});

it("shows how much of a multipart notification the channel confirmed", async () => {
  vi.mocked(request).mockResolvedValue({
    ...feed, items: [{...feed.items[0], processed: true,
      deliveries: [{...feed.items[0].deliveries[0], state: "partial", confirmed: 2}]}],
  });
  render(<MemoryRouter><NotificationHistory /></MemoryRouter>);
  fireEvent.click(screen.getByText("Notification history"));
  expect(await screen.findByText(/Parts confirmed 2/)).toBeInTheDocument();
});

const firstPage = {
  ...feed, has_more: true,
  items: Array.from({ length: 30 }, (_, i) => ({
    ...feed.items[0], id: `first-${i}`, resource: `task-${i}`, deliveries: [],
  })),
};

it("refreshes the same history page after retry and returns to the newest events", async () => {
  const older = {
    ...feed, has_more: false,
    items: [{ ...feed.items[0], deliveries: [{ ...feed.items[0].deliveries[0], state: "failed" }] }],
  };
  vi.mocked(request).mockImplementation(async path => {
    if (path === "/api/notifications") return firstPage;
    if (path === "/api/notifications?offset=30") return older;
    if (path === "/api/notifications/retry/send1") return { queued: true };
    throw new Error(path);
  });
  render(<MemoryRouter><NotificationHistory /></MemoryRouter>);
  fireEvent.click(screen.getByText("Notification history"));
  expect(await screen.findByText("1–30")).toBeInTheDocument();
  expect(screen.getByText("Previous")).toBeDisabled();
  fireEvent.click(screen.getByText("Next"));
  expect(await screen.findByText("31–31")).toBeInTheDocument();
  expect(screen.getByText("Next")).toBeDisabled();
  expect(screen.queryByText("#first-29")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("Resend notification"));
  await waitFor(() => expect(vi.mocked(request).mock.calls.map(([path]) => path)).toEqual([
    "/api/notifications", "/api/notifications?offset=30",
    "/api/notifications/retry/send1", "/api/notifications?offset=30",
  ]));
  fireEvent.click(screen.getByText("Previous"));
  expect(await screen.findByText("#first-29")).toBeInTheDocument();
  expect(screen.queryByText("#a963b3ad")).not.toBeInTheDocument();
});

it("returns to the previous page when the older records disappear", async () => {
  vi.mocked(request).mockResolvedValueOnce(firstPage).mockResolvedValueOnce({ ...feed, items: [] });
  render(<MemoryRouter><NotificationHistory /></MemoryRouter>);
  fireEvent.click(screen.getByText("Notification history"));
  fireEvent.click(await screen.findByText("Next"));
  expect(await screen.findByText("#a963b3ad")).toBeInTheDocument();
  expect(vi.mocked(request).mock.calls.map(([path]) => path)).toEqual([
    "/api/notifications", "/api/notifications?offset=30", "/api/notifications",
  ]);
});

it("keeps the current rows after an error and retries the same offset", async () => {
  vi.mocked(request).mockResolvedValueOnce(firstPage).mockRejectedValueOnce(new Error("offline"));
  render(<MemoryRouter><NotificationHistory /></MemoryRouter>);
  fireEvent.click(screen.getByText("Notification history"));
  fireEvent.click(await screen.findByText("Next"));
  expect(await screen.findByText(i18n.t("notices.loadError"))).toBeInTheDocument();
  expect(screen.getByText("#first-29")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Next"));
  expect(await screen.findByText("#a963b3ad")).toBeInTheDocument();
  expect(vi.mocked(request).mock.calls.map(([path]) => path)).toEqual([
    "/api/notifications", "/api/notifications?offset=30", "/api/notifications?offset=30",
  ]);
});

it("keeps the settings preview and task selection independent of inbox pagination", async () => {
  vi.mocked(request).mockResolvedValue(firstPage);
  render(<MemoryRouter><NotificationSettings /><NotificationHistory /></MemoryRouter>);
  const scope = await screen.findByLabelText("Notification type");
  fireEvent.change(scope, { target: { value: "inbox:task-29" } });
  expect(screen.queryByText("#first-3")).not.toBeInTheDocument();
  expect(screen.queryByText("Next")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("Notification history"));
  fireEvent.click(await screen.findByText("Next"));
  expect(await screen.findByText("31–60")).toBeInTheDocument();
  expect(scope).toHaveValue("inbox:task-29");
});

it("keeps the saved delivery language when adding a recipient in another UI locale", async () => {
  vi.mocked(request).mockResolvedValue({
    ...feed, targets: [...feed.targets, { ...feed.targets[0], ref: "backup", label: "Backup" }],
    rules: [{ scope: "research", targets: ["team"], mode: "daily", hour: 8, timezone: "UTC", language: "zh-CN" }],
  });
  render(<MemoryRouter><NotificationSettings /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("checkbox", { name: /Backup/ }));
  fireEvent.click(screen.getByRole("button", { name: i18n.t("settings.save") }));
  await screen.findByText("Saved");
  expect(JSON.parse(String(vi.mocked(request).mock.calls[1][1]?.body))).toMatchObject({
    language: "zh-CN", targets: ["team", "backup"],
  });
});

it("can configure a task from an older page and retain it after collapsing", async () => {
  vi.mocked(request).mockImplementation(async path => {
    if (path === "/api/notifications") return firstPage;
    if (path === "/api/notifications?offset=30") return { ...feed, has_more: false };
    if (path === "/api/notifications/rules") return { saved: true };
    throw new Error(path);
  });
  render(<MemoryRouter><NotificationSettings /></MemoryRouter>);
  fireEvent.click(await screen.findByText("Browse earlier tasks"));
  fireEvent.click(screen.getByText("Next"));
  await screen.findByText("31–31");
  const scope = screen.getByLabelText("Notification type");
  fireEvent.change(scope, { target: { value: "inbox:task1" } });
  fireEvent.change(screen.getByLabelText("Frequency"), { target: { value: "instant" } });
  fireEvent.click(screen.getByRole("checkbox", { name: /Research team/ }));
  fireEvent.click(screen.getByText("Show recent results"));
  await screen.findByText("#first-0");
  expect(scope).toHaveValue("inbox:task1");
  fireEvent.click(screen.getByRole("button", { name: i18n.t("settings.save") }));
  await screen.findByText("Saved");
  const save = vi.mocked(request).mock.calls.find(([path]) => path.endsWith("/rules"));
  expect(JSON.parse(String(save?.[1]?.body))).toMatchObject({ scope: "inbox:task1", targets: ["team"] });
});

it("distinguishes identically named destinations consistently without showing addresses", async () => {
  const targets = ["notify_a12345678", "notify_b12345678"].map(ref => ({ ...feed.targets[0], ref }));
  vi.mocked(request).mockResolvedValue({
    ...feed, targets,
    items: [{ ...feed.items[0], deliveries: [{...feed.items[0].deliveries[0], ref: targets[1].ref}] }],
  });
  render(<MemoryRouter><NotificationSettings /></MemoryRouter>);
  fireEvent.change(await screen.findByLabelText("Frequency"), { target: { value: "instant" } });
  expect(screen.getByRole("checkbox", { name: /#a12345678/ })).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: /#b12345678/ })).toBeInTheDocument();
  expect(screen.getByRole("button", {name: /Delete.*#b12345678/})).toBeInTheDocument();
  expect(screen.getByText("#a963b3ad").closest("li")).toHaveTextContent("#b12345678");
});

it("marks an old confirmation closed without offering a revoked result or a new approval", async () => {
  vi.mocked(request).mockResolvedValue({ ...feed, items: [
    { ...feed.items[0], deliveries: [], kind: "review", result_available: false },
    { ...feed.items[0], deliveries: [], id: "done", result_available: true },
  ] });
  render(<MemoryRouter><NotificationHistory labels={{ task1: "MSFT.US · Period return" }} /></MemoryRouter>);
  fireEvent.click(screen.getByText(i18n.t("notices.history")));
  expect(await screen.findByText(/This request is no longer pending/)).toBeVisible();
  expect(screen.getByText(/MSFT.US · Period return/)).toBeVisible();
  expect(screen.queryByText("Result unavailable")).toBeNull();
  expect(screen.getAllByRole("button", { name: i18n.t("notices.openResult") })).toHaveLength(1);
});
