import { createRef } from "react";
import { api, type LiveStatus } from "@/lib/api";
import { LiveActionChip, LiveRuntimeStatus, LiveRuntimeControl, LiveRuntimePanel, type LiveRuntimePanelHandle } from "../LiveRuntimePanel";
import { act, fireEvent, render, screen } from "@testing-library/react";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("../AgentAvatar", () => ({ AgentAvatar: () => null }));

it.each([
  ["order_submit_unconfirmed", "agent.submitUnconfirmed"],
  ["order_cancel_unconfirmed", "agent.cancelUnconfirmed"],
  ["order_rejected", "order rejected"],
])("distinguishes %s in the live audit", (kind, label) => {
  render(<LiveActionChip action={{ kind, outcome: "error" }} />);
  expect(screen.getByText(label)).toBeInTheDocument();
});

it("does not clear a newer halt with a late status poll", async () => {
  const ref = createRef<LiveRuntimePanelHandle>();
  let settle!: (status: LiveStatus) => void;
  vi.spyOn(api, "getLiveStatus")
    .mockImplementationOnce(() => new Promise(resolve => { settle = resolve; }))
    .mockResolvedValue({ global_halted: true, brokers: [] });
  render(<LiveRuntimePanel ref={ref} sessionId="a" hasLiveItems><LiveRuntimeControl /></LiveRuntimePanel>);
  await act(async () => ref.current?.handleHalted({ broker: null }));
  expect(screen.getByText("agent.connectorHalted")).toBeInTheDocument();
  await act(async () => settle({ global_halted: false, brokers: [] }));
  expect(screen.getByText("agent.connectorHalted")).toBeInTheDocument();
});

it("marks a failed poll stale, keeps the halt button and recovers on retry", async () => {
  vi.spyOn(api, "getLiveStatus")
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue({ global_halted: true, brokers: [] });
  render(<LiveRuntimePanel sessionId="a" hasLiveItems><LiveRuntimeStatus /></LiveRuntimePanel>);
  expect(await screen.findByText("runtime.statusUnavailable")).toBeInTheDocument();
  expect(screen.getByText("agent.haltConnector")).toBeInTheDocument();
  fireEvent.click(screen.getByText("runtime.retry"));
  expect(await screen.findByText("agent.connectorHalted")).toBeInTheDocument();
  expect(screen.queryByText("runtime.statusUnavailable")).toBeNull();
});

it("pauses hidden display polling and picks up a halt on return", async () => {
  vi.useFakeTimers();
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const read = vi.spyOn(api, "getLiveStatus").mockClear()
    .mockResolvedValueOnce({ global_halted: false, brokers: [] })
    .mockResolvedValue({ global_halted: true, brokers: [] });
  try {
    const view = render(<LiveRuntimePanel sessionId="a" hasLiveItems><LiveRuntimeControl /></LiveRuntimePanel>);
    await act(async () => {});
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    await act(async () => vi.advanceTimersByTimeAsync(90_000));
    expect(read).toHaveBeenCalledTimes(1);
    hidden.mockReturnValue(false);
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(read).toHaveBeenCalledTimes(2);
    expect(screen.getByText("agent.connectorHalted")).toBeInTheDocument();
    view.unmount();
  } finally {
    hidden.mockRestore();
    vi.useRealTimers();
  }
});

it("keeps authorization quiet until a runner is live, then exposes one stop action", async () => {
  const entry = { auth: { broker: "ibkr", is_live_broker: true, oauth_token_present: true },
    runner: { alive: false }, halted: false };
  const ref = createRef<LiveRuntimePanelHandle>();
  const read = vi.spyOn(api, "getLiveStatus").mockResolvedValue({ global_halted: false, brokers: [entry] });
  render(<LiveRuntimePanel ref={ref} sessionId={null} hasLiveItems={false}>
    <LiveRuntimeStatus /><LiveRuntimeStatus idle />
  </LiveRuntimePanel>);
  const trigger = await screen.findByRole("button", { name: /connector runtime/i });
  expect(trigger).toHaveTextContent("");
  expect(screen.queryByText("agent.haltConnector")).toBeNull();
  fireEvent.click(trigger);
  expect(screen.getByText("agent.haltConnector")).toBeVisible();
  read.mockResolvedValue({ global_halted: false, brokers: [{ ...entry, runner: { alive: true } }] });
  await act(async () => ref.current?.resetSession());
  expect(screen.getByText("agent.haltConnector")).toBeVisible();
  expect(screen.getByRole("button", { name: /connector runtime/i })).toHaveTextContent(/running/i);
});

it.each([false, true])("respects mandate expiry without requiring a running process (expired=%s)", async expired => {
  vi.spyOn(api, "getLiveStatus").mockResolvedValue({ global_halted: false, brokers: [{
    auth: { broker: "ibkr", is_live_broker: true, oauth_token_present: true },
    runner: { alive: false }, mandate: { expired }, halted: false,
  }] });
  render(<LiveRuntimePanel sessionId={null} hasLiveItems={false}>
    <LiveRuntimeStatus /><LiveRuntimeStatus idle />
  </LiveRuntimePanel>);
  await screen.findByRole("button", { name: /connector runtime/i });
  expect(!!screen.queryByText("agent.haltConnector")).toBe(!expired);
});
