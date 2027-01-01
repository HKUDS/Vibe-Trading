import { useEffect, useRef, useState, type FormEvent } from "react";
import { Bell, Plus, Send, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router";
import type en from "@/i18n/locales/en.json";
import { request } from "@/lib/api";

type Label = keyof typeof en.notices;
export type Target = { ref: string; channel: string; label: string; test_accepted?: boolean; route_ready?: boolean; send_only: boolean };
type Rule = { scope: string; targets: string[]; mode: string; timezone: string; hour: number; language: string };
type Delivery = { id: string; channel: string; state: Label; error: Label | null; confirmed: number; ref: string; due: number; updated: number };
type Item = { id: string; source: Label; resource: string; kind: Label; occurred: number; processed: boolean; deliveries: Delivery[];
  result_available?: boolean; result_type?: "task" | "result" | "account" | null };
type Feed = {
  targets: Target[]; rules: Rule[]; items: Item[]; pending: number; oldest: number | null;
  has_more: boolean;
  host: { online: boolean; errors: string[]; last_pass: number | null };
};
const field = "min-w-0 rounded-md border bg-background px-2 py-1.5 text-sm focus:ring-2 focus:ring-primary/30";
const button = "inline-flex items-center justify-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-50";
const base = "/api/notifications";
const pageSize = 30;
const categories = ["research", "attention", "settlement"] as const;

function targetName(target: Target, targets: Target[]) {
  const peers = targets.filter(x => x.ref !== target.ref && x.label.trim() === target.label.trim());
  if (!peers.length) return target.label;
  // Use only the public reference. Keep the suffix short unless it collides.
  let length = 8;
  while (length < target.ref.length && peers.some(x => x.ref.slice(-length) === target.ref.slice(-length))) {
    length++;
  }
  return target.label + " · #" + target.ref.slice(-length);
}

function useFeed(open: boolean) {
  const [data, setData] = useState<Feed & { offset: number }>();
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  const [revision, refresh] = useState(0);
  const [notice, setNotice] = useState<Label>();
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    let timer: number;
    async function load() {
      try {
        if (!document.hidden) {
          const path = offset ? `${base}?offset=${offset}` : base;
          const next = await request<Feed>(path, { signal: controller.signal });
          if (!controller.signal.aborted) {
            if (offset && !next.items.length) {
              setOffset(Math.max(0, offset - pageSize));
            } else {
              setData({ ...next, offset });
            }
            setError(false);
          }
        }
      } catch {
        if (!controller.signal.aborted) setError(true);
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(load, 7000);
      }
    }
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [open, revision, offset]);

  function goTo(next: number) {
    setNotice(undefined);
    setError(false);
    setOffset(next);
    if (next === offset) refresh(n => n + 1);
  }

  async function change(path: string, body: unknown = {}, method = "POST") {
    if (busy) return false;
    setBusy(true);
    try {
      await request(base + path, { method, body: JSON.stringify(body) });
      setNotice(path.startsWith("/test/") || path.startsWith("/retry/") ? "queued" : "saved");
      refresh(n => n + 1);
      return true;
    } catch {
      setNotice("writeError");
      return false;
    } finally {
      setBusy(false);
    }
  }
  return { data, error, busy: busy || (!!data && data.offset !== offset && !error), change, notice, goTo };
}
type Model = ReturnType<typeof useFeed>;

function Result({ model }: { model: Model }) {
  const { t } = useTranslation();
  return <div role="status" className="text-xs text-muted-foreground">
    {model.error ? t("notices.loadError") : model.notice ? t(`notices.${model.notice}`) : null}
  </div>;
}

function OpenResult({ item }: { item: Item }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [opening, setOpening] = useState(false);
  const [openError, setOpenError] = useState(false);
  const active = useRef(true);
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  return <>
    <button type="button" className="text-primary underline disabled:opacity-50" disabled={opening}
      onClick={async () => {
        setOpening(true);
        setOpenError(false);
        try {
          const { href } = await request<{ href: string }>(`${base}/events/${encodeURIComponent(item.id)}/result`);
          // Only routes owned by these result viewers may leave this panel.
          if (!/^(\/desk\/runs\/[A-Za-z0-9_-]+|\/agent\?session=[A-Za-z0-9_-]+|\/paper-trading\?account=[A-Za-z0-9_-]+|\/scheduled\?task=[A-Za-z0-9_-]+|\/scheduled\?job=[A-Za-z0-9_-]+&created=\d+)$/.test(href)) {
            throw new Error("Invalid result route");
          }
          if (active.current) navigate(href);
        } catch {
          if (active.current) setOpenError(true);
        } finally {
          if (active.current) setOpening(false);
        }
      }}>{t(item.result_type === "account" ? "paper.snapshot" : item.result_type === "task" ? "notices.openTask" : "notices.openResult")}</button>
    {openError && <p role="alert" className="text-destructive">{t("notices.openError")}</p>}
  </>;
}

