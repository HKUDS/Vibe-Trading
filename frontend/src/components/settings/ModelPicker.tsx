import { Check, ChevronDown } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";

interface ModelPickerProps {
  value: string;
  options: string[];
  labels?: Record<string, string>;
  onChange: (value: string) => void;
  onOpen?: () => void;
  ariaLabel: string;
  optionsAriaLabel: string;
}

export function ModelPicker({
  value,
  options,
  labels = {},
  onChange,
  onOpen,
  ariaLabel,
  optionsAriaLabel,
}: ModelPickerProps) {
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const rootRef = useRef<HTMLDivElement>(null);
  const listId = useId();
  const uniqueOptions = Array.from(new Set(options.filter(Boolean)));

  useEffect(() => {
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, []);

  useEffect(() => {
    if (open && activeIndex >= 0) {
      document.getElementById(`${listId}-${activeIndex}`)?.scrollIntoView?.({ block: "nearest" });
    }
  }, [open, activeIndex, listId]);

  const openList = () => {
    if (!open) onOpen?.();
    setOpen(true);
    setActiveIndex(uniqueOptions.indexOf(value));
  };

  const select = (model: string) => {
    onChange(model);
    setOpen(false);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (uniqueOptions.length === 0) return;
      if (!open) {
        openList();
        return;
      }
      const direction = event.key === "ArrowDown" ? 1 : -1;
      setActiveIndex((current) => {
        if (current < 0) return direction > 0 ? 0 : uniqueOptions.length - 1;
        return (current + direction + uniqueOptions.length) % uniqueOptions.length;
      });
      return;
    }
    if (event.key === "Enter" && open && activeIndex >= 0) {
      event.preventDefault();
      const activeModel = uniqueOptions[activeIndex];
      if (activeModel) select(activeModel);
    }
  };

  return (
    <div
      ref={rootRef}
      className="relative min-w-0 basis-full flex-1 sm:basis-auto"
      onBlur={event => {
        if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      }}
      onKeyDown={event => {
        if (event.key === "Escape" && open) {
          event.stopPropagation();
          setOpen(false);
        }
      }}
    >
      <div className="relative">
        <input
          value={value}
          onChange={(event) => {
            onChange(event.target.value);
            setActiveIndex(-1);
          }}
          onClick={openList}
          onFocus={openList}
          onKeyDown={onKeyDown}
          className="w-full rounded-md border bg-background py-2 ps-3 pe-10 text-sm outline-none transition focus:border-primary focus:ring-2 focus:ring-primary/20"
          role="combobox"
          aria-label={ariaLabel}
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={open && activeIndex >= 0 ? `${listId}-${activeIndex}` : undefined}
          spellCheck={false}
          autoCapitalize="none"
          required
        />
        <button
          type="button"
          onClick={() => open ? setOpen(false) : openList()}
          className="absolute inset-y-0 end-0 inline-flex w-10 items-center justify-center rounded-e-md text-muted-foreground transition hover:bg-muted/70 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary/40"
          aria-label={optionsAriaLabel}
          aria-expanded={open}
          aria-controls={listId}
        >
          <ChevronDown className={`h-4 w-4 transition-transform duration-150 ${open ? "rotate-180" : ""}`} />
        </button>
      </div>

      {open && uniqueOptions.length > 0 && (
        <div
          id={listId}
          role="listbox"
          aria-label={optionsAriaLabel}
          className="absolute z-50 mt-1.5 max-h-64 w-max min-w-full max-w-[min(32rem,90vw)] overflow-y-auto overflow-x-hidden rounded-md border bg-card p-1.5 shadow-lg ring-1 ring-black/5"
        >
          {uniqueOptions.map((model, index) => {
            const selected = model === value;
            const active = index === activeIndex;
            return (
              <button
                key={model}
                id={`${listId}-${index}`}
                type="button"
                role="option"
                tabIndex={-1}
                aria-selected={selected}
                onMouseEnter={() => setActiveIndex(index)}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => select(model)}
                className={`flex w-full items-center gap-3 rounded px-2.5 py-2 text-start text-sm transition-colors ${
                  active ? "bg-muted text-foreground" : "text-foreground hover:bg-muted/70"
                }`}
              >
                <span className="min-w-0 flex-1 whitespace-normal break-words font-medium">
                  {labels[model] ? <>{labels[model]} <span className="text-xs font-normal text-muted-foreground">({model})</span></> : model}
                </span>
                <Check className={`h-4 w-4 shrink-0 text-primary ${selected ? "opacity-100" : "opacity-0"}`} />
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
