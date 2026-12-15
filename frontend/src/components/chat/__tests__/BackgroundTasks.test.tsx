import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { BackgroundTasks } from "../BackgroundTasks";

const { list, stop } = vi.hoisted(() => ({ list: vi.fn(), stop: vi.fn() }));
vi.mock("@/lib/api", () => ({
  api: { backgroundTasks: list, stopBackground: stop },
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
const task = {
  task_id: "abc",
  tool: "lookup",
  status: "running",
  started_at: Date.now() / 1000 - 75,
};

it("clears completed work even if an older request resolves late", async () => {
  let late!: (data: unknown) => void;
  list
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          late = resolve;
        }),
    )
    .mockResolvedValueOnce({ tasks: [task] })
    .mockResolvedValueOnce({ tasks: [] });
  const view = render(<BackgroundTasks sid="one" revision={0} />);
  view.rerender(<BackgroundTasks sid="one" revision={1} />);
  await screen.findByText(/lookup/);
  expect(screen.getByText("deskRun.elapsed.minutesSeconds")).toBeTruthy();
  view.rerender(<BackgroundTasks sid="one" revision={2} />);
  await waitFor(() => expect(screen.queryByText(/lookup/)).toBeNull());
  late({ tasks: [task] });
  await Promise.resolve();
  expect(screen.queryByText(/lookup/)).toBeNull();
});

it("retries a failed load and stops only the selected task", async () => {
  list
    .mockRejectedValueOnce(new Error())
    .mockResolvedValueOnce({ tasks: [task] })
    .mockResolvedValueOnce({ tasks: [] });
  stop.mockResolvedValueOnce({});
  render(<BackgroundTasks sid="two" revision={0} />);
  fireEvent.click(await screen.findByText("agent.taskRetry"));
  fireEvent.click(await screen.findByText("agent.taskStop"));
  expect(stop).toHaveBeenCalledWith("two", "abc");
  await waitFor(() => expect(screen.queryByText(/lookup/)).toBeNull());
});
