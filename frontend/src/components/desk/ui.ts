import type { TFunction } from "i18next";
import type en from "@/i18n/locales/en.json";

export const deskButton = "inline-flex min-h-10 items-center justify-center gap-2 rounded-md border bg-card px-3 py-2 text-sm font-medium hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary disabled:opacity-50 disabled:hover:bg-card";
export const deskPrimary = `${deskButton} border-primary bg-primary text-primary-foreground hover:bg-primary/90 disabled:hover:bg-primary`;
export const deskField = "min-h-10 w-full min-w-0 rounded-md border bg-background px-2.5 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary";
export const deskPage = "mx-auto w-full min-w-0 max-w-[100rem] space-y-5 px-3 py-5 sm:px-6 lg:py-8";

export function deskTemplateCopy(id: string, t: TFunction) {
  const name = id.replace(/^builtin\//, "");
  if (!/^[a-z0-9_]+$/.test(name)) return undefined;
  const key = `desk.templateCatalog.${name as keyof typeof en.desk.templateCatalog}` as const;
  const title = t(`${key}.title`, { defaultValue: "" });
  return title ? { title, description: t(`${key}.description`) } : undefined;
}
