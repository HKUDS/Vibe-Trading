import i18n from '@/i18n';
import { memo, useCallback, useEffect, useState } from "react";
import { ShieldCheck, ShieldAlert, Wallet, OctagonX, SlidersHorizontal, Check, X, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { api, ApiError, type BrokerAccountChoice, type MandateProfile, type MandateProposal } from "@/lib/api";
import { AgentAvatar } from "./AgentAvatar";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";

interface Props {
  proposal: MandateProposal;
  /** True once a mandate.committed event for this proposal has arrived; the card collapses to a badge. */
  committed?: {
    selected_ordinal?: number;
    max_order_usd?: number;
    daily_trade_cap?: number;
    expires_at?: string;
  } | null;
  /**
   * Submit a free-text adjust request as a normal chat message back to the agent,
   * which re-invokes propose_mandate_profiles and returns a fresh proposal.
   */
  onAdjust: (message: string) => void;
}

function formatUsd(value?: number): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return `$${value.toLocaleString("en-US", { maximumSignificantDigits: 17 })}`;
}

function translateManifestKey(key: string, values: Record<string, string | number>): string {
  return String(i18n.t(key as never, values as never));
}

function formatLeverage(leverage: MandateProfile["leverage"]): string {
  if (typeof leverage === "number") {
    return leverage === 1
      ? i18n.t("mandate.noLeverage")
      : i18n.t("mandate.leverageValue", { value: leverage });
  }
  if (typeof leverage !== "string") return "—";
  const lowered = leverage.toLowerCase();
  return lowered === "none" || lowered === "" ? i18n.t("mandate.noLeverage") : leverage;
}

function formatUniverse(universe: MandateProfile["universe"]): string {
  if (Array.isArray(universe)) return universe.join(" / ");
  return universe.replace(/_/g, " ");
}

function ProfileLimits({ profile }: { profile: MandateProfile }) {
  return <>
    <div className="col-span-2">
      <dt className="text-muted-foreground">{i18n.t("mandate.universe")}</dt>
      <dd className="font-medium text-foreground">{formatUniverse(profile.universe)}</dd>
    </div>
    <div>
      <dt className="text-muted-foreground">{i18n.t("mandate.maxOrder")}</dt>
      <dd className="font-mono font-medium text-foreground">{formatUsd(profile.max_order_usd)}</dd>
    </div>
    <div>
      <dt className="text-muted-foreground">{i18n.t("mandate.dailyCap")}</dt>
      <dd className="font-mono font-medium text-foreground">
        {i18n.t("mandate.tradesPerDay", { count: profile.daily_trade_cap })}
      </dd>
    </div>
    <div>
      <dt className="text-muted-foreground">{i18n.t("mandate.leverage")}</dt>
      <dd className="font-medium text-foreground">{formatLeverage(profile.leverage)}</dd>
    </div>
    <div>
      <dt className="text-muted-foreground">{i18n.t("mandate.instruments")}</dt>
      <dd className="font-medium text-foreground">{profile.instruments.join(", ") || "—"}</dd>
    </div>
    <div>
      <dt className="text-muted-foreground">{i18n.t("mandate.fundingBasis")}</dt>
      <dd className="font-mono font-medium text-foreground">{formatUsd(profile.account_funding_usd)}</dd>
    </div>
    <div>
      <dt className="text-muted-foreground">{i18n.t("mandate.maxExposure")}</dt>
      <dd className="font-mono font-medium text-foreground">{formatUsd(profile.max_total_exposure_usd)}</dd>
    </div>
  </>;
}

