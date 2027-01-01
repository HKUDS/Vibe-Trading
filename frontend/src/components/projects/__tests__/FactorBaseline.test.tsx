import { fireEvent, render, screen } from "@testing-library/react";
import i18n from "@/i18n";
import type { ProjectIdea } from "@/lib/api";
import { ExtensionEditor } from "../ResearchExtensions";

beforeAll(async () => {
  await i18n.changeLanguage("en");
});

const idea = { idea_id: "idea_1", project_id: "prj_1", instruments: ["AAPL.US"] } as ProjectIdea;

it("selects a declared expression as baseline without entering an internal ID", () => {
  const change = vi.fn();
  const form = {
    base: ["alpha101_012"], candidates: ["alpha101_101"], budget: 2, holdout_bars: 4,
    formulas: [
      { field: "close", operator: "rank", window: 1, scale: 1 },
      { field: "volume", operator: "ts_mean", window: 5, scale: 2 },
    ],
  };
  const view = render(<ExtensionEditor mode="factorSearch" form={form} idea={idea} history={[]}
    change={change} fail={vi.fn()} />);
  const ranking = screen.getByRole("button", { name: /Base · rank\(/ });
  expect(ranking).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(ranking);
  expect(change).toHaveBeenCalledWith({ ...form, base: ["local:formula0"] });
  expect(form.base).toEqual(["alpha101_012"]);
  view.rerender(<ExtensionEditor mode="factorSearch" form={{ ...form, base: ["local:formula0"] }}
    idea={idea} history={[]} change={change} fail={vi.fn()} />);
  expect(screen.getByRole("button", { name: /Base · rank\(/ })).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(screen.getByRole("button", { name: /Base · ts_mean\(/ }));
  expect(change).toHaveBeenLastCalledWith({ ...form, base: ["local:formula1"] });
  view.rerender(<ExtensionEditor mode="factorSearch" form={{ ...form, base: ["local:formula1"] }}
    idea={idea} history={[]} change={change} fail={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: /Factor formulas/ }));
  expect(change).toHaveBeenLastCalledWith({
    ...form, base: ["local:formula1"],
    formulas: [...form.formulas, { operator: "ts_mean", field: "close", window: 2, scale: 1 }],
  });
});

it("keeps a resumed search's frozen baseline uneditable", () => {
  render(<ExtensionEditor mode="factorSearch" form={{ resume: "note_head_r1", budget: 2 }}
    idea={idea} history={[]} change={vi.fn()} fail={vi.fn()} />);
  expect(screen.queryByRole("button", { name: /Base ·/ })).not.toBeInTheDocument();
});
