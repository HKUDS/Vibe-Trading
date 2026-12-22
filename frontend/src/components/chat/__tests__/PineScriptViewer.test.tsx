import { toast } from "sonner";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { PineScriptViewer } from "../PineScriptViewer";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

describe("PineScriptViewer", () => {
  it("renders an accessible portal dialog and restores focus after Escape closes it", () => {
    const trigger = document.createElement("button");
    document.body.appendChild(trigger);
    trigger.focus();
    const onClose = vi.fn();

    const { container, unmount } = render(
      <PineScriptViewer code="strategy('test')" onClose={onClose} />,
    );

    const dialog = screen.getByRole("dialog", { name: "pineViewer.pineScript" });
    expect(container).not.toContainElement(dialog);
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(screen.getByRole("button", { name: "layout.cancel" })).toHaveFocus();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);

    unmount();
    expect(trigger).toHaveFocus();
    trigger.remove();
  });
});

it("does not claim success if fallback copying fails and restores focus", async () => {
  const original = Object.getOwnPropertyDescriptor(document, "execCommand");
  const error = vi.spyOn(toast, "error").mockImplementation(() => 0);
  try {
    vi.stubGlobal("navigator", { clipboard: undefined });
    Object.defineProperty(document, "execCommand", { configurable: true, value: () => false });
    render(<PineScriptViewer code="plot(close)" onClose={vi.fn()} />);
    const button = screen.getByRole("button", { name: "pineViewer.copy" });
    button.focus();
    await act(async () => { fireEvent.click(button); });
    expect(button).toHaveFocus();
    expect(screen.queryByText("pineViewer.copied")).toBeNull();
    expect(error).toHaveBeenCalledWith("messageBubble.copyFailed");
    expect(document.querySelector("textarea")).toBeNull();
  } finally {
    vi.unstubAllGlobals();
    if (original) Object.defineProperty(document, "execCommand", original);
    else Reflect.deleteProperty(document, "execCommand");
    error.mockRestore();
  }
});
