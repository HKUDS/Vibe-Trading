import { useEffect, useRef } from "react";
import { CircleHelp } from "lucide-react";
import { Link, useLocation } from "react-router";
import { useTranslation } from "react-i18next";
import { isNavigationActive, NAVIGATION_ITEMS } from "./navigation";

export function PageHelp({ rail = false }: { rail?: boolean }) {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const help = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const el = help.current;
    if (!el) return;
    function outside(event: PointerEvent) {
      if (el?.open && !el.contains(event.target as Node)) el.open = false;
    }
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape" && el?.open) {
        el.open = false;
        el.querySelector("summary")?.focus();
      }
    }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [pathname]);
  const item = NAVIGATION_ITEMS.find((entry) => isNavigationActive(entry.to, pathname));
  if (!item || item.id === "agent") return null;
  const label = t("navigation.howTo", { feature: t(item.id === "desk" ? "desk.title" : `layout.${item.id}`) });
  return (
    <div className={rail ? "relative z-30" : "relative z-30 ms-auto shrink-0"}>
      <details ref={help} key={pathname} className="group">
        <summary title={label} className={`${rail ? "rail-control" : "flex size-11 items-center justify-center rounded-md hover:bg-muted"} cursor-pointer list-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring group-open:bg-muted [&::-webkit-details-marker]:hidden`}>
          <CircleHelp className="h-4 w-4" aria-hidden="true" />
          <span className="sr-only">{label}</span>
        </summary>
        <div className={`workspace-arrive ${rail ? "fixed start-3 bottom-16" : "absolute end-0 top-full mt-2"} max-h-[70dvh] w-80 overflow-y-auto max-w-[calc(100vw-2rem)] space-y-2 rounded-xl border border-border/70 bg-popover p-4 text-sm leading-relaxed text-popover-foreground shadow-lg`}>
          <p>{t(item.id === "desk" ? "desk.description" : `navigation.descriptions.${item.id}`)}</p>
          <p className="text-muted-foreground">{t(item.id === "desk" ? "desk.choose" : `navigation.instructions.${item.id}`)}</p>
          {item.id === "reports" && <Link to="/" className="inline-flex min-h-11 items-center text-primary underline underline-offset-2">{t("navigation.startResearch")}</Link>}
        </div>
      </details>
    </div>
  );
}
