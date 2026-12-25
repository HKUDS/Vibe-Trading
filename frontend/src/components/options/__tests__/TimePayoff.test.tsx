import { StrictMode } from "react";
import "@/tests/isolateAnalysisState";
import { fireEvent, render, screen } from "@testing-library/react";
import i18n from "@/i18n";
import { api } from "@/lib/api";
import { TimePayoff } from "../TimePayoff";
import type { OptionsPayoffRequest } from "@/lib/options";

vi.mock("@/lib/api", () => ({ api: { optionsTimeSurface: vi.fn() } }));
const request: OptionsPayoffRequest = {
  entry_spot: 100, expiry_days: 30, legs: [{ option_type: "call", qty: 1, strike: 100 }],
};
const greek = (delta: number) => ({ delta, gamma: 0, theta: 0, vega: 0, rho: 0 });
const data = { days: [30, 0], spots: [100, 115], strategies: [
  { label: "A", pnl: [[-1, 12], [-5, 10]], greeks: [[greek(.54), greek(.77)], [greek(.5), greek(1)]] },
  { label: "B", pnl: [[-2, -6], [3, -12]], greeks: [[greek(-.47), greek(-.88)], [greek(-.5), greek(-1)]] },
] };
beforeEach(async () => { await i18n.changeLanguage("en"); vi.mocked(api.optionsTimeSurface).mockReset(); });
it("tracks one shared spot and remaining time across strategies without new requests", async () => {
  vi.mocked(api.optionsTimeSurface).mockResolvedValue(data);
  render(<StrictMode><TimePayoff request={request}/></StrictMode>);
  expect(await screen.findByText("0.54")).toBeVisible();
  fireEvent.change(screen.getByRole("slider", { name: "Days to expiry" }), { target: { value: "1" } });
  expect(await screen.findByText("0.5")).toBeVisible();
  fireEvent.change(screen.getByRole("slider", { name: "Scenario spot" }), { target: { value: "1" } });
  expect(await screen.findByText("P&L +10")).toBeVisible();
  fireEvent.click(screen.getByText("B"));
  expect(await screen.findByText("P&L -12")).toBeVisible();
  expect(screen.getByText("-1")).toBeVisible();
  expect(api.optionsTimeSurface).toHaveBeenCalledTimes(1);
});
it("offers recovery for malformed data and aborts on departure", async () => {
  vi.mocked(api.optionsTimeSurface).mockResolvedValueOnce({ ...data, strategies: [] }).mockResolvedValueOnce(data);
  const page = render(<TimePayoff request={request}/>);
  fireEvent.click((await screen.findByRole("alert")).querySelector("button")!);
  expect(await screen.findByText("0.54")).toBeVisible();
  page.unmount();
  expect(vi.mocked(api.optionsTimeSurface).mock.calls[1][1].aborted).toBe(true);
});

it("links both slices to the same scenario and resets without another request", async () => {
  vi.mocked(api.optionsTimeSurface).mockResolvedValue(data);
  render(<TimePayoff request={request}/>);
  const plot = await screen.findByRole("img", {name:"P&L by spot"});
  vi.spyOn(plot, "getBoundingClientRect").mockReturnValue(new DOMRect(0,0,300,76));
  fireEvent.pointerDown(plot, {clientX:296});
  expect(screen.getByText("P&L +12")).toBeVisible();
  fireEvent.click(screen.getByRole("button",{name:"Days to expiry · 0"}));
  expect(screen.getByText("P&L +10")).toBeVisible();
  fireEvent.click(screen.getByRole("button",{name:"Reset view"}));
  expect(screen.getByText("P&L -1")).toBeVisible();
  expect(api.optionsTimeSurface).toHaveBeenCalledTimes(1);
});
