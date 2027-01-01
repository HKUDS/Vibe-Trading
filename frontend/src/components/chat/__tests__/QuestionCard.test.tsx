import { fireEvent, render, screen } from "@testing-library/react";
import i18n from "@/i18n";
import { QuestionCard } from "../QuestionCard";

it("associates the free-text answer with its question and preserves answer handling", () => {
  const onAnswer = vi.fn();
  render(<QuestionCard questionId="q1" prompt="Which period?" options={["One year"]} onAnswer={onAnswer} />);
  expect(screen.getByRole("region", { name: "Which period?" })).toBeVisible();
  const input = screen.getByRole("textbox", { name: i18n.t("agent.answerPlaceholder") });
  expect(input).toHaveAccessibleDescription("Which period?");
  fireEvent.click(screen.getByRole("button", { name: "One year" }));
  expect(onAnswer).toHaveBeenLastCalledWith("One year");
  fireEvent.change(input, { target: { value: "  Two years  " } });
  fireEvent.submit(input.closest("form")!);
  expect(onAnswer).toHaveBeenLastCalledWith("Two years");
});
