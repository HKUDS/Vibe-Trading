import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowDown, ArrowUp, Plus, Save, Trash2, X } from "lucide-react";
import { ExtraEtfImport } from "@/components/portfolio/ExtraEtfImport";
import { ConnectionCenter } from "@/components/portfolio/ConnectionCenter";
import type {
  PortfolioSettings,
  PortfolioSourceCatalogItem,
  PortfolioSourceSettings,
} from "@/lib/api";

interface Props {
  displayCurrencies?: string[];
  open: boolean;
  settings: PortfolioSettings | null;
  catalog: PortfolioSourceCatalogItem[];
  saving: boolean;
  onClose: () => void;
  hasRate: (currency: string) => boolean;
  onSave: (settings: PortfolioSettings, displayOnly: boolean) => Promise<void>;
  onConnectionsChanged: () => Promise<void>;
}

const fieldClass = "min-h-11 min-w-0 w-full rounded-md border bg-background px-3 py-2 text-base outline-none focus:border-primary focus:ring-2 focus:ring-primary/20 sm:min-h-0 sm:text-sm";

/**
 * Drawer that edits which local read-only connections feed the portfolio and
 * how they are displayed. It never collects or stores credentials — those live
 * in the connection center and, ultimately, in the OS credential vault.
 */
export function PortfolioSourceEditor({ open, hasRate, displayCurrencies = ["USD", "CNY", "HKD", "EUR"], settings, catalog, saving, onClose, onSave, onConnectionsChanged }: Props) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<PortfolioSettings | null>(settings);
  const [connectionToAdd, setConnectionToAdd] = useState("");
  const [connectionCenterOpen, setConnectionCenterOpen] = useState(false);

  useEffect(() => {
    if (open && settings) {
      setDraft({ ...settings, sources: settings.sources.map((source) => ({ ...source })) });
    }
  }, [open, settings]);

  useEffect(() => {
    if (!open) {
      setConnectionCenterOpen(false);
      return;
    }
    const closeOnEscape = (event: KeyboardEvent) => { if (!event.defaultPrevented && event.key === "Escape") {
      if (connectionCenterOpen) setConnectionCenterOpen(false);
      else onClose();
    } };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [open, onClose, connectionCenterOpen]);

  const available = useMemo(() => {
    const selected = new Set(draft?.sources.map((source) => source.connection_id) ?? []);
    return catalog.filter((item) => !item.paper_reads_unverified && !item.margin_limits_only && !selected.has(item.connection_id));
  }, [catalog, draft]);

  if (!open || !draft) return null;

  const displayOnly = settings != null && draft.display_currency !== settings.display_currency
    && hasRate(draft.display_currency)
    && JSON.stringify(draft.sources) === JSON.stringify(settings.sources);
  const enabled = draft.sources.filter(source => source.enabled);
  const paperCount = enabled.filter(source =>
    catalog.some(item => item.connection_id === source.connection_id && item.environment === "paper")
  ).length;
  const multipleLongbridge = enabled.filter(source =>
    catalog.some(item => item.connection_id === source.connection_id && item.connector === "longbridge")
  ).length > 1;
  const mixed = paperCount > 0 && paperCount < enabled.length;

  const updateSource = (index: number, update: Partial<PortfolioSourceSettings>) => {
    setDraft((current) => current && ({
      ...current,
      sources: current.sources.map((source, sourceIndex) => sourceIndex === index ? { ...source, ...update } : source),
    }));
  };

  const move = (index: number, direction: -1 | 1) => {
    const target = index + direction;
    if (target < 0 || target >= draft.sources.length) return;
    const sources = [...draft.sources];
    [sources[index], sources[target]] = [sources[target], sources[index]];
    setDraft({ ...draft, sources: sources.map((source, order) => ({ ...source, order })) });
  };

  const remove = (index: number) => {
    setDraft({
      ...draft,
      sources: draft.sources.filter((_, sourceIndex) => sourceIndex !== index)
        .map((source, order) => ({ ...source, order })),
    });
  };

  const add = () => {
    const connection = available.find((item) => item.connection_id === connectionToAdd) ?? available[0];
    if (!connection) return;
    setDraft({
      ...draft,
      sources: [...draft.sources, {
        connection_id: connection.connection_id,
        source_kind: connection.source_kind ?? "connection",
        label: connection.label,
        enabled: true,
        order: draft.sources.length,
        include_cash: connection.source_kind !== "extraetf" && connection.connector !== "toss",
      }],
    });
    setConnectionToAdd("");
  };

  return <div className="fixed inset-0 z-50 flex justify-end bg-black/35 max-md:bottom-auto max-md:top-[var(--phone-top,0px)] max-md:h-[var(--phone-height,100dvh)]" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    {!connectionCenterOpen && <section data-portfolio-dialog="sources" className="flex h-full min-w-0 w-full max-w-xl flex-col border-s bg-background shadow-2xl max-md:pb-[env(safe-area-inset-bottom)] max-md:pt-[env(safe-area-inset-top)]" role="dialog" aria-modal="true" aria-labelledby="portfolio-source-editor-title">
      <header className="flex items-start justify-between gap-2 border-b p-4 sm:p-5">
        <div className="min-w-0"><h2 id="portfolio-source-editor-title" className="text-lg font-semibold">{t("portfolio.editor.title")}</h2><p className="mt-1 text-xs text-muted-foreground">{t("portfolio.editor.subtitle")}</p></div>
        <button type="button" onClick={onClose} className="flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-md p-2 hover:bg-muted sm:min-h-0 sm:min-w-0" aria-label={t("portfolio.editor.close")}><X className="h-4 w-4" /></button>
      </header>

      <div className="min-h-0 flex-1 space-y-6 overflow-y-auto overscroll-contain p-4 sm:p-5">
        <fieldset>
          <legend className="text-sm font-medium">{t("portfolio.editor.currency")}</legend>
          <div className="mt-2 grid grid-cols-4 gap-2 sm:grid-cols-6">
            {displayCurrencies.map(currency => <button
              key={currency}
              type="button"
              aria-pressed={draft.display_currency === currency}
              onClick={() => setDraft({ ...draft, display_currency: currency })}
              className={`min-h-11 rounded-md border py-2 text-sm sm:min-h-0 ${draft.display_currency === currency ? "border-primary bg-primary/5 text-primary" : "bg-card"}`}
            >{currency}</button>)}
          </div>
        </fieldset>

        <section>
          <div className="flex items-end justify-between gap-3"><div><h3 className="text-sm font-medium">{t("portfolio.editor.selected")}</h3><p className="mt-1 text-xs text-muted-foreground">{t("portfolio.editor.selectedHint")}</p></div><span className="text-xs text-muted-foreground">{draft.sources.length}</span></div>
          {multipleLongbridge && <p role="status" className="mt-3 text-sm text-warning">
            {t("portfolio.accounts.longbridgeOverlap")}
          </p>}
          <div className="mt-3 space-y-3">
            {draft.sources.map((source, index) => {
              const connection = catalog.find((item) => item.connection_id === source.connection_id);
              return <article key={source.connection_id} className="rounded-lg border bg-card p-4">
                <div className="flex flex-wrap items-start gap-3 sm:flex-nowrap">
                  <label className="inline-flex min-h-11 min-w-8 shrink-0 items-center justify-center sm:min-h-0 sm:min-w-0 sm:pt-2">
                    <input type="checkbox" disabled={connection?.paper_reads_unverified || connection?.margin_limits_only} checked={source.enabled} onChange={(event) => updateSource(index, { enabled: event.target.checked })} className="h-4 w-4 accent-primary" aria-label={t("portfolio.editor.enableAccount")} />
                  </label>
                  <div className="min-w-0 flex-1"><input value={source.label} onChange={(event) => updateSource(index, { label: event.target.value })} className={fieldClass} aria-label={t("portfolio.editor.accountLabel")} /><div className="mt-2 flex flex-wrap gap-2 text-xs text-muted-foreground"><span>{connection?.connector.toUpperCase()}</span><span>·</span><span>{source.source_kind === "extraetf" ? t("portfolio.imports.source") : connection?.environment === "live" ? t("portfolio.env.live") : t("portfolio.env.paper")}</span><span>·</span><span>{connection?.transport}</span></div></div>
                  <div className="flex gap-1 max-sm:basis-full max-sm:justify-end max-sm:[&_button]:min-h-11 max-sm:[&_button]:min-w-11 max-sm:[&_svg]:mx-auto"><button type="button" onClick={() => move(index, -1)} disabled={index === 0} className="rounded p-1.5 hover:bg-muted disabled:opacity-30" aria-label={t("portfolio.editor.moveUp")}><ArrowUp className="h-4 w-4" /></button><button type="button" onClick={() => move(index, 1)} disabled={index === draft.sources.length - 1} className="rounded p-1.5 hover:bg-muted disabled:opacity-30" aria-label={t("portfolio.editor.moveDown")}><ArrowDown className="h-4 w-4" /></button><button type="button" onClick={() => remove(index)} className="rounded p-1.5 text-danger hover:bg-danger/10" aria-label={t("portfolio.editor.removeAccount")}><Trash2 className="h-4 w-4" /></button></div>
                </div>
                {connection?.connector === "toss" &&
                  <p className="mt-3 text-xs text-muted-foreground">{t("portfolio.notices.toss")}</p>}
                {connection?.paper_reads_unverified && <p className="mt-3 text-sm text-warning">{t("runtime.unverifiedPaperReads")}</p>}
                {connection?.margin_limits_only && <p className="mt-3 text-sm text-warning">{t("runtime.marginLimitsOnly")}</p>}
                {!connection?.paper_reads_unverified && !connection?.margin_limits_only && source.source_kind !== "extraetf" && <label className="mt-3 flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" disabled={connection?.connector === "toss" && !source.include_cash} checked={source.include_cash} onChange={(event) => updateSource(index, { include_cash: event.target.checked })} className="h-4 w-4 accent-primary" />{t("portfolio.editor.includeCash")}</label>}
              </article>;
            })}
            {!draft.sources.length ? <div className="rounded-lg border border-dashed p-8 text-center text-sm text-muted-foreground">{t("portfolio.editor.noAccounts")}</div> : null}
          </div>
        </section>

        <section>
          <div className="flex flex-wrap items-end justify-between gap-3"><div className="min-w-0"><h3 className="text-sm font-medium">{t("portfolio.editor.addTitle")}</h3><p className="mt-1 text-xs text-muted-foreground">{t("portfolio.editor.addHint")}</p></div><button type="button" onClick={() => setConnectionCenterOpen(true)} className="min-h-11 text-xs text-primary sm:min-h-0">{t("portfolio.editor.openConnections")}</button></div>
          <div className="mt-3 flex gap-2"><select value={connectionToAdd} onChange={(event) => setConnectionToAdd(event.target.value)} className={fieldClass} aria-label={t("portfolio.editor.addTitle")} disabled={!available.length}><option value="">{available.length ? t("portfolio.editor.chooseConnection") : t("portfolio.editor.noConnections")}</option>{available.map((connection) => <option key={connection.connection_id} value={connection.connection_id}>{connection.label}</option>)}</select><button type="button" onClick={add} disabled={!available.length} className="inline-flex shrink-0 items-center gap-2 rounded-md border px-3 py-2 text-sm disabled:opacity-40"><Plus className="h-4 w-4" />{t("portfolio.editor.add")}</button></div>
        </section>
        <ExtraEtfImport onImported={onConnectionsChanged} />
      </div>

      {paperCount > 0 && <p role="alert" className="border-t px-5 py-3 text-sm text-warning">{t("runtime.paperScope")}</p>}
      <footer className="flex shrink-0 flex-col items-stretch justify-between gap-3 border-t p-4 sm:flex-row sm:items-center sm:p-5"><p className="text-xs text-muted-foreground">{t(displayOnly ? "portfolio.editor.currencyHint" : "portfolio.editor.footerHint")}</p><div className="flex flex-wrap justify-end gap-2 max-sm:[&_button]:min-h-11"><button type="button" onClick={onClose} className="rounded-md border px-4 py-2 text-sm">{t("portfolio.editor.cancel")}</button><button type="button" disabled={saving || mixed} onClick={() => void onSave(displayOnly ? draft : { ...draft, sources: draft.sources.map((source, order) => ({ ...source, order })) }, displayOnly)} className="inline-flex items-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50"><Save className="h-4 w-4 shrink-0" />{saving ? t("portfolio.editor.saving") : t(displayOnly ? "portfolio.editor.saveCurrency" : "portfolio.editor.save")}</button></div></footer>
    </section>}
    <ConnectionCenter open={connectionCenterOpen} onClose={() => setConnectionCenterOpen(false)} onChanged={onConnectionsChanged} />
  </div>;
}
