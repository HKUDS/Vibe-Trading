import { userError } from "@/lib/presentation/errors";
import { useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { MAX_ISO_DATE } from "@/lib/dateInput";
import { api, personalApi, type PersonalVersion } from "@/lib/api";

const input = "mt-1 block w-full min-w-0 rounded-lg border border-border bg-background px-3 py-2";
const groups = {
  initial: ["initialPositions", "symbol", "quantity", "cost"],
  flows: ["flows", "date", "cash"],
  transfers: ["transfers", "date", "symbol", "quantity"],
  hk_lot_sizes: ["journalLots", "symbol", "quantity"],
} as const;
type Group = keyof typeof groups;
type Entry = { id: number; group: Group };

function adjustments(data: FormData, rows: Entry[], error: string) {
  const initial = [];
  const flows: Record<string, string> = {};
  const transfers: Record<string, Record<string, number>> = {};
  const hk_lot_sizes: Record<string, number> = {};
  const seen = new Set<string>();
  for (const { id, group } of rows) {
    const get = (name: string) => String(data.get(id + name) ?? "").trim();
    const symbol = get("symbol").toUpperCase();
    const date = get("date");
    const quantity = Number(get("quantity"));
    const key = [group, date, symbol].join("/");
    if (seen.has(key) || (group !== "flows" && (!symbol || !Number.isSafeInteger(quantity) || !quantity))) {
      throw new Error(error);
    }
    seen.add(key);
    if (group === "initial") initial.push({ symbol, qty: quantity, avg_cost: get("cost") });
    if (group === "flows") flows[date] = get("cash");
    if (group === "transfers") (transfers[date] ??= {})[symbol] = quantity;
    if (group === "hk_lot_sizes") hk_lot_sizes[symbol] = quantity;
  }
  return { initial, flows, transfers, hk_lot_sizes };
}

export function JournalImport({ latest, busy, onBusy, onSaved }: {
  latest?: PersonalVersion;
  busy: boolean;
  onBusy: (pending: boolean) => void;
  onSaved: (rows: PersonalVersion[], version: string) => void;
}) {
  const { t } = useTranslation();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [error, setError] = useState("");
  const next = useRef(0);
  const file = useRef<HTMLInputElement>(null);
  const panel = useRef<HTMLDetailsElement>(null);
  const uploaded = useRef<{ file: File; path: string } | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const journal = file.current?.files?.[0];
    if (!journal || busy) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const mode = data.get("mode");
    setError("");
    onBusy(true);
    let fallback = t("paper.journalRows");
    try {
      const extra = adjustments(data, entries, fallback);
      if (uploaded.current?.file !== journal) {
        fallback = t("agent.uploadFileFailed");
        const upload = await api.uploadFile(journal);
        uploaded.current = { file: journal, path: upload.file_path };
      }
      fallback = t("analysis.failed");
      const result = await personalApi.execute({
        action: "import", journal_path: uploaded.current.path,
        cash: data.get("cash"), through: data.get("through"), ...extra,
        ...(mode === "extend" || mode === "fork" ? { source_id: latest?.source_id } : {}),
        ...(mode === "fork" ? { reconcile_from: latest?.version } : {}),
      });
      const rows = await personalApi.list().catch(() => []);
      if (!result.version || !rows.some(row => row.version === result.version)) {
        setError(t("paper.journalRefresh"));
        return;
      }
      form.reset();
      setEntries([]);
      uploaded.current = null;
      if (panel.current) panel.current.open = false;
      onSaved(rows, result.version);
    } catch (e) {
      setError(userError(e, fallback));
    } finally {
      onBusy(false);
    }
  }

  return <details ref={panel} className="rounded-lg border border-border p-4 text-sm">
    <summary className="cursor-pointer font-medium">{t("portfolio.imports.import")} · {t("paper.file")}</summary>
    <form className="mt-4 space-y-4" onSubmit={submit}>
      <p className="max-w-3xl text-muted-foreground">{t("paper.journalHint")}</p>
      <details className="max-w-3xl rounded-md bg-muted/50 px-3 py-2 text-xs">
        <summary className="cursor-pointer font-medium">{t("paper.journalCurrency")}</summary>
        <p className="my-2 leading-relaxed">{t("paper.journalRates")}</p>
        <pre dir="ltr" className="overflow-x-auto rounded bg-background p-2">{"datetime,symbol,side,qty,price,fee,fee_currency,fx_EUR\n2025-11-03,AAPL.US,buy,10,50,2,EUR,1.15"}</pre>
      </details>
      {latest && <label className="block">{t("paper.mode")}
        <select name="mode" className={input}>
          <option value="new">{t("paper.newSource")}</option>
          <option value="extend">{t("paper.journalExtend")} · {latest.source_id.slice(0, 8)} · {latest.through}</option>
          <option value="fork">{t("paper.fork")} · {latest.version.slice(0, 10)} · {latest.through}</option>
        </select>
      </label>}
      <div className="grid gap-3 md:grid-cols-3">
        <label className="min-w-0">{t("paper.file")}
          <input ref={file} className={input} type="file" accept=".csv,.xlsx,.xls" required />
        </label>
        <label>{t("paper.opening")}<input name="cash" className={input} type="number" min="0" step="0.01" required /></label>
        <label>{t("paper.through")}<input name="through" className={input} type="date" max={MAX_ISO_DATE} required /></label>
      </div>
      <div className="flex flex-wrap gap-2">
        {(Object.keys(groups) as Group[]).map(group => <button type="button" key={group}
          className="rounded-lg border border-border px-3 py-1.5 hover:bg-muted"
          onClick={() => setEntries([...entries, { group, id: next.current++ }])}>
          + {t(`paper.${groups[group][0]}` as const)}
        </button>)}
      </div>
      {entries.map(({ id, group }) => <fieldset key={id} className="flex flex-wrap items-end gap-3">
        <legend className="font-medium">{t(`paper.${groups[group][0]}` as const)}</legend>
        {groups[group].slice(1).map(key => <label key={key} className="min-w-32 flex-1">
          {t(`paper.${key}` as const)}
          <input required name={id + key} className={input}
            type={key === "date" ? "date" : key === "symbol" ? "text" : "number"}
            max={key === "date" ? MAX_ISO_DATE : undefined}
            min={key === "cost" ? "0.0001" : key === "quantity" && group !== "transfers" ? "1" : undefined}
            step={key === "cash" ? "0.01" : key === "cost" ? "0.0001" : undefined} />
        </label>)}
        <button className="py-2 text-muted-foreground" type="button"
          onClick={() => setEntries(entries.filter(entry => entry.id !== id))}>{t("paper.remove")}</button>
      </fieldset>)}
      {error && <p role="alert" className="break-words text-destructive">{error}</p>}
      <button type="submit" disabled={busy} className="rounded-lg bg-primary px-4 py-2 text-primary-foreground">
        {t(busy ? "portfolio.imports.importing" : "portfolio.imports.import")}
      </button>
    </form>
  </details>;
}