function History({ model, limit, labels }: { model: Model; limit?: number; labels?: Record<string, string> }) {
  const { t, i18n } = useTranslation();
  const { data, change, busy, goTo } = model;
  if (!data) return null;
  const { offset } = data;
  const when = (value: number) => new Date(value * 1000).toLocaleString(i18n.language);
  const closedReview = (item: Item) => item.source === "inbox" && item.kind === "review" && !item.result_available;
  return <div className="space-y-2 text-xs">
    <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground">
      <span className={data.host.online ? "text-emerald-700 dark:text-emerald-400" : "text-destructive"}>
        {t(data.host.online ? "notices.online" : "notices.offline")}
      </span>
      <span>{t("notices.pending")} · {data.pending}</span>
      {!!data.host.last_pass && <span>{t("setup.last")} · {when(data.host.last_pass)}</span>}
      {data.oldest && <span>{t("notices.oldest")} · {when(data.oldest)}</span>}
      {data.host.errors.length > 0 && <span className="text-destructive">{t("notices.loadError")} {data.host.errors.join(", ")}</span>}
    </div>
    <Result model={model} />
    {data.items.length === 0 ? <p className="text-muted-foreground">{t("notices.empty")}</p> :
      <ol key={offset} className="max-h-80 divide-y overflow-auto">
        {data.items.slice(0, limit).map(item => <li key={item.id} className="grid gap-2 py-2 sm:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <div className="min-w-0">
            <div className="font-medium">
              {(item.source === "inbox" && item.result_available && labels?.[item.resource]) || t(`notices.${item.source}`)}
              {closedReview(item) ? <> · {t("inbox.expired")}</> :
                item.kind !== "test" && <> · {t(`notices.${item.kind}`)}</>}
            </div>
            <div className="mt-1 break-all text-muted-foreground">
              {(!labels || item.source !== "inbox" || item.deliveries.length > 0) &&
                <><bdi>#{item.id.slice(0,8)}</bdi> · </>}{when(item.occurred)}
            </div>
            {item.result_available ? <OpenResult item={item} />
              : item.source !== "test" && !closedReview(item) && <span className="text-muted-foreground">{t("notices.resultUnavailable")}</span>}
          </div>
          <div className="space-y-1">
            {item.deliveries.length === 0 && <span className="text-muted-foreground">{t(item.processed ? "scheduled.proposalInApp" : "notices.checkingRules")}</span>}
            {item.deliveries.map(d => {
              const risk = ["unknown", "partial"].includes(d.state);
              const target = data.targets.find(x => x.ref === d.ref);
              return <div key={d.id} className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span className="break-all">{target ? targetName(target, data.targets) : d.channel}</span>
                <span className={risk || d.error ? "text-destructive" : "text-muted-foreground"}>
                  {t(`notices.${d.state}`)}
                  {d.state === "partial" && d.confirmed > 0 && <> · {t("notices.confirmedParts")} {d.confirmed}</>}
                  {d.error && d.error !== d.state && <> · {t(`notices.${d.error}`)}</>}
                  {d.state === "pending" && <> · {when(d.due)}</>}
                </span>
                {(risk || d.state === "failed") && <button type="button" className={button} disabled={busy}
                  onClick={() => {
                    if (!risk || window.confirm(t("notices.duplicate")))
                      void change("/retry/" + d.id, { confirm_duplicate: risk });
                  }}>{t("notices.resend")}</button>}
              </div>;
            })}
          </div>
        </li>)}
      </ol>}
    {limit === undefined && (offset > 0 || data.has_more) && <div className="flex items-center justify-between gap-2">
      <button type="button" className={button} disabled={busy || !offset}
        onClick={() => goTo(Math.max(0, offset - pageSize))}>{t("reports.previous")}</button>
      <bdi>{offset + 1}–{offset + data.items.length}</bdi>
      <button type="button" className={button} disabled={busy || !data.has_more}
        onClick={() => goTo(offset + pageSize)}>{t("reports.next")}</button>
    </div>}
  </div>;
}

function Preference({ scope, model }: { scope: string; model: Model }) {
  const { t, i18n } = useTranslation();
  const { data, change, busy } = model;
  const initial = data?.rules.find(r => r.scope === scope);
  const [mode, setMode] = useState(initial?.mode ?? (scope.includes(":") ? "inherit" : "off"));
  const [refs, setRefs] = useState(initial?.targets ?? []);
  const [hour, setHour] = useState(initial?.hour ?? 8);
  const timezone = initial?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone ?? "UTC";
  const active = mode === "instant" || mode === "daily";
  const selected = data?.targets.filter(t => refs.includes(t.ref)).map(t => t.ref) ?? [];
  return <div className="flex flex-wrap items-center gap-3">
    <select className={field} value={mode} aria-label={t("notices.frequency")} onChange={e => setMode(e.target.value)}>
      {scope.includes(":") && <option value="inherit">{t("notices.inherit")}</option>}
      <option value="off">{t("scheduled.proposalInApp")}</option>
      <option value="instant">{t("notices.instant")}</option>
      <option value="daily">{t("notices.daily")}</option>
    </select>
    {mode === "daily" && <label className="flex items-center gap-2 text-xs">
      <select aria-label={t("notices.daily")} className={field} value={hour} onChange={e => setHour(Number(e.target.value))}>
        {Array.from({ length: 24 }, (_, h) => <option value={h} key={h}>{String(h).padStart(2, "0")}:00</option>)}
      </select>{timezone}
    </label>}
    {active && data?.targets.map(item => <label className="flex min-w-0 items-center gap-2 break-all text-sm" key={item.ref}>
      <input type="checkbox" checked={refs.includes(item.ref)}
        onChange={e => setRefs(e.target.checked ? [...refs, item.ref] : refs.filter(x => x !== item.ref))} />
      {targetName(item, data.targets)} · {item.channel}
    </label>)}
    {active && !data?.targets.length && <span className="text-xs text-muted-foreground">{t("notices.add")}</span>}
    <button type="button" className={button + " ms-auto"} disabled={busy || (active && !selected.length)}
      onClick={() => void change("/rules", { scope, mode, targets: active ? selected : [], hour, timezone,
        language: initial?.language ?? i18n.resolvedLanguage ?? "en" })}>{t("settings.save")}</button>
  </div>;
}

export function NotificationSettings({ onChanged }: { onChanged?: () => void }) {
  const { t } = useTranslation();
  const model = useFeed(true);
  const { data, busy, change } = model;
  const previous = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!data) return;
    // Ignore delivery history and poll timestamps. Only setup inputs matter.
    const current = JSON.stringify([
      data.targets.map(t => [t.ref, t.channel, t.send_only, t.route_ready, t.test_accepted]),
      data.host.online, data.host.errors,
    ]);
    if (previous.current !== undefined && previous.current !== current) onChanged?.();
    previous.current = current;
  }, [data, onChanged]);
  const [add, setAdd] = useState(false);
  const [channel, setChannel] = useState("telegram");
  const [scope, setScope] = useState("research");
  const [expanded, setExpanded] = useState(false);
  const loaded = Boolean(data);
  useEffect(() => {
    if (loaded && window.location.hash === "#notifications") {
      document.getElementById("notifications")?.scrollIntoView?.({ block: "start" });
    }
  }, [loaded]);
  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    if (await change("/targets", { channel, target: form.get("target"), label: form.get("label"),
        send_only: channel !== "feishu" && form.has("direct") })) setAdd(false);
  }
  const tasks = new Map<string, string>();
  // Keep an unsaved selection available if polling or paging moves its event.
  if (scope.includes(":")) tasks.set(scope, scope);
  for (const rule of data?.rules ?? []) {
    if (rule.scope.includes(":")) tasks.set(rule.scope, rule.scope);
  }
  for (const item of data?.items ?? []) {
    if (item.source === "test") continue;
    const key = item.source + ":" + item.resource;
    if (!tasks.has(key) || tasks.get(key) === key) {
      tasks.set(key, t(`notices.${item.source}`) + " · #" + item.id.slice(0, 8));
    }
  }
  return <section id="notifications" className="scroll-mt-6 space-y-4 rounded-lg border bg-card p-5 shadow-sm">
    <header className="flex flex-wrap items-center gap-2">
      <Bell className="size-4 text-primary" />
      <h2 className="me-auto text-base font-semibold">{t("notices.title")}</h2>
      <button type="button" className={button} onClick={() => setAdd(!add)} aria-expanded={add}>
        <Plus className="size-3.5"/>{t("notices.add")}
      </button>
    </header>
    <p className="text-sm text-muted-foreground">{t("notices.help")}</p>
    {add && <form onSubmit={create} className="flex flex-wrap items-center gap-2 bg-muted/30 p-3">
      <select value={channel} aria-label={t("scheduled.deliveryChannelLabel")} className={field} onChange={e => setChannel(e.target.value)}>
        {["telegram", "discord", "email", "feishu"].map(c => <option key={c} value={c}>{c}</option>)}
      </select>
      <input name="label" required maxLength={128} className={field + " flex-1 basis-32"} placeholder={t("notices.alias")} aria-label={t("notices.alias")} />
      <input name="target" type={channel === "email" ? "email" : "text"} required maxLength={512}
        className={field + " flex-1 basis-48"} placeholder={t("scheduled.deliveryTargetPlaceholder")} aria-label={t("scheduled.deliveryTargetLabel")} />
      <button className={button} disabled={busy}>{t("settings.save")}</button>
      {channel !== "feishu" && <label className="flex w-full items-center gap-2 text-xs">
        <input type="checkbox" name="direct" />{t("notices.sendOnly")}
      </label>}
    </form>}
    {data && <>
      <ul className="divide-y">
        {data.targets.map(target => <li className="flex flex-wrap items-center gap-2 py-2 text-sm" key={target.ref}>
          <span className="break-all font-medium">{targetName(target, data.targets)}</span>
          <span className="me-auto text-xs text-muted-foreground">{target.channel}{target.send_only && <> · {t("notices.direct")}</>}
            {target.test_accepted && <span className="text-success"> · {t("setup.verified")}</span>}</span>
          <button type="button" className={button} disabled={busy} onClick={() => void change("/test/" + target.ref)}>
            <Send className="size-3.5" />{t("notices.try")}
          </button>
          <button type="button" aria-label={t("scheduled.delete") + " " + targetName(target, data.targets)} className={button} disabled={busy}
            onClick={() => { if (window.confirm(targetName(target, data.targets) + "\n" + t("notices.remove"))) void change("/targets/" + target.ref, {}, "DELETE"); }}>
            <Trash2 className="size-3.5"/>
          </button>
        </li>)}
      </ul>
      <div className="space-y-3 border-y py-4">
        <select className={field + " max-w-full font-medium"} aria-label={t("notices.scope")} value={scope} onChange={e => setScope(e.target.value)}>
          {categories.map(c => <option value={c} key={c}>{t(`notices.${c}`)}</option>)}
          {Array.from(tasks.entries()).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
        </select>
        <Preference key={JSON.stringify([scope, data.rules.find(r => r.scope === scope)])} scope={scope} model={model} />
      </div>
      {(expanded || data.has_more || data.items.length > 3) && (
        <button type="button" className={button} aria-expanded={expanded} disabled={busy}
          onClick={() => {
            if (expanded && data.offset) model.goTo(0);
            setExpanded(!expanded);
          }}>
          {t(expanded ? "notices.recent" : "notices.browseTasks")}
        </button>
      )}
      <History model={model} limit={expanded ? undefined : 3} />
    </>}
    {!data && <Result model={model}/>}
  </section>;
}

export function NotificationHistory({ labels }: { labels?: Record<string, string> } = {}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const model = useFeed(open);
  return <details className="space-y-3 border-y py-2 text-sm" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-medium">{t("notices.history")}</summary>
    {open && <>
      <History model={model} labels={labels} />
      {!model.data && <Result model={model}/>}
      <Link className="inline-block text-xs text-primary underline" to="/settings#notifications">{t("notices.title")}</Link>
    </>}
  </details>;
}