function ProfileTile({
  profile,
  active,
  busy,
  disabled,
  adjusting,
  onCommit,
  onAdjustToggle,
  onAdjustSubmit,
  onAdjustCancel,
}: {
  profile: MandateProfile;
  active: boolean;
  busy: boolean;
  disabled: boolean;
  adjusting: boolean;
  onCommit: () => void;
  onAdjustToggle: () => void;
  onAdjustSubmit: (text: string) => void;
  onAdjustCancel: () => void;
}) {
  const [adjustText, setAdjustText] = useState("");

  const submit = () => {
    const text = adjustText.trim();
    if (!text) return;
    onAdjustSubmit(text);
    setAdjustText("");
  };

  return (
    <div
      className={[
        "rounded-xl border p-3 transition-colors",
        active
          ? "border-primary/60 bg-primary/5"
          : "border-border/60 bg-muted/20 hover:border-primary/40",
      ].join(" ")}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <span className="flex h-5 w-5 items-center justify-center rounded-full bg-primary/10 font-mono text-[11px] font-semibold text-primary">
            {profile.ordinal}
          </span>
          <span className="text-sm font-semibold text-foreground">{profile.label}</span>
        </div>
        <button
          type="button"
          onClick={onAdjustToggle}
          disabled={disabled}
          className="inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 text-[11px] font-medium text-muted-foreground transition-colors hover:text-foreground disabled:opacity-40"
          title={i18n.t("mandate.adjustTitle")}
        >
          <SlidersHorizontal className="h-3 w-3" />
          {i18n.t("mandate.adjust")}
        </button>
      </div>

      <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1.5 text-[11px]">
        <ProfileLimits profile={profile} />
      </dl>

      {profile.notes && (
        <p className="mt-2 text-[11px] leading-relaxed text-muted-foreground">{profile.notes}</p>
      )}

      {adjusting ? (
        <div className="mt-3 grid gap-2">
          <input
            type="text"
            value={adjustText}
            autoFocus
            aria-label={i18n.t("mandate.adjustInputLabel")}
            onChange={(e) => setAdjustText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                submit();
              } else if (e.key === "Escape") {
                onAdjustCancel();
              }
            }}
            placeholder={i18n.t("mandate.adjustPlaceholder")}
            className="w-full rounded-lg border bg-background px-3 py-1.5 text-xs text-foreground outline-none focus:ring-2 focus:ring-primary/30"
          />
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={onAdjustCancel}
              className="inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium text-muted-foreground transition-colors hover:text-foreground"
            >
              <X className="h-3 w-3" />
              {i18n.t("mandate.cancel")}
            </button>
            <button
              type="button"
              onClick={submit}
              disabled={!adjustText.trim()}
              className="inline-flex items-center gap-1 rounded-lg bg-primary px-2 py-1 text-[11px] font-medium text-primary-foreground transition-opacity disabled:opacity-40"
            >
              <Check className="h-3 w-3" />
              {i18n.t("mandate.sendAdjustment")}
            </button>
          </div>
        </div>
      ) : (
        <button
          type="button"
          onClick={onCommit}
          disabled={disabled}
          className="mt-3 inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground transition-opacity hover:opacity-90 disabled:opacity-40"
        >
          {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ShieldCheck className="h-3.5 w-3.5" />}
          {busy ? i18n.t("mandate.committing") : i18n.t("mandate.commit", { label: profile.label })}
        </button>
      )}
    </div>
  );
}

/**
 * Renders a connector-runtime mandate proposal (SPEC Consent §1/§2).
 *
 * Each profile tile shows concrete numbers (universe, max order, daily cap, leverage,
 * instruments). Committing calls `api.commitMandate` — a privileged surface action,
 * never `api.sendMessage`. "Adjust" sends a natural-language message back to the agent
 * to re-render a fresh proposal. Once committed, the card collapses to a compact badge.
 */
type AccountOptions =
  | { status: "idle" | "loading" }
  | { status: "ready"; required: boolean; accounts: BrokerAccountChoice[] }
  | { status: "error"; error: string };

function mandateError(error: unknown, stage: "accounts" | "commit") {
  if (error instanceof ApiError && error.code === "alpaca_account_unavailable") {
    return i18n.t("mandate.alpacaUnavailable");
  }
  if (stage === "accounts") {
    return i18n.t("mandate.accountLoadFailed", { error: error instanceof Error ? error.message : String(error) });
  }
  return error instanceof Error ? error.message : i18n.t("mandate.failedToCommit");
}

function canBind(account: BrokerAccountChoice) {
  return !account.deactivated && (account.agentic_allowed === true || account.sdk_binding_available === true);
}

