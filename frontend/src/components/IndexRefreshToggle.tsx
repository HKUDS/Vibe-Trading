import { create } from "zustand";
import { useTranslation } from "react-i18next";
import { safeGet, safeSet } from "@/lib/storage";

const key = "vibe-index-refresh";
const read = () => safeGet(key) !== "off";
export const useIndexRefresh = create<boolean>(() => read());

window.addEventListener("storage", event => {
  if (event.key === key || event.key === null) useIndexRefresh.setState(read());
});

export function IndexRefreshToggle() {
  const { t } = useTranslation();
  const auto = useIndexRefresh();
  function toggle() {
    safeSet(key, auto ? "off" : "on");
    useIndexRefresh.setState(!auto);
  }
  return (
    <button type="button" aria-pressed={auto} onClick={toggle}
      className="flex items-center gap-1.5 rounded-lg px-2 py-2 text-xs hover:bg-accent aria-pressed:text-foreground">
      <span aria-hidden="true" className={"flex h-3.5 w-6 rounded-full p-0.5 " + (auto ? "justify-end bg-primary" : "bg-muted-foreground/35")}>
        <span className="size-2.5 rounded-full bg-background"/>
      </span>{t("studio.auto")}
    </button>
  );
}
