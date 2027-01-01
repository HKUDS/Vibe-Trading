import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { safeGet, safeSet } from "@/lib/storage";

const key = "vibe.workspace.origin";

export function workspaceOrigin(input: string) {
  const value = input.trim();
  if (!/^https?:\/\/[^/?#@\\\s]+\/?$/i.test(value)) return;
  try {
    const url = new URL(value);
    if (url.protocol === "https:" || ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) return url.origin;
  } catch { /* Invalid server address. */ }
}

export default function Connect() {
  const { t } = useTranslation();
  const [saved] = useState(() => workspaceOrigin(safeGet(key) ?? ""));
  const [invalid, setInvalid] = useState(false);
  useEffect(() => {
    if (saved && location.hash !== "#change") location.replace(saved);
  }, [saved]);
  return (
    <main className="grid min-h-dvh place-items-center bg-background p-6 text-foreground">
      <form className="w-full max-w-sm space-y-5" onSubmit={event => {
        event.preventDefault();
        const origin = workspaceOrigin(String(new FormData(event.currentTarget).get("origin")));
        if (!origin) return setInvalid(true);
        safeSet(key, origin);
        location.replace(origin);
      }}>
        <img src="/favicon.svg" width="36" alt="Vibe-Trading" />
        <h1 className="text-xl font-semibold">{t("layout.openWorkspace")}</h1>
        <label className="block text-sm text-muted-foreground">
          {t("layout.workspaceHint")}
          <input name="origin" required dir="ltr" inputMode="url" autoCapitalize="none" autoComplete="off"
            spellCheck={false} defaultValue={saved} placeholder="https://research.example" aria-invalid={invalid}
            onChange={() => setInvalid(false)}
            className="mt-3 block w-full rounded-lg border bg-background p-3 text-base text-foreground" />
        </label>
        {invalid && <p role="alert" className="text-sm text-destructive">{t("layout.workspaceInvalid")}</p>}
        <button className="w-full rounded-lg bg-primary p-3 text-sm font-medium text-primary-foreground">{t("layout.openWorkspace")} →</button>
      </form>
    </main>
  );
}
