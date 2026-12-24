import { fireEvent, render, screen } from "@testing-library/react";
import i18n from "@/i18n";
import { QueuedInputs } from "../QueuedInputs";

it("omits internal strategy references from queued messages and preserves discard identity", () => {
  const onDiscard = vi.fn();
  render(<QueuedInputs inputs={[{ inputId: "in_internal", content: 'Simulate · run_id="20261219_internal"', status: "queued" }]}
    display={content => ({ content, meta: { attachment: { filename: "report.csv" } } })} onDiscard={onDiscard} />);
  expect(screen.getByText("Simulate")).toBeVisible();
  expect(screen.getByText("report.csv")).toBeVisible();
  expect(screen.queryByText(/20261219_internal/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: i18n.t("agent.queue.discard") }));
  expect(onDiscard).toHaveBeenCalledWith("in_internal");
});

it("keeps multiple filenames visible during delivery without offering discard", () => {
  render(<QueuedInputs inputs={[{ inputId: "files", content: "files", status: "delivering" }]}
    display={() => ({ content: "", meta: { attachments: [{ filename: "A.csv" }, { filename: "B.csv" }] } })} onDiscard={vi.fn()} />);
  expect(screen.getByText("A.csv")).toBeVisible();
  expect(screen.getByText("B.csv")).toBeVisible();
  expect(screen.queryByRole("button")).toBeNull();
});
