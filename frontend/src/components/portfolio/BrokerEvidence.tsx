import { useState } from "react";
import { useTranslation } from "react-i18next";
import { api, type BrokerEvidenceRow, type PublicBrokerFailure } from "@/lib/api";

function PublicListing({ profileId, example }: { profileId: string; example: string }) {
  const { t } = useTranslation();
  const [query, setQuery] = useState(example);
  const [busy, wait] = useState(false);
  const [failed, fail] = useState(false);
  const [result, show] = useState<Awaited<ReturnType<typeof api.publicListing>>>();
  const row = result?.instruments[0];
  return <form className="rounded-md border p-3 text-sm" onSubmit={async event => {
    event.preventDefault();
    wait(true);
    fail(false);
    show(undefined);
    try {
      const answer = await api.publicListing(profileId, query.trim());
      if (answer.profile_id !== profileId || answer.query !== query.trim().toUpperCase()) throw new Error();
      show(answer);
    } catch { fail(true); }
    finally { wait(false); }
  }}>
    <div className="flex flex-wrap items-center gap-2">
      <input aria-label={t("runDetail.symbol")} value={query} dir="ltr" required readOnly={busy}
        className="w-44 max-w-full rounded-md border bg-background px-2 py-1.5" maxLength={48}
        placeholder={example} onChange={event => { setQuery(event.target.value); show(undefined); fail(false); }} />
      <button className="rounded-md bg-primary px-3 py-1.5 text-primary-foreground" disabled={busy || !query.trim()}>
        {busy ? "…" : t("runtime.publicLookup")}
      </button>
    </div>
    {profileId === "mstock-live-rest-readonly" && <p className="mt-2 text-xs text-muted-foreground">{t("runtime.mstockDirectory")}</p>}
    {profileId.startsWith("kis-") && <p className="mt-2 text-xs text-muted-foreground">{t("runtime.kisDirectory")}</p>}
    {failed && <p className="mt-2 text-warning" role="alert">{t("runtime.lookupFailed")}</p>}
    {result && <div className="mt-2 space-y-1" role="status">
      {!row ? t("runtime.noExactListing") : <>
        <bdi dir="ltr">{row.exchange} · {row.symbol}{row.security_id && ` · ${row.exchange_segment} · ${row.security_id}`}</bdi>
        {row.isin && <>
          <p><bdi>{row.name}</bdi> · <bdi dir="ltr">ISIN {row.isin} · {row.currency}</bdi></p>
          <p>{t("runtime.tradingSymbol")} <bdi dir="ltr">{row.native_symbol}</bdi></p>
        </>}
        {row.instrument_token && <p>
          {t("runtime.exchangeToken")} <bdi dir="ltr">{row.instrument_token}</bdi>
          {row.exchange_token && <> · {t("runtime.exchangeCode")} <bdi dir="ltr">{row.exchange_token}</bdi></>}
          {" · "}{t("runtime.tradingSymbol")}{" "}
          <bdi dir="ltr">{row.native_symbol} · {row.series}</bdi>
        </p>}
        {row.active === true && <p>{t("runtime.activeSpot")}
          {row.exchange_symbol && row.exchange_symbol !== row.symbol && <> · <bdi>{row.exchange_symbol}</bdi></>}
        </p>}
        {row.warning && <p className="text-warning">{t("runtime.upbitWarning")}</p>}
        {row.caution && <p className="text-warning">{t("runtime.upbitCaution")}</p>}
      </>}
    </div>}
  </form>;
}

