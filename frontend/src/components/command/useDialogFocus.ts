import { useLayoutEffect, useRef, type RefObject } from "react";

const stack: HTMLElement[] = [];
const selectors = "a[href],button,input,select,textarea,summary,[tabindex],[contenteditable=true]";
type FocusOptions = {
  initial?: RefObject<HTMLElement | null>;
  restore?: boolean;
};

/** Only the frontmost dialog handles Tab and Escape. The shell restores its own trigger. */
export function useDialogFocus(open: boolean, ref: RefObject<HTMLElement | null>, onClose: () => void,
  { initial, restore = false }: FocusOptions = {}) {
  const close = useRef(onClose);
  close.current = onClose;
  useLayoutEffect(() => {
    const panel = ref.current;
    if (!open || !panel) return;
    const opener = document.activeElement;
    if (panel.classList.contains("overlay-sheet") && opener instanceof HTMLElement &&
        opener !== document.body && !panel.contains(opener)) {
      const from = opener.getBoundingClientRect();
      const to = panel.getBoundingClientRect();
      if (from.width && from.height && to.width && to.height) {
        panel.style.transformOrigin = (from.left + from.width / 2 - to.left) + "px " +
          (from.top + from.height / 2 - to.top) + "px";
      }
    }
    const focusable = () => Array.from(panel.querySelectorAll<HTMLElement>(selectors))
      .filter(el => el.tabIndex >= 0 && !el.matches(":disabled, input[type=hidden]") &&
        !el.closest('[hidden],[inert],[aria-hidden="true"]') &&
        !el.closest("details:not([open]) > :not(summary)") &&
        getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden");
    const parent = stack[stack.length - 1];
    stack.push(panel);
    const items = focusable();
    const target = initial?.current;
    (target && items.includes(target) ? target : items[0] ?? panel).focus({ preventScroll: true });
    const cover = parent && !parent.contains(panel) && !parent.hasAttribute("inert");
    if (cover) parent.setAttribute("inert", "");
    const onKey = (event: KeyboardEvent) => {
      if (stack[stack.length - 1] !== panel || event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (!event.repeat) close.current();
        return;
      }
      if (event.key !== "Tab") return;
      const elements = focusable();
      const active = document.activeElement;
      if (!elements.includes(active as HTMLElement) ||
        active === (event.shiftKey ? elements[0] : elements[elements.length - 1])) {
        event.preventDefault();
        ((event.shiftKey ? elements[elements.length - 1] : elements[0]) ?? panel).focus();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      const wasTop = stack[stack.length - 1] === panel;
      stack.splice(stack.lastIndexOf(panel), 1);
      if (cover) parent.removeAttribute("inert");
      if (restore && wasTop && opener instanceof HTMLElement && opener.isConnected) {
        opener.focus({ preventScroll: true });
        // React may restore the disappearing panel's focus during the same commit.
        queueMicrotask(() => {
          if (opener.isConnected && stack[stack.length - 1] === parent &&
            (document.activeElement === document.body || panel.contains(document.activeElement))) {
            opener.focus({ preventScroll: true });
          }
        });
      }
    };
  }, [open, ref, initial, restore]);
}
