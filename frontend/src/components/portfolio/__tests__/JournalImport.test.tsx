import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { JournalImport } from "../JournalImport";
import { api, personalApi } from "@/lib/api";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("@/lib/api", () => ({
  api: { uploadFile: vi.fn() },
  personalApi: { list: vi.fn(), execute: vi.fn() },
}));

const latest = {
  version: "previous", source_id: "source", through: "2025-12-30", market: "us",
  model: null, run_id: null, quarters: [],
};

function prepare() {
  vi.resetAllMocks();
  vi.mocked(api.uploadFile).mockResolvedValue({ status: "ok", filename: "data.csv", file_path: "uploads/handle.csv" });
  vi.mocked(personalApi.execute).mockResolvedValue({ version: "saved" });
  vi.mocked(personalApi.list).mockResolvedValue([{ ...latest, version: "saved" }]);
  const saved = vi.fn();
  render(<JournalImport latest={latest} busy={false} onBusy={vi.fn()} onSaved={saved} />);
  fireEvent.click(screen.getByText(/portfolio.imports.import ·/));
  fireEvent.change(screen.getByLabelText("paper.file"), { target: { files: [new File(["test"], "data.csv")] } });
  fireEvent.change(screen.getByLabelText("paper.opening"), { target: { value: "0" } });
  fireEvent.change(screen.getByLabelText("paper.through"), { target: { value: "2025-12-31" } });
  return { saved, submit: () => fireEvent.submit(screen.getByLabelText("paper.file").closest("form")!) };
}

it("only imports after submit, pins a correction and selects its returned version", async () => {
  const { saved, submit } = prepare();
  fireEvent.change(screen.getByLabelText("paper.mode"), { target: { value: "fork" } });
  fireEvent.click(screen.getByText("+ paper.transfers"));
  fireEvent.change(screen.getByLabelText("paper.date"), { target: { value: "2025-12-15" } });
  fireEvent.change(screen.getByLabelText("paper.symbol"), { target: { value: "aapl.us" } });
  fireEvent.change(screen.getByLabelText("paper.quantity"), { target: { value: "-5" } });
  expect(api.uploadFile).not.toHaveBeenCalled();
  submit();
  await waitFor(() => expect(saved).toHaveBeenCalledWith(expect.any(Array), "saved"));
  expect(personalApi.execute).toHaveBeenCalledTimes(1);
  expect(personalApi.execute).toHaveBeenCalledWith({
    action: "import", source_id: "source", reconcile_from: "previous", cash: "0",
    through: "2025-12-31", journal_path: "uploads/handle.csv", initial: [], flows: {},
    transfers: { "2025-12-15": { "AAPL.US": -5 } }, hk_lot_sizes: {},
  });
});

it("rejects duplicate flow dates before uploading and preserves signed cash", async () => {
  const { submit } = prepare();
  fireEvent.click(screen.getByText("+ paper.flows"));
  fireEvent.click(screen.getByText("+ paper.flows"));
  for (const el of screen.getAllByLabelText("paper.date")) fireEvent.change(el, { target: { value: "2025-12-15" } });
  for (const el of screen.getAllByLabelText("paper.cash")) fireEvent.change(el, { target: { value: "-1.25" } });
  submit();
  expect(await screen.findByRole("alert")).toHaveTextContent("paper.journalRows");
  expect(api.uploadFile).not.toHaveBeenCalled();
  fireEvent.click(screen.getAllByText("paper.remove")[1]);
  submit();
  await waitFor(() => expect(personalApi.execute).toHaveBeenCalledTimes(1));
  const body = vi.mocked(personalApi.execute).mock.calls[0][0];
  expect(body.flows).toEqual({ "2025-12-15": "-1.25" });
  expect(body).not.toHaveProperty("source_id");
});

it("distinguishes a saved journal from a failed refresh", async () => {
  const { submit, saved } = prepare();
  vi.mocked(personalApi.list).mockRejectedValueOnce(new Error("private-detail"));
  submit();
  expect(await screen.findByRole("alert")).toHaveTextContent("paper.journalRefresh");
  expect(personalApi.execute).toHaveBeenCalledOnce();
  expect(saved).not.toHaveBeenCalled();
});