export function BrokerEvidence() {
  const { t, i18n } = useTranslation();
  const clock = (stamp: string) => (
    <time dateTime={stamp} title={stamp}>
      <bdi>{new Date(stamp).toLocaleString(i18n.language, { timeZoneName: "short" })}</bdi>
    </time>
  );
  const barWindow = (opens?: string[]) => opens?.length ? (
    <details className="text-muted-foreground">
      <summary className="cursor-pointer">{t("runtime.checkedBarOpens")} · {opens.length}</summary>
      <ol className="mt-1 list-decimal ps-5">
        {opens.map(stamp => <li key={stamp}>{clock(stamp)}</li>)}
      </ol>
    </details>
  ) : null;
  const [rows, setRows] = useState<BrokerEvidenceRow[]>([]);
  const [selected, choose] = useState("");
  const [loading, busy] = useState(false);
  const [error, fail] = useState(false);
  const profile = rows.find(row => row.profile_id === selected);

  const dependency = profile?.local_dependency;

  function comparison(match: boolean | null | undefined, sdk = false) {
    if (match == null) return t(sdk && match === null ? "runtime.sdkAbsent" : "runtime.unknown");
    return t(match ? "runtime.probeMatch" : "runtime.probeMismatch");
  }

  function failedRead(failure: PublicBrokerFailure) {
    const count = /^history_count=([0-2])\/3$/.exec(failure.reason);
    const http = /^http_status=([1-5]\d{2})$/.exec(failure.reason);
    return <div key={failure.symbol} className="mb-2 max-w-72 space-y-1 whitespace-normal border-s-2 border-warning ps-2">
      <p className="font-medium text-warning">{t("runtime.failedPublicCheck")} · <bdi>{failure.symbol}</bdi></p>
      {count && <p>{t("runtime.shortHistory", { received: count[1], requested: 3 })}</p>}
      {failure.endpoint_count != null && failure.adapter_count != null && <p>
        {t("runtime.historyCounts", { endpoint: failure.endpoint_count, adapter: failure.adapter_count })}
      </p>}
      {http && <p><bdi dir="ltr">HTTP {http[1]}</bdi></p>}
      <p>{clock(failure.at)}</p>
      <p className="text-muted-foreground">{t("runtime.adapterSource")} · {comparison(failure.source_match)}</p>
      <p className="text-muted-foreground"><bdi>{failure.client}</bdi> · {comparison(failure.client_match, true)}</p>
    </div>;
  }

  async function inspect() {
    busy(true);
    fail(false);
    try {
      const data = await api.brokerEvidence();
      setRows(data.profiles);
      choose(current => current || data.profiles[0]?.profile_id || "");
      fail(data.profiles.length === 0);
    } catch { setRows([]); fail(true); }
    finally { busy(false); }
  }

  return <details className="rounded-xl border bg-card p-4" onToggle={event => {
    if (event.target === event.currentTarget && event.currentTarget.open && !loading) void inspect();
  }}>
    <summary className="cursor-pointer text-sm font-medium">{t("runtime.evidence")}</summary>
    {error && <p role="alert">{t("runtime.statusUnavailable")}</p>}
    <div className="flex flex-wrap items-center gap-3">
      {rows.length > 0 && <select value={profile?.profile_id ?? ""} aria-label={t("runtime.profileType")}
        className="max-w-full rounded-md border bg-background p-2 text-sm" onChange={e => choose(e.target.value)}>
        {!profile && <option disabled value="">{t("runtime.profileType")}</option>}
        {rows.map(row => <option key={row.profile_id} value={row.profile_id}>{row.profile_id}</option>)}
      </select>}
      <button type="button" aria-label={t("runtime.refresh") + " · " + t("runtime.evidence")} className="text-sm text-primary" disabled={loading} onClick={inspect}>{t("runtime.refresh")}</button>
    </div>
    {!profile && rows.length > 0 && !loading && <p role="alert" className="mt-2 text-sm text-warning">
      <bdi dir="ltr">{selected}</bdi> · {t("runtime.profileGone")}
    </p>}
    {profile && !loading && <div className="mt-4 space-y-3 text-sm">
      {profile.operations.every(op => op.broker_verified !== true) &&
        <p className="max-w-3xl text-sm text-warning">{t("runtime.brokerUnverified")}</p>}
      {profile.environment === "paper" && <p className="text-warning">{t(profile.paper_reads_unverified ? "runtime.unverifiedPaperReads" : "runtime.paperScope")}</p>}
      <p>{profile.connector} · {profile.environment} · {profile.transport}{profile.readonly && " · " + t("runtime.readOnly")}</p>
      {dependency && <p>
        {t("portfolio.connections.dependency")} · <bdi className="font-mono">{dependency.package}</bdi>{" "}
        {dependency.version ?? <span className="text-warning">{t(dependency.status === "missing" ? "runtime.missing" : "runtime.unknown")}</span>}
      </p>}
      {profile.test_operation && <p className="text-muted-foreground">
        {t("runtime.suggestedRead")} · <code>{profile.test_operation}</code>
      </p>}
      {profile.environment === "paper" && !profile.readonly &&
        <p className="font-medium">{t(profile.local_pending_orders ? "runtime.localPending"
          : profile.local_orders && profile.connector === "upbit" ? "runtime.localImmediate"
          : profile.local_orders ? "runtime.localOrders" : "runtime.sandboxOrders")}</p>}
      <div className="rounded-md bg-muted/50 p-3">
        <span className="font-medium">{t("runtime.capabilityAccount")} / {t("runtime.capabilityPositions")}</span>
        {!profile.portfolio_readable ? <p>{t("runtime.statusUnavailable")}</p> :
          profile.portfolio_reads.length === 0 ? <p>{t("runtime.unrecorded")}</p> :
          profile.portfolio_reads.map(read => <p key={read.connection_id} className="break-all">
            <bdi dir="ltr">{read.connection_id}</bdi> · {clock(read.at)} · {t(read.result === "read" ? "runtime.readObserved" : "runtime.readFailed")}
          </p>)}
      </div>
      {profile.public_listing_example && <PublicListing key={profile.profile_id}
        profileId={profile.profile_id} example={profile.public_listing_example} />}
      {profile.operations.some(op => op.public_read || op.public_failures?.length || op.additional_public_reads?.length || op.history_periods?.length) &&
        <p className="max-w-3xl text-sm text-muted-foreground">{t("runtime.evidenceHint")}</p>}
      <div className="overflow-x-auto"><table className="w-full whitespace-nowrap text-start text-xs [&_td]:p-2 [&_th]:p-2 [&_th]:text-start [&_tr]:border-b">
        <thead><tr><th>{t("runtime.capabilities")}</th><th>{t("runtime.declared")}</th><th>{t("runtime.mapping")}</th><th>{t("runtime.publicRead")}</th></tr></thead>
        <tbody>{profile.operations.map(op => <tr key={op.name}>
          <td><code>{op.name}</code>
            {!!op.limit_time_in_force?.length &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">
                {t("runtime.limitTerms", { terms: op.limit_time_in_force.map(term => term.toUpperCase()).join(" / ") })}
              </p>}
            {op.execution_scope === "etoro_closed_trades" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.etoroClosedTrades")}</p>}
            {op.execution_scope?.endsWith("_today") &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{op.execution_scope === "openalgo_today" ? t("runtime.openalgoToday") : t("runtime.brokerToday")}</p>}
            {op.execution_scope === "ibkr_session_fills" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.ibkrSessionFills")}</p>}
            {op.execution_scope === "toss_order_totals" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.tossOrderTotals")}</p>}
            {op.execution_scope === "upbit_order_totals" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.upbitOrderTotals")}</p>}
            {op.cancel_scope === "pending_only" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">
                {t("runtime.mt5Cancel")} <bdi dir="ltr">{op.cancel_receipt}</bdi>
              </p>}
            {op.cancel_scope === "request_only" && op.cancel_receipt &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">
                {t("runtime.cancelReceipt", { fields: op.cancel_receipt })}
              </p>}
            {op.sell_scope === "covered_stock_limits" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.coveredStockLimits")}</p>}
            {op.execution_scope === "us_stock_limit_buys" && !op.sell_scope &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.usStockLimitBuys")}</p>}
            {op.execution_scope === "mt5_pending_lots" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.mt5PendingLots")}</p>}
            {op.execution_scope === "trading212_page" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.trading212Page")}</p>}
            {op.execution_scope === "kis_order_totals" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.kisOrderTotals")}</p>}
            {op.execution_scope === "okx_recent_fills" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.okxRecentFills")}</p>}
            {op.execution_scope === "recent_spot_pair" &&
              <p className="mt-1 max-w-64 whitespace-normal text-muted-foreground">{t("runtime.spotPairFills")}</p>}
          </td><td>{t(op.declared ? "runtime.present" : "runtime.missing")}</td>
          <td><code>{op.handler ?? t("runtime.unknown")}</code></td>
          <td>
          {op.public_failures?.map(failedRead)}
          {!!op.public_failures?.length && (op.public_read || !!op.additional_public_reads?.length) &&
            <p className="mb-1 font-medium">{t("runtime.pastSuccess")}</p>}
          {op.public_read || op.additional_public_reads?.length ?
            [ ...(op.public_read ? [op.public_read] : []), ...(op.additional_public_reads ?? []) ].map(read =>
            <div key={read.symbol} className="space-y-1 [&+div]:mt-3 [&+div]:border-t [&+div]:pt-3">
            <bdi>{read.symbol} · {read.client}</bdi>
            <p className="text-muted-foreground">{t("runtime.checkedAt")} · {clock(read.at)}</p>
            {read.market_at && <p className="text-muted-foreground">
              {t(op.name === "history.read" ? "runtime.dailyOpenAt" : "runtime.tickerAt")} · {clock(read.market_at)}
            </p>}
            {barWindow(read.bar_opens)}
            <p className={read.source_match ? "text-muted-foreground" : "text-warning"}>
              {t("runtime.adapterSource")} · {comparison(read.source_match)}
            </p>
            <p className={read.client_match ? "text-muted-foreground" : "text-warning"}>
              {t("runtime.clientVersion")} · {comparison(read.client_match, dependency?.status !== "unknown")}
            </p>
          </div>) : !op.public_failures?.length && <span className="text-muted-foreground">{t("runtime.unrecorded")}</span>}
          {!!op.history_periods?.length && <details key={profile.profile_id} className="mt-2">
            <summary className="cursor-pointer">
              <span>{t("runtime.otherIntervals")} · {op.history_periods.filter(item => item.read && !item.failure).length}/{op.history_periods.length}</span>
              {op.history_periods.some(item => item.failure) && <span className="block text-warning">
                {t("runtime.failedPublicCheck")} · <bdi dir="ltr">{op.history_periods.filter(item => item.failure).map(item => item.period).join(", ")}</bdi>
              </span>}
              <span className="block text-muted-foreground">{t("runtime.matchedIntervals", {
                matched: op.history_periods.filter(({ read, failure }) => !failure && read?.source_match === true && read.client_match === true).length,
                total: op.history_periods.length,
              })}</span>
            </summary>
            <dl className="mt-2 space-y-2">
              {op.history_periods.map(({ period, read, failure }) => <div key={period} className="flex gap-3 border-t pt-2">
                <dt className="w-10 font-mono"><bdi dir="ltr">{period}</bdi></dt>
                <dd className="space-y-1 text-muted-foreground">
                  {failure && failedRead(failure)}
                  {failure && read && <p className="font-medium">{t("runtime.pastSuccess")}</p>}
                  {read ? <>
                    <bdi>{read.symbol} · {read.client}</bdi>
                    <p>{t("runtime.checkedAt")} · {clock(read.at)}</p>
                    {read.market_at && <p>{t("runtime.barOpenAt")} · {clock(read.market_at)}</p>}
                    {barWindow(read.bar_opens)}
                    <p className={read.source_match ? "" : "text-warning"}>{t("runtime.adapterSource")} · {comparison(read.source_match)}</p>
                    <p className={read.client_match ? "" : "text-warning"}>{t("runtime.clientVersion")} · {comparison(read.client_match, true)}</p>
                  </> : !failure && t("runtime.unrecorded")}
                </dd>
              </div>)}
            </dl>
          </details>}
          </td>
        </tr>)}</tbody>
      </table></div>
    </div>}
  </details>;
}
