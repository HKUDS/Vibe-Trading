import type { TFunction } from "i18next";
import type en from "@/i18n/locales/en.json";
import type { ApiError } from "@/lib/api";

const deskControl = "inline-flex min-h-10 items-center justify-center gap-2 rounded-md border px-3 py-2 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary";
export const deskButton = `${deskControl} bg-card hover:bg-muted disabled:opacity-50 disabled:hover:bg-card`;
export const deskPrimary = `${deskControl} border-primary bg-primary text-primary-foreground hover:bg-primary/90 disabled:cursor-not-allowed disabled:border-border disabled:bg-muted disabled:text-muted-foreground disabled:hover:bg-muted`;
export const deskField = "min-h-10 w-full min-w-0 rounded-md border bg-background px-2.5 py-2 text-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary";
export const deskPage = "mx-auto w-full min-w-0 max-w-[100rem] space-y-5 px-3 py-5 sm:px-6 lg:py-8";
export const deskDefinitionIdClass = "block break-all font-mono text-xs font-normal text-muted-foreground";

export type DeskErrorKey = ReturnType<typeof deskErrorKey>;

export function deskErrorKey(error: unknown) {
  const status = (error as Partial<ApiError> | undefined)?.status;
  switch (status) {
    case 0: return (error as ApiError).code === "request_timeout" ? "connection.requestTimeout" : "connection.requestFailed";
    case 400: return "desk.errors.invalidRequest";
    case 401: return "agent.authRequired";
    case 403: return "desk.errors.forbidden";
    case 404: return "desk.errors.notFound";
    case 409: return "desk.errors.conflict";
    case 422: return "desk.errors.invalidDefinition";
    case 429: return "desk.errors.rateLimit";
    default: return "desk.errors.requestFailed";
  }
}

export function deskTemplateCopy(id: string, t: TFunction) {
  const name = id.replace(/^builtin\//, "");
  if (!/^[a-z0-9_]+$/.test(name)) return undefined;
  const key = `desk.templateCatalog.${name as keyof typeof en.desk.templateCatalog}` as const;
  const title = t(`${key}.title`, { defaultValue: "" });
  return title ? { title, description: t(`${key}.description`) } : undefined;
}
