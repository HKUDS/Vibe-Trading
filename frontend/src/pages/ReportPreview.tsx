import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { X } from "lucide-react";
import { DeskMarkdown } from "@/components/desk/DeskMarkdown";
import { api, type PublishedReport } from "@/lib/api";

interface Props {
  run: PublishedReport;
  part: "pdf" | "markdown";
  close: () => void;
}

export default function ReportPreview({ run, part, close }: Props) {
  const { t } = useTranslation();
  const dialog = useRef<HTMLDialogElement>(null);
  const [content, setContent] = useState<string | null>();
  useEffect(() => {
    dialog.current?.showModal();
    const controller = new AbortController();
    let url: string | undefined;
    setContent(undefined);
    async function read() {
      const file = await api.reportFile(run, part, controller.signal);
      if (controller.signal.aborted) return;
      if (part === "pdf") {
        if (await file.slice(0, 5).text() !== "%PDF-") throw new Error();
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(file.slice(0, file.size, "application/pdf"));
        setContent(url);
      } else {
        const text = await file.text();
        if (!controller.signal.aborted) setContent(text);
      }
    }
    read().catch(() => { if (!controller.signal.aborted) setContent(null); });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [run, part]);

  return <dialog ref={dialog} onClose={close} aria-label={t("reports.preview")}
    className="m-auto max-h-[90dvh] w-[min(94vw,48rem)] rounded-xl border bg-background text-foreground backdrop:bg-black/35">
    <header className="sticky top-0 flex items-center justify-between gap-3 border-b bg-background px-4">
      <h2 className="truncate font-medium">{run.run_id}{run.variant && ` / ${run.variant}`}</h2>
      <button type="button" aria-label={t("shell.close")} onClick={() => dialog.current?.close()} className="p-3"><X size={18} /></button>
    </header>
    <div className="overflow-auto p-5">
      {content === undefined ? <progress /> : !content ? <p role="alert">{t("reports.reload")}</p>
        : part === "pdf" ? <a href={content} target="_blank" rel="noopener noreferrer" className="underline">PDF ↗</a>
        : <article className="prose max-w-none break-words dark:prose-invert"><DeskMarkdown>{content}</DeskMarkdown></article>}
    </div>
  </dialog>;
}
