import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

export function AnswerReader({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const body = useRef<HTMLDivElement>(null);
  const [sections, setSections] = useState<string[] | null>(null);
  useEffect(() => {
    const headings = body.current!.querySelectorAll("h1,h2,h3");
    setSections(headings.length >= 3 ? Array.from(headings, h => h.textContent ?? "") : null);
  }, [children]);
  return <>
    {sections && <details className="text-sm text-muted-foreground" onKeyDown={e => {
      if (e.key === "Escape") {
        e.currentTarget.open = false;
        e.currentTarget.querySelector("summary")?.focus();
      }
    }}>
      <summary className="cursor-pointer">{t("desk.playbook.reportSections")} · {sections.length}</summary>
      {sections.map((title, index) => <button key={index} type="button"
        className="block w-full break-words px-3 py-1 text-start hover:underline"
        onClick={e => {
          // Suspense can replace the original Markdown nodes after first paint.
          const heading = body.current?.querySelectorAll<HTMLElement>("h1,h2,h3")[index];
          if (!heading) return;
          e.currentTarget.closest("details")!.open = false;
          heading.tabIndex = -1;
          heading.focus({ preventScroll: true });
          heading.scrollIntoView({ block: "center", behavior: "instant" });
        }}>{title}</button>)}
    </details>}
    <div ref={body}>{children}</div>
  </>;
}
