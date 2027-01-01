import { useRef, useState } from "react";
import { ArrowUpRight, BookOpen, ChevronRight, Settings2, X } from "lucide-react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { useSessionsStore } from "@/stores/sessions";
import { FEATURED, QUICK_ACTIONS, Suggestions } from "./WelcomeScreen";
import "./phone-welcome.css";

const actionLabels = ["mobile.research", "mobile.backtest", "mobile.review"] as const;

export function PhoneWelcome({ onExample, newChat }: { onExample: (prompt: string) => void; newChat: boolean }) {
  const { t, i18n } = useTranslation();
  const sessions = useSessionsStore(s => s.sessions);
  const [all, setAll] = useState(false);
  const [library, setLibrary] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const recent = newChat && sessions.length > 0;
  const date = new Intl.DateTimeFormat(i18n.language, { month: "short", day: "numeric" });
  const openExamples = () => {
    setLibrary(true);
    dialog.current?.showModal();
  };
  return (
    <div className="phone-welcome">
      <h1 className="phone-intro">{t("welcome.researchQuestion")}</h1>
      <div className="phone-actions" role="group" aria-label={t("welcome.quickActions")}>
        {QUICK_ACTIONS.map(({ icon, promptKey, titleKey }, index) => (
          <button type="button" key={titleKey} aria-label={t(titleKey)} onClick={() => onExample(t(promptKey))}>
            {icon}{t(actionLabels[index])}
          </button>
        ))}
        <button type="button" onClick={openExamples} aria-haspopup="dialog">
          <BookOpen aria-hidden="true" />{t("mobile.examples")}
        </button>
      </div>
      <section aria-labelledby="phone-research-heading">
        <div className="flex min-h-11 items-center justify-between gap-2">
          <h2 id="phone-research-heading" className="text-[15px] font-semibold">{t(recent ? "mobile.recent" : "welcome.featured")}</h2>
          {recent && sessions.length > 3 && (
            <button type="button" className="flex min-h-11 items-center gap-1 text-[13px] text-muted-foreground"
              aria-expanded={all} onClick={() => setAll(value => !value)}>
              {t(all ? "layout.collapse" : "mobile.all")}<ChevronRight size={14} className={all ? "-rotate-90" : "rtl:rotate-180"} />
            </button>
          )}
        </div>
        {recent ? sessions.slice(0, all ? sessions.length : 3).map(session => {
          const updated = Date.parse(session.updated_at || session.created_at || "");
          return (
            <Link className="phone-suggestion" key={session.session_id} to={`/agent?session=${encodeURIComponent(session.session_id)}`}>
              <span className="truncate"><bdi>{session.title || session.session_id.slice(0, 16)}</bdi></span>
              {Number.isFinite(updated) && <time>{date.format(updated)}</time>}
            </Link>
          );
        }) : FEATURED.map(({example}) => (
          <button type="button" key={example} className="phone-suggestion" onClick={() => onExample(t(`welcome.examples.${example}Prompt`))}>
            <span>{t(`welcome.examples.${example}`)}</span><ArrowUpRight size={17} className="rtl:-scale-x-100" />
          </button>
        ))}
      </section>
      {!recent && (
        <Link to="/settings#setup" className="phone-setup"><Settings2 size={15} />{t("setup.title")}</Link>
      )}
      <dialog className="phone-library" ref={dialog} onClose={() => setLibrary(false)} aria-label={t("welcome.browseAllExamples")}
        onClick={e => { if (e.target === e.currentTarget) dialog.current?.close(); }}>
        <div>
          <div className="sticky top-0 z-10 flex items-center justify-between border-b bg-card ps-4 pe-1 font-semibold">
            {t("welcome.browseAllExamples")}
            <button type="button" className="grid size-11 place-items-center" aria-label={t("navigation.close")}
              onClick={() => dialog.current?.close()}><X size={19} /></button>
          </div>
          {library && <Suggestions libraryOnly onExample={prompt => { dialog.current?.close(); onExample(prompt); }} />}
        </div>
      </dialog>
    </div>
  );
}