export const MandateProposalCard = memo(function MandateProposalCard({ proposal, committed, onAdjust }: Props) {
  const [busyOrdinal, setBusyOrdinal] = useState<number | null>(null);
  const [adjustingOrdinal, setAdjustingOrdinal] = useState<number | null>(null);
  const [pendingOrdinal, setPendingOrdinal] = useState<number | null>(null);
  const [accountOptions, setAccountOptions] = useState<AccountOptions>({ status: "idle" });
  const [accountRef, setAccountRef] = useState("");
  const broker = proposal.account?.broker?.trim().toLowerCase() ?? "";

  // The account is chosen by the user in the confirm step, from the broker's own
  // list. The proposal (written by the agent) never carries one, and nothing is
  // preselected: a mandate must not silently bind to the broker's default account.
  useEffect(() => {
    if (pendingOrdinal == null || !broker) return;
    let cancelled = false;
    setAccountRef("");
    setAccountOptions({ status: "loading" });
    api.getLiveAccounts(broker)
      .then((result) => {
        if (!cancelled) setAccountOptions({
          status: "ready",
          required: result.account_selection_required,
          accounts: result.accounts,
        });
      })
      .catch((error) => {
        if (!cancelled) setAccountOptions({
          status: "error",
          error: mandateError(error, "accounts"),
        });
      });
    return () => { cancelled = true; };
  }, [pendingOrdinal, broker, proposal.proposal_id]);

  const accountRequired = accountOptions.status === "ready" && accountOptions.required;
  const accountReady = accountOptions.status === "ready" && (!accountOptions.required ||
    accountOptions.accounts.some((account) => account.account_ref === accountRef && canBind(account)));

  const handleCommit = useCallback(
    async (ordinal: number, selectedAccount: string) => {
      if (busyOrdinal != null) return;
      if (!broker) {
        toast.error(i18n.t("mandate.noBroker"));
        return;
      }
      setBusyOrdinal(ordinal);
      try {
        await api.commitMandate({
          broker,
          proposal_id: proposal.proposal_id,
          selected_ordinal: ordinal,
          adjustments: null,
          consent_ack: true,
          session_id: proposal.session_id,
          ...(selectedAccount ? { account_ref: selectedAccount } : {}),
        });
        // Card collapses to the active-mandate badge when the mandate.committed
        // SSE event arrives; no optimistic state-write here.
      } catch (error) {
        setBusyOrdinal(null);
        toast.error(mandateError(error, "commit"));
      }
    },
    [busyOrdinal, broker, proposal.proposal_id, proposal.session_id],
  );

  const pendingProfile = proposal.profiles.find((p) => p.ordinal === pendingOrdinal) ?? null;

  // Collapsed state: a compact active-mandate badge (same visual family as the goal badge).
  if (committed) {
    const profile = proposal.profiles.find((p) => p.ordinal === committed.selected_ordinal);
    const maxOrder = committed.max_order_usd ?? profile?.max_order_usd;
    const dailyCap = committed.daily_trade_cap ?? profile?.daily_trade_cap;
    const expires = committed.expires_at ? new Date(committed.expires_at) : null;
    return (
      <div className="flex gap-3">
        <AgentAvatar />
        <div className="flex-1 min-w-0">
          <span className="inline-flex max-w-full flex-wrap items-center gap-1.5 rounded-lg bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-600 dark:text-emerald-400">
            <ShieldCheck className="h-3 w-3 shrink-0" />
            <span className="shrink-0">
              {i18n.t("mandate.mandateActive", {
                id: committed.selected_ordinal != null ? `#${committed.selected_ordinal}` : "",
              })}
            </span>
            {maxOrder != null && (
              <span className="shrink-0 font-mono text-[11px]">
                · {translateManifestKey("mandate.maxPerOrder", { amount: formatUsd(maxOrder) })}
              </span>
            )}
            {dailyCap != null && (
              <span className="shrink-0 font-mono text-[11px]">
                · {i18n.t("mandate.tradesPerDay", { count: dailyCap })}
              </span>
            )}
            {expires && (
              <span className="shrink-0 text-[10px] text-muted-foreground">
                · {translateManifestKey("mandate.expiresOn", {
                  date: expires.toLocaleDateString(i18n.resolvedLanguage || i18n.language),
                })}
              </span>
            )}
          </span>
        </div>
      </div>
    );
  }

  const isReauth = Boolean(proposal.reauth_for);

  return (
    <div className="flex gap-3">
      <AgentAvatar />
      <div className="flex-1 min-w-0 space-y-3 rounded-2xl border border-primary/20 bg-background/95 p-4 shadow-sm">
        <div className="flex items-start gap-2">
          {isReauth ? (
            <ShieldAlert className="h-4 w-4 shrink-0 text-amber-500" />
          ) : (
            <ShieldCheck className="h-4 w-4 shrink-0 text-primary" />
          )}
          <div className="min-w-0">
            <p className="text-sm font-semibold text-foreground">
              {isReauth ? i18n.t("mandate.reauthMandate") : i18n.t("mandate.runtimeMandate")}
            </p>
            {proposal.intent_normalized && (
              <p className="text-xs text-muted-foreground">{proposal.intent_normalized}</p>
            )}
            {proposal.account && (
              <p className="mt-0.5 text-[11px] text-muted-foreground">
                {translateManifestKey("mandate.accountSummary", {
                  broker: proposal.account.broker,
                  type: proposal.account.type,
                  fundedBy: proposal.account.funded_by,
                })}
              </p>
            )}
          </div>
        </div>

        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {proposal.profiles.map((profile) => (
            <ProfileTile
              key={profile.ordinal}
              profile={profile}
              active={adjustingOrdinal === profile.ordinal}
              busy={busyOrdinal === profile.ordinal}
              disabled={busyOrdinal != null}
              adjusting={adjustingOrdinal === profile.ordinal}
              onCommit={() => {
                setAccountRef("");
                setAccountOptions({ status: "idle" });
                setPendingOrdinal(profile.ordinal);
              }}
              onAdjustToggle={() =>
                setAdjustingOrdinal((cur) => (cur === profile.ordinal ? null : profile.ordinal))
              }
              onAdjustCancel={() => setAdjustingOrdinal(null)}
              onAdjustSubmit={(text) => {
                setAdjustingOrdinal(null);
                onAdjust(translateManifestKey("mandate.adjustRequestMessage", {
                  label: profile.label,
                  ordinal: profile.ordinal,
                  text,
                }));
              }}
            />
          ))}
        </div>

        <div className="grid gap-1.5 border-t border-border/60 pt-2 text-[11px] text-muted-foreground">
          {proposal.funding_note && (
            <p className="flex items-start gap-1.5">
              <Wallet className="mt-0.5 h-3 w-3 shrink-0" />
              <span>{proposal.funding_note}</span>
            </p>
          )}
          {proposal.halt_note && (
            <p className="flex items-start gap-1.5">
              <OctagonX className="mt-0.5 h-3 w-3 shrink-0 text-destructive" />
              <span>{proposal.halt_note}</span>
            </p>
          )}
        </div>
      </div>

      <ConfirmDialog
        open={pendingOrdinal != null}
        title={i18n.t("mandate.confirmTitle")}
        description={i18n.t("mandate.confirmDescription")}
        confirmLabel={i18n.t("mandate.confirmButton")}
        cancelLabel={i18n.t("mandate.cancel")}
        tone="destructive"
        confirmDisabled={!accountReady}
        onCancel={() => setPendingOrdinal(null)}
        onConfirm={() => {
          const ordinal = pendingOrdinal;
          if (ordinal == null || !accountReady) return;
          setPendingOrdinal(null);
          handleCommit(ordinal, accountRequired ? accountRef : "");
        }}
      >
        {accountOptions.status === "loading" && (
          <p className="mb-2 flex items-center gap-1.5 text-[11px] text-muted-foreground">
            <Loader2 className="h-3 w-3 animate-spin" />
            {i18n.t("mandate.accountLoading")}
          </p>
        )}
        {accountOptions.status === "error" && (
          <p role="alert" className="mb-2 break-words text-[11px] text-destructive">
            {accountOptions.error}
          </p>
        )}
        {accountOptions.status === "ready" && accountOptions.required && (
          <label className="mb-2 block text-[11px] text-muted-foreground">
            {i18n.t("mandate.accountLabel")}
            <select
              value={accountRef}
              onChange={(event) => setAccountRef(event.target.value)}
              className="mt-1 w-full rounded-lg border bg-background px-2 py-1.5 text-xs text-foreground"
            >
              <option value="">{i18n.t("mandate.accountChoose")}</option>
              {accountOptions.accounts.map((account) => {
                const unusable = !canBind(account);
                return (
                  <option key={account.account_ref} value={account.account_ref} disabled={unusable}>
                    {account.label}
                    {account.is_default ? i18n.t("mandate.accountDefault") : ""}
                    {account.deactivated
                      ? i18n.t("mandate.accountDeactivated")
                      : unusable
                        ? i18n.t("mandate.accountNotAgentic")
                        : ""}
                  </option>
                );
              })}
            </select>
            <span className="mt-1 block">{i18n.t("mandate.accountHint")}</span>
          </label>
        )}
        {pendingProfile && (
          <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5 rounded-lg border bg-muted/20 p-2.5 text-[11px]">
            <ProfileLimits profile={pendingProfile} />
          </dl>
        )}
      </ConfirmDialog>
    </div>
  );
});
