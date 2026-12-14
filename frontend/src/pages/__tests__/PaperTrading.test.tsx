import { MemoryRouter, Routes, Route, useLocation } from "react-router";
import { fireEvent, render, screen } from "@testing-library/react";
import { PaperTrading } from "../PaperTrading";
import { paperApi, personalApi, combineShadows } from "@/lib/api";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@/lib/api", () => ({
  combineShadows: vi.fn(),
  personalApi: { list: vi.fn(), execute: vi.fn() },
  paperApi: { list: vi.fn(), get: vi.fn(), write: vi.fn(), preview: vi.fn() },
}));
const account = {
  id: "paper-1",
  label: "Example",
  base_currency: "USD",
  mode: "manual" as const,
  cursor_utc: "",
  hidden: 0,
  legacy_market: null,
  cash: { USD: "1000" },
  report: { total_return: null, max_drawdown: null },
  nav: [],
  positions: [],
  fills: [],
  orders: [],
  events: [],
  versions: [],
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(paperApi.list).mockResolvedValue([account]);
  vi.mocked(paperApi.get).mockResolvedValue(account);
});

function Draft() {
  const location = useLocation();
  return <p>{location.state.paperDraft}</p>;
}
function renderPage(path = "/paper-trading") {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/paper-trading" element={<PaperTrading />} />
        <Route path="/" element={<Draft />} />
      </Routes>
    </MemoryRouter>,
  );
}
test("selects an account without writing and hands settlement to the agent", async () => {
  renderPage();
  await screen.findByText(account.id);
  expect(screen.queryByRole("button", { name: "paper.create" })).toBeNull();
  expect(screen.queryByRole("button", { name: "paper.settle" })).toBeNull();
  fireEvent.click(screen.getAllByRole("link", { name: /paper.askAgent/ })[1]);
  expect(
    await screen.findByText("paper.updatePrompt · id=paper-1"),
  ).toBeInTheDocument();
  expect(paperApi.write).not.toHaveBeenCalled();
});
test("empty accounts hand creation to a draft, never a write", async () => {
  vi.mocked(paperApi.list).mockResolvedValue([]);
  renderPage();
  fireEvent.click(screen.getByRole("link", { name: /paper.askAgent/ }));
  expect(await screen.findByText("paper.newAccount")).toBeInTheDocument();
  expect(paperApi.write).not.toHaveBeenCalled();
});
const version = {
  source_id: "journal",
  version: "v1",
  run_id: "frozen",
  market: "us",
  through: "2026-01-05",
  quarters: [],
  model: {
    leaves: [],
    hold: 4,
    stop: 0.03,
    weight: 0.1,
    benchmark: "SPY.US",
    train_end: "2025-05-01",
  },
};

test("strategy handoff pins the selected source, version and run without opening an account", async () => {
  vi.mocked(personalApi.list).mockResolvedValue([version]);
  renderPage();
  fireEvent.click(screen.getByRole("button", { name: "paper.personal" }));
  fireEvent.click(await screen.findByRole("link", { name: /paper.track/ }));
  expect(
    await screen.findByText(/paper.track · .*journal.*v1.*frozen/),
  ).toBeInTheDocument();
  expect(personalApi.execute).not.toHaveBeenCalled();
  expect(paperApi.write).not.toHaveBeenCalled();
});
test("a forward comparison cannot detach its source or show unearned historical returns", async () => {
  vi.mocked(personalApi.list).mockResolvedValue([version]);
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account,
    mode: "strategy",
    comparison: {
      source_id: "journal",
      version: "v1",
      anchor: "2026-01-05",
      real_through: "2026-01-05",
      paper_through: null,
      through: null,
      curve: [],
      reason: null,
      stopped: false,
      difference_pp: null,
    },
  });
  renderPage();
  await screen.findByRole("option", { name: "Example · USD" });
  fireEvent.change(screen.getByLabelText("paper.accounts"), {
    target: { value: account.id },
  });
  expect(await screen.findByText(/paper.waiting/)).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "paper.detach" }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText(/paper.gap/)).not.toBeInTheDocument();
  expect(personalApi.execute).not.toHaveBeenCalled();
});

