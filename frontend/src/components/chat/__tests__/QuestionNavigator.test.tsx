import { fireEvent, render, screen } from "@testing-library/react";
import i18n from "@/i18n";
import type { AgentMessage } from "@/types/agent";
import { QuestionNavigator } from "../QuestionNavigator";

it("searches readable questions without exposing strategy references and retains jump indices", () => {
  const onJump = vi.fn();
  const messages: AgentMessage[] = [
    { id: "a", type: "user", content: 'Simulate · run_id="20261219_internal"', timestamp: 0 },
    { id: "b", type: "answer", content: "Done", timestamp: 1 },
    { id: "c", type: "user", content: 'Compare {"period": 10}', timestamp: 2 },
  ];
  render(<QuestionNavigator messages={messages} onJump={onJump} />);
  fireEvent.click(screen.getByRole("button", { name: i18n.t("turn.jumpToPrompt") }));
  expect(screen.getByRole("button", { name: "1 Simulate" })).toBeVisible();
  expect(screen.queryByText(/20261219_internal/)).toBeNull();
  expect(screen.getByRole("button", { name: '2 Compare {"period": 10}' })).toBeVisible();
  const search = screen.getByRole("textbox", { name: i18n.t("turn.findQuestion") });
  fireEvent.change(search, { target: { value: "Simulate" } });
  fireEvent.keyDown(search, { key: "Enter" });
  expect(onJump).toHaveBeenCalledWith(0);
  expect(screen.getByRole("button", { name: i18n.t("turn.jumpToPrompt") })).toHaveFocus();
});
