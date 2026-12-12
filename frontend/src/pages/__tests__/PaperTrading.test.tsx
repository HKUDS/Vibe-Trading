import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { PaperTrading } from "../PaperTrading";
import { paperApi } from "@/lib/api";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("@/lib/api", () => ({ paperApi: { list: vi.fn(), get: vi.fn(), write: vi.fn(), preview: vi.fn() } }));
const account = { id:"paper-1", label:"Example", base_currency:"USD", mode:"manual" as const, cursor_utc:"", hidden:0, legacy_market:null, cash:{USD:"1000"}, report:{total_return:null,max_drawdown:null}, nav:[], positions:[], fills:[],orders:[],events:[],versions:[] };

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(paperApi.list).mockResolvedValue([account]);
  vi.mocked(paperApi.get).mockResolvedValue(account);
});

test("uses the server clock and never announces a pending settlement as saved", async () => {
  vi.mocked(paperApi.write).mockResolvedValue({status:"pending_settlement",reason:"PAPER_DATA_NOT_READY"});
  render(<PaperTrading />);
  await screen.findByRole("option", { name: "Example · USD" });
  fireEvent.change(screen.getByLabelText("paper.accounts"), { target: { value: "paper-1" } });
  fireEvent.click(await screen.findByRole("button", { name:"paper.advance" }));
  await waitFor(() => expect(paperApi.write).toHaveBeenCalledWith({ action:"settle",account_id:"paper-1" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("PAPER_DATA_NOT_READY");
  expect(screen.getByRole("status")).toHaveTextContent("paper.notSaved");
  expect(screen.queryByText("paper.saved")).not.toBeInTheDocument();
});

test("preserves configurable initial ledger and next-session selection", async () => {
  vi.mocked(paperApi.write).mockResolvedValue({ ...account });
  render(<PaperTrading />);
  fireEvent.change(screen.getByLabelText("paper.label"), { target: { value: "My simulated account" } });
  fireEvent.change(screen.getByLabelText("paper.start"), { target: { value: "next_session" } });
  fireEvent.change(screen.getByLabelText(/paper.cash/), { target: { value: "2500" } });
  fireEvent.click(screen.getByRole("button", { name: "paper.addPosition" }));
  fireEvent.change(screen.getByLabelText("paper.symbol"), { target: { value: "AAPL.US" } });
  fireEvent.change(screen.getByLabelText("paper.quantity"), { target: { value: "5" } });
  fireEvent.change(screen.getByLabelText("paper.cost"), { target: { value: "100" } });
  fireEvent.click(screen.getByRole("button", { name: "paper.create" }));
  await waitFor(() => expect(paperApi.write).toHaveBeenCalledWith({ action:"create",request_id:expect.any(String),label: "My simulated account",base_currency:"USD",start:"next_session",cash:"2500",positions:[{symbol:"AAPL.US",qty:5,avg_cost:100}] }));
});