test("combines only selected shadow accounts in the requested reporting currency", async () => {
  vi.mocked(paperApi.list).mockResolvedValue([
    { ...account, shadow: 1 },
    {
      ...account,
      id: "second",
      label: "Other",
      base_currency: "HKD",
      shadow: 1,
    },
  ]);
  vi.mocked(combineShadows).mockResolvedValue({
    currency: "USD",
    anchor: null,
    through: null,
    curve: [],
    difference_pp: null,
    reason: "waiting_for_common_marks",
  });
  renderPage();
  fireEvent.click((await screen.findAllByText("paper.combine"))[0]);
  fireEvent.click(screen.getByRole("checkbox", { name: /Example/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /Other/ }));
  fireEvent.click(screen.getByRole("button", { name: "paper.combine" }));
  expect(await screen.findByText("paper.waiting")).toBeInTheDocument();
  expect(combineShadows).toHaveBeenCalledWith(["paper-1", "second"], "USD");
});

it("shows the worker diagnosis without requesting another settlement", async () => {
  vi.mocked(paperApi.get).mockResolvedValue({
    ...account,
    daily: {
      status: "incident",
      checked: "2026-12-10T21:30:00Z",
      day: "2026-12-10",
      diagnosis: "Verify the saved version.",
    },
  });
  renderPage();
  expect(await screen.findByText("Verify the saved version.")).toBeTruthy();
  expect(screen.queryByText(/paper.advance/)).toBeNull();
  expect(paperApi.write).not.toHaveBeenCalled();
});

it("opens the account linked by the Agent without writing or selecting the first row", async () => {
  const target = { ...account, id: "b".repeat(32), label: "Forward" };
  vi.mocked(paperApi.list).mockResolvedValue([account, target]);
  vi.mocked(paperApi.get).mockResolvedValue(target);
  renderPage(`/paper-trading?account=${target.id}`);
  expect(await screen.findByText(target.id)).toBeTruthy();
  expect(paperApi.get).not.toHaveBeenCalledWith(account.id);
  expect(paperApi.write).not.toHaveBeenCalled();
});

test("replays a five-minute snapshot without creating an account and audits the exact receipt", async () => {
  const receipt = { status: "ok", tool: "paper_trade", fills: [] };
  vi.mocked(paperApi.write).mockResolvedValueOnce(receipt).mockResolvedValueOnce({ status: "ok" });
  renderPage();
  await screen.findByText(account.id);
  fireEvent.click(screen.getByText("paper.snapshot"));
  fireEvent.change(screen.getByLabelText("paper.matchInterval"), { target: { value: "5m" } });
  fireEvent.change(screen.getByLabelText("paper.date"), { target: { value: "2026-12-04" } });
  fireEvent.click(screen.getAllByRole("button", {name:"paper.previewOnly"})[1]);
  fireEvent.click(await screen.findByRole("button", {name:"paper.audit"}));
  const state = { cash: 100000, positions: [] };
  expect(paperApi.write).toHaveBeenNthCalledWith(1, {action:"simulate",simulation:{
    interval:"5m",market:"cn_a",account_state:state,orders:[],from_date:"2026-12-04",to_date:"2026-12-04",fill_model:"volume_share"
  }});
  expect(paperApi.write).toHaveBeenNthCalledWith(2, {action:"reconcile",account_state:state,result:receipt});
});

test("snapshot creation is explicit and scoped to a new account", async () => {
  vi.mocked(paperApi.write).mockResolvedValueOnce({id:"fresh"});
  renderPage();
  await screen.findByText(account.id);
  fireEvent.click(screen.getByText("paper.snapshot"));
  fireEvent.click(screen.getByRole("button",{name:"paper.newAccount"}));
  fireEvent.change(screen.getByLabelText("paper.label"), {target:{value:"Test"}});
  expect(paperApi.write).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button",{name:"paper.create"}));
  await screen.findByText(/paper.saved/);
  expect(paperApi.write).toHaveBeenCalledWith({action:"create",base_currency:"CNY",label:"Test",
    interval:"1D",automatic:false,snapshot:{cash:100000,positions:[]},request_id:expect.any(String)});
});
