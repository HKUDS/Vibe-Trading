import { Check, FileImage, FileSpreadsheet, FileText, Loader2, RotateCw, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { UploadedAttachment } from "@/lib/attachments";
import { userError } from "@/lib/presentation/errors";

export interface DraftFile {
  id: number;
  filename: string;
  size: number;
  uploaded?: UploadedAttachment;
  failure?: { file: File; message: string };
}

function icon(name: string) {
  if (/\.(png|jpe?g|webp|gif|bmp|tiff)$/i.test(name)) return FileImage;
  return /\.(csv|tsv|xlsx?)$/i.test(name) ? FileSpreadsheet : FileText;
}

export function AttachmentTray({ files, locked, remove, retry }: {
  files: DraftFile[];
  locked: boolean;
  remove: (id: number) => void;
  retry: (id: number, file: File) => void;
}) {
  const { t, i18n } = useTranslation();
  if (!files.length) return null;
  return <ul aria-live="polite" className="flex max-h-[24dvh] flex-wrap gap-1.5 overflow-auto p-1">
    {files.map(({ id, filename, size, failure, uploaded }) => {
      const Icon = icon(filename);
      const mb = size >= 1024 * 1024;
      const amount = size / (mb ? 1024 * 1024 : 1024);
      const bytes = size < 1024 ? size.toLocaleString(i18n.language) + " B" : amount.toLocaleString(i18n.language, {maximumFractionDigits: 1}) + (mb ? " MB" : " KB");
      return <li key={id} className={`workspace-arrive flex min-w-0 max-w-full items-center gap-2 rounded-xl border bg-card py-1 ps-2 pe-1 ${failure ? "border-destructive/50" : ""}`}>
        <Icon className="size-5 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0 max-w-52 flex-1">
          <bdi title={filename} className="block truncate text-xs font-medium">{filename}</bdi>
          <div className="flex items-center gap-1 text-[11px] tabular-nums text-muted-foreground">
            <bdi>{bytes}</bdi>
            {uploaded ? <Check className="size-3" aria-label={t("agent.uploaded", {filename})} /> :
              !failure && <><Loader2 aria-hidden className="size-3 motion-safe:animate-spin" />{t("agent.uploading")}</>}
          </div>
          {failure && <div role="alert" className="break-words [overflow-wrap:anywhere] text-xs text-destructive">{userError(failure.message, t("agent.uploadFileFailed"))}</div>}
        </div>
        {failure && <button type="button" className="flex size-11 shrink-0 items-center justify-center rounded-lg hover:bg-muted focus-visible:outline-primary disabled:opacity-50" disabled={locked}
          aria-label={t("messageBubble.retry") + " · " + filename} onClick={() => retry(id,failure.file)}>
          <RotateCw aria-hidden className="size-4" />
        </button>}
        <button type="button" className="flex size-11 shrink-0 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-destructive focus-visible:outline-primary disabled:opacity-50"
          disabled={locked} aria-label={t("agent.removeAttachment", {filename})} onClick={() => remove(id)}>
          <X aria-hidden className="size-4" />
        </button>
      </li>;
    })}
  </ul>;
}
