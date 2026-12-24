import { Search } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

export function SettingsSearch() {
  const { t } = useTranslation();
  const input = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [matches, setMatches] = useState<HTMLElement[]>([]);
  const term = query.trim().toLocaleLowerCase();

  // Read translated headings and explicit labels only. Never index form values.
  useEffect(() => {
    const root = input.current?.closest("[data-settings]");
    if (!root || !term) {
      setMatches([]);
      return;
    }
    const collect = () => {
      const labels = root.querySelectorAll<HTMLElement>("h2, [data-setting-label]");
      setMatches(Array.from(labels).filter(el => el.textContent?.toLocaleLowerCase().includes(term)));
    };
    collect();
    const observer = new MutationObserver(records => {
      if (records.some(r => !input.current?.parentElement?.contains(r.target))) collect();
    });
    observer.observe(root, { childList: true, subtree: true, characterData: true });
    return () => observer.disconnect();
  }, [term]);

  function select(item: HTMLElement) {
    setQuery("");
    for (let d = item.closest("details"); d; d = d.parentElement?.closest("details") ?? null) d.open = true;
    const control = item.closest("label")?.control;
    const target = control && !control.matches(":disabled") ? control : item;
    if (target.tabIndex < 0) target.tabIndex = -1;
    target.scrollIntoView?.({ block: "center" });
    target.focus({ preventScroll: true });
  }

  return <div className="relative mt-3 max-w-lg" onKeyDown={event => {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "Escape") { setQuery(""); input.current?.focus(); }
    if (event.key === "Enter" && event.target === input.current && matches[0]) {
      event.preventDefault();
      select(matches[0]);
    }
  }}>
    <Search aria-hidden className="pointer-events-none absolute start-3 top-3 size-4 text-muted-foreground" />
    <input ref={input} type="search" className="h-10 w-full rounded-lg border bg-background ps-9 pe-3 text-sm"
      aria-label={t("settings.findSetting")} placeholder={t("settings.findSetting")}
      value={query} onChange={event => setQuery(event.target.value)} />
    {term && <div className="mt-1 max-h-64 overflow-y-auto rounded-lg border bg-card p-1">
      {!matches.length && <p role="status" className="p-2 text-sm">{t("settings.noMatches")}</p>}
      {matches.map((item, index) => <button type="button" key={index} onClick={() => select(item)}
        className="block min-h-10 w-full rounded-md px-3 text-start text-sm hover:bg-muted">{item.textContent}</button>)}
    </div>}
  </div>;
}
