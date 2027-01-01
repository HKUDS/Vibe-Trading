import { downloadBlob } from "@/lib/download";
import i18n from "@/i18n";
import { authHeaders, withAuthTicket } from "@/lib/apiAuth";
import { fetchWithTimeout, RequestTimeoutError, REQUEST_TIMEOUT_MS } from "@/lib/apiTransport";
import type {
  OptionsChainResponse,
  OptionsPayoffRequest,
  TimeSurface,
  OptionsPayoffResponse,
  VolatilitySurfaceRequest,
  VolatilitySurfaceResponse,
} from "@/lib/options";
import type { SurfaceDiagnosticsRequest, SurfaceDiagnosticsResponse } from "@/lib/surfaceDiagnostics";
import type {
  DeskCatalog, DeskDebate, DeskDefinition, DeskEvidence, DeskPlan, DeskRoleLibrary, DeskRunSummary,
} from "@/components/desk/types";

const BASE = "";
const METADATA_TIMEOUT_MS = Math.min(REQUEST_TIMEOUT_MS, 15_000);

/** Bound both the connection and body read; never automatically replay writes. */
async function performRequest<T>(
  path: string,
  options: RequestInit,
  read: (response: Response) => Promise<T>,
  timeoutMs = REQUEST_TIMEOUT_MS,
): Promise<T> {
  try {
    return await fetchWithTimeout(`${BASE}${path}`, options, async (response) => {
      if (!response.ok) throw await errorFromResponse(response);
      return read(response);
    }, timeoutMs);
  } catch (error) {
    if (error instanceof RequestTimeoutError) {
      const mutation = options.method && !["GET", "HEAD"].includes(options.method.toUpperCase());
      throw new ApiError(i18n.t(mutation ? "connection.requestTimeoutMutation" : "connection.requestTimeout"), 0, "request_timeout");
    }
    if (options.signal?.aborted || error instanceof ApiError) throw error;
    if (error instanceof TypeError) {
      throw new ApiError(i18n.t("connection.requestFailed"), 0, "network_error");
    }
    throw error;
  }
}

export async function downloadGeneratedReport(reportId: string, filename: string): Promise<void> {
  const blob = await performRequest(`/api/reports/${encodeURIComponent(reportId)}`, { headers: authHeaders() }, (response) => response.blob());
  downloadBlob(blob, filename, 1000);
}

export interface WrittenOutput {
  session_id: string;
  filename: string;
  seq: number;
  sha256: string;
}

export async function downloadWrittenOutput(file: WrittenOutput): Promise<void> {
  const path = `/sessions/${encodeURIComponent(file.session_id)}/outputs/${file.seq}/${encodeURIComponent(file.sha256)}`;
  const blob = await performRequest(path, { headers: authHeaders() }, (response) => response.blob());
  downloadBlob(blob, file.filename, 1000);
}

export class ApiError extends Error {
  status: number;
  code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

const AUTH_REQUIRED_MESSAGE_KEY = "agent.authRequired";

function getAuthRequiredMessage(): string {
  return i18n.t(AUTH_REQUIRED_MESSAGE_KEY as never);
}

// Keep the existing string export compatible with consumers while updating its
// live ES-module binding whenever the active locale changes.
export let AUTH_REQUIRED_MESSAGE = getAuthRequiredMessage();
i18n.on("languageChanged", () => {
  AUTH_REQUIRED_MESSAGE = getAuthRequiredMessage();
});

export function isAuthRequiredError(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 401 || error.status === 403);
}

export interface CorrelationResponse {
  labels: string[];
  // Undefined pairs (zero-variance leg — halted series, pegged stablecoin,
  // fresh listing) come back as null: missing evidence, not 0.0. Mirrors the
  // regime endpoint's (number | null)[] density convention.
  matrix: (number | null)[][];
}

export interface CorrelationAnalysisResponse {
  correlation: CorrelationResponse | null;
  regime: CorrelationRegimeResponse | null;
  errors: { correlation?: string; regime?: string };
  coverage: { requested: string[]; missing: string[]; observations: number; first_date: string | null; last_date: string | null;
    diagnostics: Record<string, { symbol: string; market: string; source: string | null; attempts: Array<{ source: string; reason: "source_unavailable" | "fetch_failed" | "no_data" }> }> };
}

export interface RegimeEpisode {
  start: string;
  end: string | null;
}

export interface CorrelationRegimeResponse {
  labels: string[];
  dates: string[];
  density: (number | null)[];
  smoothed: (number | null)[];
  fused: number[];
  episodes: RegimeEpisode[];
  params: {
    days: number;
    corr_window: number;
    edge_threshold: number;
    smooth_window: number;
    enter_threshold: number;
    exit_threshold: number;
  };
}

export interface PortfolioPosition {
  listing_symbol?: string | null;
  contract_exposure_usd?: number | null;
  portfolio_id?: string;
  portfolio_name?: string;
  source_mtime?: string;
  instrument_id_kind?: string;
  source_id?: string;
  profile_id?: string;
  source_label?: string;
  broker: string;
  symbol: string;
  name: string;
  asset_type: string;
  market: string;
  currency: string;
  quantity: number;
  cost_price?: number | null;
  market_price?: number | null;
  market_value_usd: number;
  market_value_cny: number;
  unrealized_pnl_usd?: number | null;
  priced: boolean;
  updated_at: string;
  pricing_basis?: string;
  price_as_of?: string;
  price_error?: string;
}

export interface PortfolioConnectorCompatibility {
  level: "native" | "contract_tested" | "experimental";
  contract_version: number;
  asset_scope: string;
  note: string;
}

/**
 * One portfolio source as of the last refresh.
 *
 * A source that could not be read has `status === "error"`, no totals, and
 * contributes nothing to the snapshot totals; `last_success_at` (when present)
 * is the timestamp of the last read that did succeed, and is only ever shown
 * as history — never as a current valuation.
 */
export interface PortfolioAccount {
  can_reconcile_shadow?: boolean;
  environment?: "live" | "paper" | "import" | "unknown";
  read_origin?: string;
  include_cash?: boolean;
  valuation_basis?: "holdings_only" | "cash_excluded";
  balance_details?: {
    currency: string | null;
    max_finance_amount: number | null;
    remaining_finance_amount: number | null;
    cash_infos: Array<{
      currency: string | null;
      withdraw_cash: number | null;
    } & ({
      balance: number | null;
    } | {
      available_cash: number | null;
      frozen_cash: number | null;
      settling_cash: number | null;
    })>;
  }[];
  source_kind?: "connection" | "extraetf";
  import_metadata?: { source_mtime: string; expires_at: string; as_of_source: string } | null;
  source_id?: string;
  profile_id?: string;
  label?: string;
  broker: string;
  status: "ok" | "error";
  last_success_at?: string;
  total_usd?: number | null;
  total_cny?: number | null;
  total_display?: number | null;
  priced_value_usd?: number;
  cash_usd?: number | null;
  unpriced_or_other_usd?: number;
  position_count?: number;
  priced_position_count?: number;
  unpriced_position_count?: number;
  error_code?: string;
  error?: string;
  failure_kind?: "authorization" | "transient" | "configuration";
  reconnect_required?: boolean;
  auth?: {
    method: string;
    renewal: "automatic" | "session" | "provider_managed";
    readonly: boolean;
    detail: string;
  };
  portfolio_compatibility?: PortfolioConnectorCompatibility;
}

export interface PortfolioSnapshot {
  environments?: string[];
  includes_test_data?: boolean;
  snapshot_id: string;
  created_at: string;
  /** False whenever any enabled source did not reach `status === "ok"`. */
  complete: boolean;
  display_currency?: string;
  totals: { usd: number; cny: number; display?: number };
  valuation?: {
    priced_usd: number;
    cash_usd: number | null;
    identified_cash_usd?: number;
    unpriced_or_other_usd: number;
    identified_coverage: number;
  };
  fx: { unavailable_currencies?: string[]; as_of?: string | null; source?: string; usd_cny: number; usd_hkd: number; rates?: Record<string, number>; fetched_at: string; stale: boolean };
  accounts: PortfolioAccount[];
  positions: PortfolioPosition[];
  combined_holdings?: Array<{
    valuation_incomplete?: boolean;
    canonical_id?: string;
    symbol: string;
    market_value_usd: number;
    asset_type?: string;
    brokers?: string[];
    unrealized_pnl_usd?: number | null;
  }>;
  warning_details?: Array<{ code: string; message: string; items?: string[]; modified?: string; expires?: string; rate?: string; observed?: string }>;
  warnings: string[];
}

export interface PortfolioHistoryPoint {
  converted_totals?: Record<string, string>;
  total_eur?: string | null;
  id: string;
  created_at: string;
  complete: number;
  total_usd: string | null;
  total_cny: string | null;
  fx_stale?: boolean;
  fx_as_of?: string | null;
  partial_valuation?: boolean;
  includes_test_data?: boolean;
  environments?: string[];
  /** Historical HKD value at this snapshot’s FX rate; absent means unavailable. */
  total_hkd?: string | null;
}

export interface RebalanceProposal {
  mode: "proposal_only";
  snapshot_id: string;
  currency: string;
  rows: Array<{ canonical_id: string; current_value: number; target_value: number; change_value: number }>;
}

export interface PortfolioRefreshState {
  running: boolean;
  current: string | null;
  sources?: Record<string, { status: "idle" | "pending" | "refreshing" | "ok" | "error"; error?: string | null }>;
  brokers?: Record<string, { status: "idle" | "pending" | "refreshing" | "ok" | "error"; error?: string | null }>;
}

export interface PortfolioReconnectState {
  running: boolean;
  source_id: string | null;
  status: "idle" | "authorizing" | "authorized" | "error" | "timeout";
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface PortfolioSourceSettings {
  source_kind?: "connection" | "extraetf";
  connection_id: string;
  label: string;
  enabled: boolean;
  order: number;
  include_cash: boolean;
}

export interface PortfolioSettings {
  display_currency: string;
  sources: PortfolioSourceSettings[];
}

export interface PortfolioSourceCatalogItem {
  margin_limits_only?: boolean;
  paper_reads_unverified?: boolean;
  source_kind?: "connection" | "extraetf";
  id: string;
  connection_id: string;
  profile_id: string;
  connector: string;
  label: string;
  environment: "paper" | "live" | "import";
  transport: "local_tws" | "remote_mcp" | "broker_sdk" | "local_plugin" | "file_import";
  capabilities: string[];
  readonly: boolean;
  notes: string;
  selected: boolean;
  source_id?: string | null;
  supports_reconnect: boolean;
  credential_fields: CredentialField[];
  credential_status: Record<string, boolean>;
  credentials_configured: boolean;
  portfolio_compatibility: PortfolioConnectorCompatibility | null;
}

export interface CredentialField {
  name: string;
  label: string;
  secret: boolean;
  required: boolean;
}

export interface ConnectorOnboarding {
  schema_version: number;
  auth_type: string;
  credential_fields: CredentialField[];
  dependency: string | null;
  install_command: string | null;
  test_operation: string;
  setup_hint: string;
  secret_storage: "os_keyring" | null;
}

export interface SocketEndpoint {
  host: string;
  port: number;
}

export interface LocalConnection {
  margin_limits_only?: boolean;
  paper_reads_unverified?: boolean;
  portfolio_eligible?: boolean;
  id: string;
  profile_id: string;
  label: string;
  /** Broker account the reads are scoped to; empty until the user selects one. */
  account_ref: string;
  /** True when this connection reads nothing until an account is selected. */
  account_selection_required: boolean;
  endpoint?: SocketEndpoint | null;
  effective_endpoint?: SocketEndpoint;
  endpoint_error?: string;
  connector: string;
  environment: "paper" | "live";
  transport: "local_tws" | "remote_mcp" | "broker_sdk" | "local_plugin";
  readonly: boolean;
  capabilities: string[];
  supports_reconnect: boolean;
  credential_fields: CredentialField[];
  credential_status: Record<string, boolean>;
  credentials_configured: boolean;
  onboarding?: ConnectorOnboarding;
  portfolio_compatibility: PortfolioConnectorCompatibility;
}

export interface ReadonlyConnectionProfile {
  margin_limits_only?: boolean;
  paper_reads_unverified?: boolean;
  portfolio_eligible?: boolean;
  id: string;
  connector: string;
  label: string;
  environment: "paper" | "live";
  transport: "local_tws" | "remote_mcp" | "broker_sdk" | "local_plugin";
  capabilities: string[];
  readonly: boolean;
  notes: string;
  local_plugin: boolean;
  credential_fields: CredentialField[];
  onboarding?: ConnectorOnboarding;
  supports_reconnect: boolean;
  account_selection_required: boolean;
  portfolio_compatibility: PortfolioConnectorCompatibility;
  invalid_plugin?: boolean;
  directory?: string;
  error?: string;
}

/** One account a broker login can reach, as the backend maps it for a picker. */
export interface BrokerAccountChoice {
  account_ref: string;
  label: string;
  is_default: boolean;
  agentic_allowed: boolean;
  sdk_binding_available?: boolean;
  deactivated: boolean;
}

export interface ConnectionsResponse {
  status: string;
  connections: LocalConnection[];
  profiles: ReadonlyConnectionProfile[];
  plugin_directory: string;
  duplicate_ids?: string[];
}

export interface PortfolioSettingsResponse {
  display_currencies?: string[];
  status: string;
  settings: PortfolioSettings;
  catalog: PortfolioSourceCatalogItem[];
}

async function errorFromResponse(res: Response): Promise<ApiError> {
  let detail = `HTTP ${res.status}`;
  let code: string | undefined;
  try {
    const body = await res.json();
    // Options endpoints report errors under an `error` key
    // ({status:"error", error} / {ok:false, error}) rather than detail/message.
    const raw = body.detail ?? body.message ?? body.error;
    if (typeof raw === "string" && raw) {
      detail = raw;
    } else if (Array.isArray(raw)) {
      const details = raw.flatMap((entry) => {
        if (!entry || typeof entry !== "object") return [];
        const { loc, msg } = entry as { loc?: unknown; msg?: unknown };
        if (typeof msg !== "string" || !msg) return [];
        const location = Array.isArray(loc)
          ? loc.filter((part) => typeof part === "string" || typeof part === "number").join(".")
          : "";
        return [location ? `${location}: ${msg}` : msg];
      });
      if (details.length) detail = details.join("; ");
    } else if (raw && typeof raw === "object") {
      const structured = raw as { code?: unknown; message?: unknown; max_length?: unknown };
      if (typeof structured.code === "string" && structured.code) code = structured.code;
      if (typeof structured.message === "string" && structured.message) detail = structured.message;
      else if (code) detail = code;
      if (code === "message_too_long" && typeof structured.max_length === "number") {
        detail = i18n.t("agent.messageTooLong", { limit: structured.max_length.toLocaleString() });
      }
    }
  } catch {
    if (res.status >= 500) detail = i18n.t("connection.requestFailed");
  }
  if (res.status === 401 || res.status === 403) {
    detail = getAuthRequiredMessage();
  }
  return new ApiError(detail, res.status, code);
}

export async function request<T>(path: string, options?: RequestInit, timeoutMs?: number): Promise<T> {
  const { headers, ...rest } = options ?? {};
  const mergedHeaders: Record<string, string> = { "Content-Type": "application/json", ...authHeaders() };
  if (headers) {
    new Headers(headers).forEach((value, key) => {
      mergedHeaders[key] = value;
    });
  }
  return performRequest(path, {
    ...rest,
    headers: mergedHeaders,
  }, async (res) => {
    const text = await res.text();
    if (!text) return {} as T;

    const contentType = res.headers.get("content-type") || "";
    if (!contentType.includes("application/json")) {
      const preview = text.slice(0, 80).replace(/\s+/g, " ");
      throw new ApiError(
        `Expected JSON from ${path}, got ${contentType || "unknown content type"}: ${preview}`,
        res.status,
      );
    }

    return JSON.parse(text) as T;
  }, timeoutMs);
}

export interface UploadResult {
  status: string;
  file_path: string;
  filename: string;
}

async function uploadFile(file: File, signal?: AbortSignal): Promise<UploadResult> {
  const form = new FormData();
  form.append("file", file);
  return performRequest("/upload", { method: "POST", headers: authHeaders(), body: form, signal }, (res) => res.json());
}

function appendQueryParam(url: string, key: string, value: string): string {
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}${encodeURIComponent(key)}=${encodeURIComponent(value)}`;
}

export type ProjectStatus = "active" | "archived";
export type IdeaKind = "hypothesis" | "strategy" | "factor";
export type ExportFormat = "json" | "markdown";

/** A research project (#2518): ideas, versioned notes and their links. */
export interface ResearchProject {
  project_id: string;
  name: string;
  question: string;
  status: ProjectStatus;
  source: string;
  session_id: string | null;
  turn_id: string | null;
  created_at: string;
  updated_at: string;
}

/** A project row of `GET /api/projects`, with its counts. */
export interface ProjectSummary extends ResearchProject {
  idea_count: number;
  note_count: number;
  run_count: number;
  latest_run?: { run_id: string; codes?: string[] } &
    Partial<Record<"total_return" | "annual_return" | "sharpe" | "max_drawdown", number>>;
}

export interface ProjectIdeaSummary {
  idea_id: string;
  kind: IdeaKind;
  title: string;
  stage: string;
  lifecycle: string | null;
  universe: string;
}

export interface ProjectNoteSummary {
  model?: string;
  note_id: string;
  subject: string;
  revision: number;
  data_as_of: string;
  idea_id: string | null;
}

/** One relation of `links.jsonl`; `dst` is an id, a symbol, a goal id or a run reference. */
export interface ProjectEdge {
  edge_id: string;
  kind: string;
  src: string;
  dst: unknown;
  attrs: Record<string, unknown>;
  source: string;
  session_id: string | null;
  turn_id: string | null;
  created_at: string;
  stale: boolean;
}

export interface PublicBrokerFailure extends PublicBrokerRead {
  reason: string;
  endpoint_count?: number;
  adapter_count?: number;
}
export interface PublicBrokerRead { symbol: string; client: string; at: string; market_at?: string; bar_opens?: string[]; source_match?: boolean | null; client_match?: boolean | null }

export interface BrokerEvidenceRow {
  public_listing_example?: string | null;
  paper_reads_unverified?: boolean;
  test_operation: string;
  local_dependency: { package: string; version: string | null; status: "present" | "missing" | "unknown" } | null;
  local_orders: boolean;
  local_pending_orders?: boolean;
  connector: string; profile_id: string; environment: string; transport: string; readonly: boolean;
  operations: { name: string; declared: boolean; handler: string | null; broker_verified: boolean; execution_scope?: "trading212_page" | "kis_order_totals" | "okx_recent_fills" | "etoro_closed_trades" | "zerodha_today" | "shoonya_today" | "dhan_today" | "longbridge_today" | "openalgo_today" | "ibkr_session_fills" | "recent_spot_pair" | "upbit_order_totals" | "toss_order_totals" | "mt5_pending_lots" | "us_stock_limit_buys"; sell_scope?: "covered_stock_limits"; limit_time_in_force?: string[]; cancel_scope?: "request_only" | "pending_only"; cancel_receipt?: string; public_read?: PublicBrokerRead | null; public_failures?: PublicBrokerFailure[]; additional_public_reads?: PublicBrokerRead[]; history_periods?: {period: string; read: PublicBrokerRead | null; failure?: PublicBrokerFailure}[] }[];
  portfolio_readable: boolean;
  portfolio_reads: { connection_id: string; at: string; result: "read" | "refresh_failed" }[];
}

export interface PaperPerformance {
  paper_periods?: ReturnPeriod[];
  performance_start?: string;
  paper_return?: string;
  paper_drawdown?: string;
  performance_gap?: "pending" | "missing" | "excluded" | "invalid" | "nonpositive_base";
  performance_gap_date?: string;
  basket_version_gap?: string;
}

export interface ProjectDetail {
  research?: Array<PaperPerformance & {
    launch_matches?: boolean; launch_sha256?: string;
    entry_id: string; linked_at: string; kind: "run" | "study" | "paper"; available: boolean;
    confirmed_sessions?: number; confirmed_through?: string | null;
    factor_audit?: boolean; audit_files?: number; replay_files?: number; checked_files?: number; has_lab_prices?: boolean; run_id?: string; study_id?: string; report_sha256?: string; version?: string; account_id?: string; binding_id?: string;
  }>;
  project: ResearchProject;
  ideas: ProjectIdeaSummary[];
  notes: ProjectNoteSummary[];
  links: ProjectEdge[];
}

export interface ProjectIdea {
  idea_id: string;
  project_id: string;
  kind: IdeaKind;
  title: string;
  universe: string;
  stage: string;
  lifecycle: string | null;
  thesis: string;
  signal_definition: string;
  data_sources: string[];
  instruments: string[];
  invalidation_notes: string;
  entry_rules: string | null;
  exit_rules: string | null;
  position_sizing: string | null;
  derived_from: string | null;
  disabled_at: string | null;
  disabled_reason: string | null;
  validation_status: string;
  source: string;
  created_at: string;
  updated_at: string;
  [field: string]: unknown;
}

/** A run linked to an idea, with the metrics snapshot taken when it was linked. */
export interface IdeaRunLink {
  launch_matches?: boolean;
  report_sha256?: string;
  available?: boolean;
  study_id?: string;
  run: { root?: string; path?: string; unrooted?: boolean } | string;
  metrics?: Record<string, unknown>;
  validation?: Record<string, unknown>;
  notes?: string;
}

export interface IdeaGovernance {
  registered: boolean;
  four_eyes_violation: boolean;
  note?: string;
}

export interface IdeaBench {
  launch_matches?: boolean;
  bench_type: string;
  category: string | null;
  sharpe: number | null;
  annual_return: number | null;
  max_drawdown: number | null;
  ic_mean: number | null;
  ir: number | null;
  test_start: string | null;
  test_end: string | null;
  created_at: string;
  [field: string]: unknown;
}

export interface IdeaDecaySnapshot {
  definition_matches?: boolean | null;
  definition_sha256?: string | null;
  decay_signal: string | null;
  ic_ratio: number | null;
  rolling_ir: number | null;
  consecutive_warnings: number;
  detail: string | null;
  created_at: string;
  [field: string]: unknown;
}

export interface RegimeEvidenceRow {
  definition_sha256?: string | null;
  definition_matches?: boolean | null;
  regime: string;
  trades_in_regime: number;
  return_in_regime: number | null;
  excess_in_regime: number | null;
  sharpe_in_regime: number | null;
  max_drawdown_in_regime: number | null;
  evidence_quality: string;
  decay_status?: string;
  warnings: string[];
  last_verified: string;
  [field: string]: unknown;
}

export interface IdeaDetail {
  idea: ProjectIdea;
  runs: IdeaRunLink[];
  links: ProjectEdge[];
  governance?: IdeaGovernance;
  bench_history?: IdeaBench[];
  decay_history?: IdeaDecaySnapshot[];
  evidence?: { found?: boolean; rows?: RegimeEvidenceRow[]; note?: string; lifecycle_note?: string; [field: string]: unknown };
}

export interface NoteRevision {
  schema?: string | null;
  review_links?: Array<PaperPerformance & {
    idea_id?: string;
    idea_title?: string;
    idea_stage?: string;
    idea_definition_sha256?: string;
    launch_sha256?: string;
    edge_id: string;
    kind: "run" | "study" | "paper" | "investigation";
    project_revision?: string;
    filing_status?: InvestigationStatus;
    run_id?: string;
    report_sha256?: string;
    version?: string;
    source_card_sha256?: string;
    request_sha256?: string;
    audit_sha256?: string;
    audit_files?: number;
    factor_audit?: boolean;
    replay_sha256?: string;
    replay_files?: number;
    available_at_filing?: boolean;
    confirmed_sessions?: number;
    confirmed_through?: string;
    confirmed_sha256?: string;
    attachment_sha256?: string;
    history_schema?: string;
    holding_sessions?: number;
    recorded_fills?: number;
    recorded_orders?: number;
    recorded_corporate_events?: number;
    transfers_sha256?: string;
    transfer_details_sha256?: string;
    baskets_sha256?: string;
    recorded_baskets?: number;
    compared_revision?: number;
    compared_identity?: string;
    new_confirmed_sessions?: number;
    confirmed_history_changed?: boolean;
    changed_sections?: string;
    checked_files?: number;
  }>;
  revision_id: string;
  note_id: string;
  project_id: string;
  revision_number: number;
  previous_revision_id: string | null;
  subject: string;
  universe: string;
  content: string;
  identity_hash?: string;
  content_hash: string;
  provenance_hash: string;
  data_as_of: string;
  created_at: string;
  evidence: Array<Record<string, unknown>>;
  evidence_missing: boolean;
  verification_status: string;
  completeness: string;
  idea_id: string | null;
  goal_id: string | null;
  session_id: string | null;
  run_id: string | null;
  source: string;
}

export interface NoteRevisionSummary {
  identity_hash: string;
  filing_kind?: "investigation";
  project_revision?: string;
  revision_id: string;
  revision_number: number;
  data_as_of: string;
  verification_status: string;
  created_at: string;
}

type InvestigationStatus = "matches" | "changed" | "unavailable" | "no_baseline" | "invalid_revision";

export interface NoteDetail {
  revision_history_incomplete?: boolean;
  investigation_check?: {
    receipt: InvestigationStatus;
    note_text?: "matches" | "changed";
    details?: "matches" | "changed";
    changed_fields?: string[];
    prior_receipts?: InvestigationStatus;
    snapshots?: InvestigationStatus;
    market_files?: InvestigationStatus;
    reports: { status: InvestigationStatus; run_id?: string; report_sha256?: string; checked_files?: number }[];
  };
  review_checks?: Record<string, PaperPerformance & {
    current_status?: InvestigationStatus;
    newer_revision?: boolean;
    revision_history_incomplete?: boolean;
    launch_matches?: boolean;
    idea_status?: "matches" | "changed" | "unavailable" | "no_baseline";
    current_stage?: string;
    status: "matches" | "changed" | "unavailable" | "extended" | "no_baseline" | "invalid_revision";
    new_confirmed_sessions?: number;
    changed_sections?: string[];
  }>;
  /** The requested filing or the latest revision for a bare note ID. */
  note: NoteRevision;
  revisions: NoteRevisionSummary[];
}

interface RevisionComparisonSide {
  identity_hash: string;
  revision_id: string;
  revision_number: number;
  created_at: string;
  content_hash: string;
  provenance_hash: string;
}

interface FiledPaperSide extends PaperPerformance {
  run_id?: string;
  version: string;
  available_at_filing: boolean;
  confirmed_sessions?: number;
  confirmed_through?: string;
}

export interface NoteComparison {
  paper_comparison?: Array<{
    edge_id: string;
    from: FiledPaperSide | null;
    to: FiledPaperSide | null;
    status: "added" | "removed" | "unavailable" | "rebound" | "no_baseline" | "changed" | "matches" | "extended";
    new_confirmed_sessions?: number;
    changed_sections?: string[];
  }>;
  note_id: string;
  from: RevisionComparisonSide;
  to: RevisionComparisonSide;
  content: {
    changed: boolean;
    from_hash: string;
    to_hash: string;
    from_line_count: number;
    to_line_count: number;
    from_newline_style: string;
    to_newline_style: string;
    diff: string[];
    truncated: boolean;
  };
  evidence: {
    added: Array<Record<string, unknown>>;
    removed: Array<Record<string, unknown>>;
    unchanged_count: number;
    order_changed: boolean;
    changed: boolean;
  };
  metadata: Record<string, { from: unknown; to: unknown }>;
}

/** A downloadable rendering (`NoteExport.to_dict`). */
export interface NoteExport {
  filename: string;
  media_type: string;
  content: string;
  sha256: string;
}

export interface CreateIdeaRequest {
  instruments?: string[];
  invalidation?: string;
  kind: IdeaKind;
  title: string;
  thesis?: string;
  universe?: string;
  stage?: string;
}

export interface SaveNoteRequest {
  subject?: string;
  body: string;
  data_as_of: string;
  idea_id?: string;
  universe?: string;
  evidence?: Array<Record<string, unknown>>;
  verification_status?: string;
}

export interface LinkedProject {
  project_id: string;
  name: string;
  status: ProjectStatus;
}

/** The research project attached to a chat session. */
export interface SessionProject {
  project_id: string;
  pinned: boolean;
  name: string | null;
  status: ProjectStatus | "missing";
}

export type LabAction = "execution" | "cost_sensitivity" | "walk_forward" | "factor_audit" | "replay";
export interface LabCatalog {
  runs: Array<{ id: string; daily_cash?: boolean; codes: string[]; start_date: string; end_date: string; has_prices: boolean; has_trace: boolean; source_card_sha256?: string | null; parameters: Record<string, string | number | boolean | null> }>;
  cases: Array<{ id: string; scenario: string; prompt: string; checks: string[] }>;
}
interface LabMetrics { total_return: number; max_drawdown: number; sharpe: number }
interface LabFold { fold: number; name: string; parameters: Record<string, unknown>; test_start: string; test_end: string; test: { metrics: LabMetrics; run_dir: string } }
type TapeJournal = {
  settlement?: { status: "exercise" | "assignment" | "expired" | "flat"; delivered: number; equity: string; legs: Array<{symbol:string;quantity:number;price:string}> };
  rolls?: Array<{ outgoing: string; incoming: string; contracts: number }>;
  comparison?: Array<{day: string; submitted: number; minute_requested: number; minute_fill: number; daily_fill: number;
    daily_price?: string | null; minute_price?: string | null; daily_fee?: string | null; minute_fee?: string;
    price_difference?: { fill_change: string; open_change: string; daily_execution: string; minute_execution: string } | null }>;
  net_cash_flow?: string;
  pending_sales?: Array<{ at: string; amount: string; currency: string }>;
  receivables?: Array<{ symbol: string; amount: string; currency: string; ex_date: string; pay_date: string | null }>;
  position?: number; positions?: Record<string, number>; equity?: string; balance: string; fills: Array<{ symbol?: string; at: string; quantity: number; price: string; fee: string; currency?: string; venue?: string }>; orders: Array<{ requested: number; filled: number; ahead?: number; cancelled?: number }> };
export interface FundingBreakdown {
  base: string;
  pending_sales_base?: number;
  dividend_receivable_base?: number;
  undated_dividend_base?: number;
  undated_dividend_count?: number;
  quote_date?: string | null;
  units_per_usd?: Record<string, string>;
}
export type LabResult =
  | FundingBreakdown & { kind: "shared_paper"; paper_id: string; cursor: string; closing: number; settled_cash: number; unsettled: number; fx_cost: number; fills: number; positions: Record<string, number>; pending: Array<[string,string,string]> }
  | { kind: "execution"; feed: string; engine: string; version: string; identical: boolean; differences: string[]; simulation_identical?: boolean;
      broker_check?: { status: "matched" | "partial" | "mismatch"; checked: string[]; unchecked: string[]; differences: Record<string, unknown> };
      batch: TapeJournal; incremental: TapeJournal }
  | { kind: "cost_sensitivity"; rows: Array<LabMetrics & { name: string; fee_multiplier: number; extra_slippage_bps: number; initial_cash?: number; final_value?: number; capacity?: {status:string;first?:unknown}; execution?: AlphaPortfolio["execution"]; replay?: { identical: boolean; changed: string[] }; consolidated?: FundingBreakdown & { start: string; end: string; total_return: number; mode?: string; local_pnl?: number; fx_pnl?: number; settled_cash?: number; unsettled?: number; fx_cost?: number; fills?: number } }>; break_even_brackets: Array<{ fee_multiplier_interval: number[]; extra_slippage_bps: number; initial_cash?: number }> }
  | { kind: "walk_forward"; history_audit?: Record<string, unknown>; position_policy?: string; folds: LabFold[]; oos_total_return: number; holdout: (LabFold & { total_return: number }) | null }
  | { kind: "factor_audit"; count: number; finding_count: number; rows: Array<{ id: string; minimum_bars: number; policy: "full_window" | "recursive_seed" | "partial_window" | "conditional_sample"; valid: boolean; findings?: string[] }> }
  | { kind: "replay"; evaluation_status: "passed" | "failed" | "not_evaluable" | "invalid_artifact"; summary: { evaluation_coverage: number }; reports: Array<{ case_id: string; verdicts: Array<{ status: string; code: string; detail?: string }> }> };
export interface LabJob {
  history_observations?: Record<string, unknown>;
  source_check?: { status: "verified" | "unavailable"; checked_files: number;
    variant?: {run: string; name: string; sha256: string; version: string} };
  evidence_check?: { status: "verified" | "report_only" | "unavailable"; checked_files: number };
  input_hashes?: { source_card_sha256?: string; audit_sha256?: string; replay_sha256?: string };
  report_sha256?: string;
  id: string; action: LabAction; status: "pending" | "running" | "completed" | "failed";
  progress?: { completed: number; total: number; phase: string; label?: string };
  result?: LabResult; error?: string; request?: Record<string, unknown>;
}

export interface ScanJob { id: string; state: string; total: number; completed: number; failed: number; remaining: number; retries: number; last_error: string | null }
export interface HistoryStorage { quota_bytes: number; retention_days: number; used_bytes: number; reserved_bytes: number; path: string }
export interface HistorySpec { codes: string[]; start_date: string; end_date: string; interval: string; source?: string }
export interface HistoryJob { auto_resume?: number; retry_at?: number; retry_count?: number; sources?: string[]; id: string; state: string; pinned: number; error: string | null; spec?: HistorySpec; rows?: number; completed_chunks?: number; total_chunks?: number }
export interface GatewayCapabilities { history_datasets: { markets: string[]; intervals: string[]; sources: Array<{ source: string; markets: string[]; intervals: string[] | null; requires_auth: boolean }> } }
export interface HistoryPlan { routes?: Record<string, { market: string; candidates: string[] }>; chunks: number; estimated_max_rows: number; estimated_uncompressed_bytes: number; storage: HistoryStorage }

export interface SoftwareUpdate {
  current_version: string;
  latest_version: string | null;
  available: boolean;
  method: "wheel" | "editable" | "checkout" | "vcs" | "container" | "desktop" | "desktop-manual" | "desktop-unconfigured";
  recovery?: string;
}

async function reportFile(row: Pick<PublishedReport, "source" | "run_id" | "variant" | "version">, part: ReportPart, signal?: AbortSignal) {
  const params = new URLSearchParams({ version: row.version, part, variant: row.variant });
  const path = `/api/reports/${row.source}/${encodeURIComponent(row.run_id)}/export?${params}`;
  return performRequest(path, { headers: authHeaders(), signal }, (response) => response.blob());
}

function publishedDeskReport(id: string, version: string) {
  return reportFile({ source: "desk", run_id: id, variant: "", version }, "markdown");
}

export const api = {
  dataScans: () => request<ScanJob[]>("/data/scans"),
  createDataScan: (spec: HistorySpec) => request<ScanJob>("/data/scans", { method: "POST", body: JSON.stringify(spec) }),
  cancelDataScan: (id: string) => request<ScanJob>(`/data/scans/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  dataCapabilities: () => request<GatewayCapabilities>("/data/capabilities"),
  historyStorage: () => request<HistoryStorage>("/data/history/storage"),
  saveHistoryStorage: (quota_bytes: number, retention_days: number) => request<HistoryStorage>("/data/history/storage", { method: "PUT", body: JSON.stringify({ quota_bytes, retention_days }) }),
  historyJobs: () => request<HistoryJob[]>("/data/history/jobs"),
  planHistory: (spec: HistorySpec) => request<HistoryPlan>("/data/history/plan", { method: "POST", body: JSON.stringify(spec) }),
  createHistory: (spec: HistorySpec) => request<HistoryJob>("/data/history/jobs", { method: "POST", body: JSON.stringify(spec) }),
  historyAction: (id: string, action: "resume" | "cancel") => request<HistoryJob>(`/data/history/jobs/${encodeURIComponent(id)}/${action}`, { method: "POST" }),
  pinHistory: (id: string, pinned: boolean) => request<HistoryJob>(`/data/history/jobs/${encodeURIComponent(id)}/pin?pinned=${pinned}`, { method: "PUT" }),
  deleteHistory: (id: string) => request(`/data/history/jobs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  pruneHistory: () => request<HistoryStorage>("/data/history/prune", { method: "POST" }),

  checkForUpdates: () => request<SoftwareUpdate>("/api/system/update"),
  getResearchLabCatalog: () => request<LabCatalog>("/api/research-lab/catalog"),
  startResearchLabJob: (action: LabAction, body: Record<string, unknown>) =>
    request<LabJob>("/api/research-lab/jobs", { method: "POST", body: JSON.stringify({ action, request: body }) }),
  getResearchLabJob: (id: string) => request<LabJob>(`/api/research-lab/jobs/${encodeURIComponent(id)}`),
  downloadResearchLabReport: (id: string, digest: string): Promise<Blob> =>
    performRequest(`/api/research-lab/jobs/${encodeURIComponent(id)}/report?report_sha256=${encodeURIComponent(digest)}`, { headers: authHeaders() }, (response) => response.blob()),
  downloadResearchLabAccounts: (id: string, digest: string, scenario: number): Promise<Blob> =>
    performRequest(`/api/research-lab/jobs/${encodeURIComponent(id)}/report?format=consolidated_csv&scenario=${scenario}&report_sha256=${encodeURIComponent(digest)}`, { headers: authHeaders() }, (response) => response.blob()),
  downloadResearchLabOosEquity: (id: string, digest?: string): Promise<Blob> =>
    performRequest(`/api/research-lab/jobs/${encodeURIComponent(id)}/report?format=oos_equity_csv${digest == null ? "" : "&report_sha256=" + encodeURIComponent(digest)}`, { headers: authHeaders() }, (response) => response.blob()),
  downloadResearchLabFoldSummary: (id: string, digest?: string): Promise<Blob> =>
    performRequest(`/api/research-lab/jobs/${encodeURIComponent(id)}/report?format=folds_csv${digest == null ? "" : "&report_sha256=" + encodeURIComponent(digest)}`, { headers: authHeaders() }, (response) => response.blob()),
  uploadFile,
  transcribeVoice: (audio: ArrayBuffer, language: string, signal: AbortSignal) =>
    performRequest<{ text: string }>('/api/market/transcribe?language=' + encodeURIComponent(language), {
      method: "POST", headers: { ...authHeaders(), "Content-Type": "application/octet-stream" }, body: audio, signal,
    }, res => res.json(), 60000),
  listProjects: (status: ProjectStatus | "all" = "active") =>
    request<{ projects: ProjectSummary[] }>(`/api/projects?status=${status}`),
  getProject: (projectId: string) => request<ProjectDetail>(`/api/projects/${encodeURIComponent(projectId)}`),
  createProject: (body: { name: string; question: string }) =>
    request<{ project: ResearchProject; created: boolean }>("/api/projects", { method: "POST", body: JSON.stringify(body) }),
  updateProject: (projectId: string, body: { name?: string; question?: string; status?: ProjectStatus }) =>
    request<{ project: ResearchProject }>(`/api/projects/${encodeURIComponent(projectId)}`, { method: "PATCH", body: JSON.stringify(body) }),
  createProjectIdea: (projectId: string, body: CreateIdeaRequest) =>
    request<{ idea: ProjectIdea; created: boolean }>(`/api/projects/${encodeURIComponent(projectId)}/ideas`, { method: "POST", body: JSON.stringify(body) }),
  getProjectIdea: (ideaId: string) => request<IdeaDetail>(`/api/projects/ideas/${encodeURIComponent(ideaId)}`),
  setIdeaLifecycle: (ideaId: string, action: "enable" | "disable", reason?: string) =>
    request<{ idea: ProjectIdea }>(`/api/projects/ideas/${encodeURIComponent(ideaId)}/${action}`, {
      method: "POST",
      body: JSON.stringify({ reason: reason || null }),
    }),
  getProjectNote: (noteId: string) => request<NoteDetail>(`/api/projects/notes/${encodeURIComponent(noteId)}`),
  createProjectNote: (projectId: string, body: SaveNoteRequest) =>
    request<{ revision: NoteRevision; created: boolean }>(`/api/projects/${encodeURIComponent(projectId)}/notes`, { method: "POST", body: JSON.stringify(body) }),
  reviseProjectNote: (noteId: string, body: SaveNoteRequest) =>
    request<{ revision: NoteRevision; created: boolean }>(`/api/projects/notes/${encodeURIComponent(noteId)}/revisions`, { method: "POST", body: JSON.stringify(body) }),
  compareProjectNote: (noteId: string, fromRevision: number, toRevision: number, pins: { from_identity: string; to_identity: string }) => {
    const search = new URLSearchParams({ ...pins, from_revision: String(fromRevision), to_revision: String(toRevision) });
    return request<{ comparison: NoteComparison }>(`/api/projects/notes/${encodeURIComponent(noteId)}/compare?${search}`);
  },
  exportProjectNoteComparison: (noteId: string, fromRevision: number, toRevision: number, format: ExportFormat, pins: { from_identity: string; to_identity: string }) => {
    const search = new URLSearchParams({ ...pins, from_revision: String(fromRevision), to_revision: String(toRevision), format });
    return request<{ export: NoteExport }>(`/api/projects/notes/${encodeURIComponent(noteId)}/compare?${search}`);
  },
  exportProjectNote: (noteId: string, format: ExportFormat) =>
    request<{ export: NoteExport }>(`/api/projects/notes/${encodeURIComponent(noteId)}/export?format=${format}`),
  getLinkedProjects: (target: { run_id: string } | { study_id: string }) =>
    request<{ projects: LinkedProject[] }>(`/api/projects/linked?${new URLSearchParams(target)}`),
  getCorrelationAnalysis: (codes: string, days: number, method: "pearson" | "spearman", includeRegime: boolean, signal?: AbortSignal) =>
    request<CorrelationAnalysisResponse>(`/correlation/analysis?${new URLSearchParams({ codes, days: String(days), method, include_regime: String(includeRegime) })}`, { signal }),
  getPortfolio: () => request<{ status: string; snapshot: PortfolioSnapshot | null }>("/api/portfolio"),
  getPortfolioAnalysisContext: (snapshotId: string) =>
    request<{ status: string; context: Record<string, unknown> }>(`/api/portfolio/analysis-context?snapshot_id=${encodeURIComponent(snapshotId)}`),
  refreshPortfolio: () => request<{ status: string; snapshot: PortfolioSnapshot }>("/api/portfolio/refresh", { method: "POST" }),
  getPortfolioRefreshStatus: () => request<{ status: string; refresh: PortfolioRefreshState }>("/api/portfolio/refresh-status"),
  reconnectPortfolioSource: (sourceId: string) =>
    request<{ status: string; reconnect: PortfolioReconnectState }>(`/api/portfolio/sources/${encodeURIComponent(sourceId)}/reconnect`, { method: "POST" }),
  getPortfolioReconnectStatus: () =>
    request<{ status: string; reconnect: PortfolioReconnectState }>("/api/portfolio/reconnect-status"),
  getPortfolioSettings: () => request<PortfolioSettingsResponse>("/api/portfolio/settings"),
  updatePortfolioSettings: (settings: PortfolioSettings) =>
    request<PortfolioSettingsResponse>("/api/portfolio/settings", {
      method: "PUT",
      body: JSON.stringify(settings),
    }),
  getConnections: () => request<ConnectionsResponse>("/api/connections"),
  createConnection: (payload: { id: string; profile_id: string; label: string }) =>
    request<{ status: string; connection: LocalConnection }>("/api/connections", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  saveConnectionCredentials: (connectionId: string, values: Record<string, string>) =>
    request<{ status: string; credential_status: Record<string, boolean> }>(
      `/api/connections/${encodeURIComponent(connectionId)}/credentials`,
      { method: "POST", body: JSON.stringify({ values }) },
    ),
  saveConnectionEndpoint: (connectionId: string, endpoint: SocketEndpoint) =>
    request<{ status: string }>(
      `/api/connections/${encodeURIComponent(connectionId)}/endpoint`,
      { method: "PUT", body: JSON.stringify(endpoint) },
    ),
  checkConnection: (connectionId: string) =>
    request<{ status: string; connection_id: string; report: Record<string, unknown> }>(
      `/api/connections/${encodeURIComponent(connectionId)}/check`,
      { method: "POST" },
    ),
  getConnectionAccounts: (connectionId: string) =>
    request<{ status: string; connection_id: string; account_ref: string; accounts: BrokerAccountChoice[] }>(
      `/api/connections/${encodeURIComponent(connectionId)}/accounts`,
    ),
  selectConnectionAccount: (connectionId: string, accountRef: string) =>
    request<{ status: string; connection: LocalConnection }>(
      `/api/connections/${encodeURIComponent(connectionId)}/account`,
      { method: "PUT", body: JSON.stringify({ account_ref: accountRef }) },
    ),
  deleteConnection: (connectionId: string) =>
    request<{ status: string; deleted: string }>(
      `/api/connections/${encodeURIComponent(connectionId)}`,
      { method: "DELETE" },
    ),
  importExtraEtf: (payload: { csv_text: string; label: string; source_mtime: string; expected_positions: number; max_age_days: number }) =>
    request<{ status: string; import: { id: string } }>("/api/portfolio/imports/extraetf", { method: "POST", body: JSON.stringify(payload) }),
  reviewPortfolio: (payload: Record<string, unknown>) =>
    request<Record<string, import("@/components/projects/researchInputs").Field>>("/api/portfolio/review", { method: "POST", body: JSON.stringify(payload) }),
  proposePortfolioRebalance: (snapshotId: string, targetWeights: Record<string, number>) =>
    request<{ status: string; proposal: RebalanceProposal }>("/api/portfolio/rebalance", { method: "POST", body: JSON.stringify({ snapshot_id: snapshotId, target_weights: targetWeights }) }),
  getPortfolioHistory: (limit = 180) =>
    request<{ status: string; history: PortfolioHistoryPoint[] }>(`/api/portfolio/history?limit=${encodeURIComponent(String(limit))}`),
  downloadPortfolioCsv: async (snapshotId: string) => {
    return performRequest(`/api/portfolio/export.csv?snapshot_id=${encodeURIComponent(snapshotId)}`, { headers: authHeaders() }, (response) => response.blob());
  },
  reports: (query: URLSearchParams, signal?: AbortSignal) =>
    request<ReportPage>(`/api/reports?${query}`, { signal }),
  reportFile,
  listRuns: (limit?: number) => request<RunListItem[]>(`/runs${limit ? `?limit=${encodeURIComponent(String(limit))}` : ""}`),
  getRun: (id: string, params: RunDetailParams = {}) =>
    request<RunData>(`/runs/${encodeURIComponent(id)}${reportQuery(params)}`),
  getRunPreview: (id: string) => request<RunPreview>(`/runs/${encodeURIComponent(id)}/preview?include_pine=true`),
  getRunSummaries: (ids: string[]) => request<Record<string, RunPreview | null>>(
    `/runs/cards/summary?${new URLSearchParams(ids.map(id => ["ids", id]))}`,
  ),
  getRunCode: (id: string, pin?: string, result?: RunDetailParams) =>
    request<Record<string, string>>(`/runs/${encodeURIComponent(id)}/code${reportQuery({...result, report_sha256: pin})}`),
  getRunFactor: (id: string, scope?: RunDetailParams) =>
    reportPart<FactorReportPayload>(id, "factor", scope),
  getRunAttribution: (id: string, scope?: RunDetailParams) =>
    reportPart<AttributionResponse>(id, "attribution", scope),
  getRunPine: (id: string) => request<PineScriptResult>(`/runs/${encodeURIComponent(id)}/pine`),
  searchSessions: (q: string, signal?: AbortSignal) =>
    request<Pick<SessionItem, "session_id" | "title">[]>("/api/sessions/search", {
      method: "POST", body: JSON.stringify({ q }), signal,
    }, METADATA_TIMEOUT_MS),
  listSessions: () => request<SessionItem[]>("/sessions", undefined, METADATA_TIMEOUT_MS),
  // Web chat attaches to a research project on the first research save (#2518).
  createSession: (title?: string, modelSelection?: ModelChoice, attachPolicy: "auto" | "explicit" = "auto") => request<SessionItem>("/sessions", { method: "POST", body: JSON.stringify({ title: title || "", config: { attach_policy: attachPolicy, model_selection: modelSelection } }) }),
  getSessionProject: (sid: string) =>
    request<{ project: SessionProject | null }>(`/sessions/${encodeURIComponent(sid)}/project`),
  /** Pin a project to an idle session, or detach it with null; 409 while a turn runs or input waits. */
  setSessionProject: (sid: string, projectId: string | null) =>
    request<{ project: SessionProject | null }>(`/sessions/${encodeURIComponent(sid)}/project`, {
      method: "PUT",
      body: JSON.stringify({ project_id: projectId }),
    }),
  forkSession: (sid: string, turnId: string, title?: string) => request<SessionItem>(`/sessions/${encodeURIComponent(sid)}/fork`, { method: "POST", body: JSON.stringify({ turn_id: turnId, title: title || "" }) }),
  listArchivedChats: (offset: number, limit: number) =>
    request<SessionItem[]>(`/sessions?archived=true&offset=${offset}&limit=${limit}`, undefined, METADATA_TIMEOUT_MS),
  pinChat: (sid: string, pinned: boolean) =>
    request<{ pinned_at: string | null }>(`/sessions/${encodeURIComponent(sid)}/pin?pinned=${pinned}`, { method: "PUT" }),
  archiveChat: (sid: string, archived: boolean) =>
    request<{ status: string }>(`/sessions/${encodeURIComponent(sid)}/archive?archived=${archived}`, { method: "PUT" }),
  deleteSession: (sid: string) => request<{ status: string }>(`/sessions/${sid}`, { method: "DELETE" }),
  renameSession: (sid: string, title: string) => request<{ status: string }>(`/sessions/${sid}`, { method: "PATCH", body: JSON.stringify({ title }) }),
  // Codex-style LLM summary title from the first exchange; backend refuses to
  // overwrite a manual rename, so this is safe to fire-and-forget.
  autoTitleSession: (sid: string) => request<{ status: string; title: string }>(`/sessions/${sid}/title/auto`, { method: "POST" }),
  getSessionModel: (sid: string) => request<SessionModelSelection>(`/sessions/${encodeURIComponent(sid)}/model`),
  setSessionModel: (sid: string, selection: { provider: string; model: string; reasoning_effort?: string }) => request<SessionModelSelection>(`/sessions/${encodeURIComponent(sid)}/model`, { method: "PUT", body: JSON.stringify(selection) }),
  clearSessionModel: (sid: string) => request<SessionModelSelection>(`/sessions/${encodeURIComponent(sid)}/model`, { method: "DELETE" }),
  compactSession: (sid: string, focus = "") => request<{ session_id: string; summary: string; seq: number; focus: string }>(`/sessions/${encodeURIComponent(sid)}/compact`, { method: "POST", body: JSON.stringify({ focus }) }),
  // Scheduled research: cadence + timezone are stored as authored (local
  // wall-clock cron + IANA key), so list rows render without any UTC math.
  listScheduledRuns: (signal?: AbortSignal) => request<ScheduledRun[]>("/scheduled-runs", { signal }),
  createScheduledRun: (body: CreateScheduledRunRequest) =>
    request<ScheduledRun>("/scheduled-runs", { method: "POST", body: JSON.stringify(body) }),
  updateScheduledRun: (id: string, body: UpdateScheduledRunRequest, revision: string) =>
    request<ScheduledRun>(`/scheduled-runs/${encodeURIComponent(id)}?revision=${encodeURIComponent(revision)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteScheduledRun: (id: string, revision: string) =>
    request<void>(`/scheduled-runs/${encodeURIComponent(id)}?revision=${encodeURIComponent(revision)}`, { method: "DELETE" }),
  commitScheduledResearchProposal: (proposalId: string) =>
    request<ScheduledResearchProposal>(
      `/scheduled-runs/proposals/${encodeURIComponent(proposalId)}/commit`,
      { method: "POST" },
    ),
  discardScheduledResearchProposal: (proposalId: string) =>
    request<ScheduledResearchProposal>(
      `/scheduled-runs/proposals/${encodeURIComponent(proposalId)}/discard`,
      { method: "POST" },
    ),
  /** Start a turn, or queue the message behind the running one (HTTP 202, `status: "queued"`). */
  sendMessage: (sid: string, content: string) => request<SendMessageResult>(`/sessions/${sid}/messages`, { method: "POST", body: JSON.stringify({ content }) }),
  backgroundTasks: (sid: string) => request<{ tasks: BackgroundTask[] }>(`/sessions/${encodeURIComponent(sid)}/background`),
  stopBackground: (sid: string, id: string) => request(`/sessions/${encodeURIComponent(sid)}/background/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  cancelSession: (sid: string) => request<CancelSessionResult>(`/sessions/${sid}/cancel`, { method: "POST" }),
  /** One page of the session's conversation thread, as display items ordered by seq. */
  getSessionThread: (sid: string, options: { after?: number; limit?: number } = {}) => {
    let path = `/sessions/${sid}/thread`;
    if (options.after) path = appendQueryParam(path, "after", String(options.after));
    if (options.limit) path = appendQueryParam(path, "limit", String(options.limit));
    return request<ThreadPage>(path);
  },
  listPendingInputs: (sid: string) => request<{ session_id: string; items: PendingInputView[] }>(`/sessions/${sid}/pending-inputs`),
  discardPendingInput: (sid: string, inputId: string) =>
    request<{ status: string; session_id: string; input: PendingInputView }>(
      `/sessions/${sid}/pending-inputs/${encodeURIComponent(inputId)}`,
      { method: "DELETE" },
    ),
  createGoal: (sid: string, body: CreateGoalRequest) =>
    request<GoalSnapshot>(`/sessions/${sid}/goal`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getGoal: (sid: string) => request<GoalSnapshot>(`/sessions/${sid}/goal`),
  updateGoal: (sid: string, body: UpdateGoalRequest) =>
    request<UpdateGoalResponse>(`/sessions/${sid}/goal`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  updateGoalStatus: (sid: string, body: UpdateGoalStatusRequest) =>
    request<UpdateGoalStatusResponse>(`/sessions/${sid}/goal/status`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  // Returns the bare stream URL (no auth in the query string). The SSE ticket
  // is minted per connect/reconnect inside useSSE (tickets are single-use, so
  // baking one into a cached URL would break reconnection).
  sseUrl: (sid: string, options?: { replay?: "active"; cursor?: number }) => {
    let url = `${BASE}/sessions/${sid}/events`;
    if (options?.replay) url = appendQueryParam(url, "replay", options.replay);
    // A thread seq: every recorded item after it is re-read from disk first.
    if (options?.cursor !== undefined) url = appendQueryParam(url, "cursor", String(options.cursor));
    return url;
  },

  // Desk API
  desk: {
    catalog: () => request<DeskCatalog>("/api/desk/catalog"),
    compose: (prompt: string) =>
      request<{ definition: DeskDefinition }>("/api/desk/compose", { method: "POST", body: JSON.stringify({ prompt }) }),
    roles: () => request<DeskRoleLibrary>("/api/desk/roles"),
    definition: (id: string, signal?: AbortSignal) =>
      request<DeskDefinition>(`/api/desk/definitions/${encodeURIComponent(id)}`, { signal }),
    create: (id: string) =>
      request<DeskDefinition>(`/api/desk/definitions?${new URLSearchParams({ definition_id: id })}`, { method: "POST" }),
    copy: (source: string, id: string) =>
      request<DeskDefinition>(`/api/desk/definitions/copy?${new URLSearchParams({ source_id: source, definition_id: id })}`, {
        method: "POST",
      }),
    save: (document: DeskDefinition) =>
      request<DeskDefinition>(`/api/desk/definitions/${encodeURIComponent(document.definition_id)}`, {
        method: "PUT", body: JSON.stringify(document),
      }),
    remove: (id: string, revision: number) =>
      request<void>(`/api/desk/definitions/${encodeURIComponent(id)}?revision=${revision}`, { method: "DELETE" }),
    validate: (document: DeskDefinition, signal: AbortSignal) =>
      request<{ valid: boolean }>("/api/desk/validate", { method: "POST", body: JSON.stringify(document), signal }),
    plan: (id: string, asOf?: string) => {
      const params = new URLSearchParams({ definition_id: id });
      if (asOf) params.set("as_of", asOf);
      return request<DeskPlan>(`/api/desk/plan?${params}`);
    },
    launch: (body: { definition_id: string; revision: number; as_of?: string; language?: string; user_vars: Record<string, string> }) =>
      request<{ id: string; status: string }>("/api/desk/runs", {
        method: "POST", body: JSON.stringify(body),
      }),
    runs: (sessionId?: string) => request<DeskRunSummary[]>(
      `/api/desk/runs${sessionId ? `?${new URLSearchParams({ session_id: sessionId })}` : ""}`,
    ),
    evidence: (id: string, nodeId?: string, snapshotId?: string) => {
      const params = new URLSearchParams();
      if (nodeId) params.set("node_id", nodeId);
      if (snapshotId) params.set("snapshot_id", snapshotId);
      return request<DeskEvidence>(`/api/desk/runs/${encodeURIComponent(id)}/evidence?${params}`);
    },
    debates: (id: string) => request<DeskDebate[]>(`/api/desk/runs/${encodeURIComponent(id)}/debates`),
    published: async (id: string, version: string) => (await publishedDeskReport(id, version)).text(),
    download: async (id: string, version?: string) => {
      const blob = version !== undefined
        ? await publishedDeskReport(id, version)
        : await performRequest(`/api/desk/runs/${encodeURIComponent(id)}/report`, { headers: authHeaders() },
          (response) => response.blob());
      downloadBlob(blob, "report.md", 1000);
    },
  },

  // Desk and historical Swarm run details, events and cancellation.
  getDeskRun: (id: string) => request<Record<string, unknown>>(`/api/desk/runs/${id}`),
  deskSseUrl: (id: string, lastIndex = 0) => {
    const url = `${BASE}/api/desk/runs/${id}/events`;
    return withAuthTicket(lastIndex ? appendQueryParam(url, "last_index", String(lastIndex)) : url);
  },
  cancelDeskRun: (id: string) =>
    request<{ status: string }>(`/api/desk/runs/${id}/cancel`, { method: "POST" }),
  retryDeskRun: (id: string, resume = false) =>
    request<{ id: string; status: string; preset_name: string }>(`/api/desk/runs/${id}/retry${resume ? "?resume=true" : ""}`, { method: "POST" }),
  getLLMReadiness: (selection: Pick<SessionModelSelection, "provider" | "model"> | null, signal: AbortSignal) => {
    const query = selection ? "?" + new URLSearchParams({ provider: selection.provider ?? "", model: selection.model ?? "" }) : "";
    return request<LLMReadiness>(`/api/system/llm-readiness${query}`, { signal }, METADATA_TIMEOUT_MS);
  },
  getLLMSettings: () => request<LLMSettings>("/settings/llm"),
  updateLLMSettings: (settings: UpdateLLMSettingsRequest) =>
    request<LLMSettings>("/settings/llm", {
      method: "PUT",
      body: JSON.stringify(settings),
    }),
  listLLMModels: (settings: ListLLMModelsRequest) =>
    request<LLMModelsResponse>("/settings/llm/models", {
      method: "POST",
      body: JSON.stringify(settings),
    }),
  listCustomProviders: () =>
    request<{ status: string; providers: CustomProviderProfile[] }>("/settings/custom-providers"),
  testCustomProvider: (settings: { base_url: string; model: string; api_key: string }) =>
    request<CustomProviderTestResponse>("/settings/custom-providers/test", {
      method: "POST",
      body: JSON.stringify(settings),
    }),
  saveCustomProvider: (settings: CustomProviderSaveRequest) =>
    request<{ status: string; provider: CustomProviderProfile }>("/settings/custom-providers", {
      method: "POST",
      body: JSON.stringify(settings),
    }),
  activateCustomProvider: (profileId: string) =>
    request<{ status: string; active_id: string; model: string; base_url: string }>(
      `/settings/custom-providers/${encodeURIComponent(profileId)}/activate`, {
        method: "POST",
        body: JSON.stringify({ confirm: true }),
      },
    ),
  getDataSourceSettings: () => request<DataSourceSettings>("/settings/data-sources"),
  updateDataSourceSettings: (settings: UpdateDataSourceSettingsRequest) =>
    request<DataSourceSettings>("/settings/data-sources", {
      method: "PUT",
      body: JSON.stringify(settings),
    }),
  getChannelStatus: () => request<ChannelRuntimeStatus>("/channels/status"),
  startChannels: () => request<ChannelRuntimeActionResponse>("/channels/start", { method: "POST" }),
  stopChannels: () => request<ChannelRuntimeActionResponse>("/channels/stop", { method: "POST" }),
  // Web-based IM channel configuration; non-2xx (400/422) throws ApiError.
  getChannelsConfig: () => request<ChannelsConfigResponse>("/channels/config"),
  putChannelConfig: (name: string, body: ChannelPutBody) =>
    request<ChannelPutResult>(`/channels/config/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  testChannel: (name: string, body?: ChannelTestBody) =>
    request<ChannelTestResult>(`/channels/${encodeURIComponent(name)}/test`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  // Alpha Zoo API
  createAlphaStrategy: (spec: Record<string, unknown>) =>
    request<{ run_id: string; report_sha256: string }>("/alpha/strategy", {
      method: "POST", body: JSON.stringify(spec),
    }, 600000),
  getAlphaReadiness: () => request<AlphaReadiness>("/alpha/readiness", {}, METADATA_TIMEOUT_MS),
  getAlphaBenchJob: (jobId: string) => request<AlphaJobSnapshot<AlphaBenchResult>>(`/alpha/bench/${encodeURIComponent(jobId)}`, {}, METADATA_TIMEOUT_MS),
  getAlphaCompareJob: (jobId: string) => request<AlphaJobSnapshot<AlphaCompareResult>>(`/alpha/compare/${encodeURIComponent(jobId)}`, {}, METADATA_TIMEOUT_MS),
  listAlphas: (params: AlphaListParams = {}) => {
    const q = new URLSearchParams();
    if (params.zoo) q.set("zoo", params.zoo);
    if (params.theme) q.set("theme", params.theme);
    if (params.universe) q.set("universe", params.universe);
    if (params.limit !== undefined) q.set("limit", String(params.limit));
    const qs = q.toString();
    return request<AlphaListResponse>(`/alpha/list${qs ? `?${qs}` : ""}`);
  },
  getAlpha: (alphaId: string) =>
    request<AlphaDetailResponse>(`/alpha/${encodeURIComponent(alphaId)}`),
  createAlphaBench: (body: AlphaBenchRequest) =>
    request<{ status: string; job_id: string }>("/alpha/bench", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  alphaBenchStreamUrl: (jobId: string) =>
    withAuthTicket(`${BASE}/alpha/bench/${encodeURIComponent(jobId)}/stream`),
  createAlphaCompare: (body: AlphaCompareRequest) =>
    request<{ status: string; job_id: string }>("/alpha/compare", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  alphaCompareStreamUrl: (jobId: string) =>
    withAuthTicket(`${BASE}/alpha/compare/${encodeURIComponent(jobId)}/stream`),

  // Options Lab
  optionsTimeSurface: (body: OptionsPayoffRequest, signal: AbortSignal) =>
    request<TimeSurface>("/options/time-surface", {
      method: "POST", body: JSON.stringify(body), signal,
    }),
  analyzeOptionsPayoff: (body: OptionsPayoffRequest, signal?: AbortSignal) =>
    request<OptionsPayoffResponse>("/options/payoff", {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    }),
  computeVolatilitySurface: (body: VolatilitySurfaceRequest, signal?: AbortSignal) =>
    request<VolatilitySurfaceResponse>("/options/volatility-surface", {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    }),
  diagnoseVolatilitySurface: (body: SurfaceDiagnosticsRequest, signal?: AbortSignal) =>
    request<SurfaceDiagnosticsResponse>("/options/volatility-surface/diagnostics", {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    }),
  getOptionsChain: (ticker: string, expiration?: number, nearSpotCount?: number) => {
    const q = new URLSearchParams();
    q.set("ticker", ticker);
    if (expiration !== undefined) q.set("expiration", String(expiration));
    if (nearSpotCount !== undefined) q.set("near_spot_count", String(nearSpotCount));
    return request<OptionsChainResponse>(`/options/chain?${q.toString()}`);
  },

  // Connector runtime channel — privileged surface actions (NOT agent tools).
  // commit is the ONLY action that writes a mandate; halt trips the kill switch.
  getLiveAccounts: (broker: string) =>
    request<{ status: string; broker: string; account_selection_required: boolean; accounts: BrokerAccountChoice[] }>(
      `/live/accounts?broker=${encodeURIComponent(broker)}`,
    ),
  commitMandate: (body: CommitMandateRequest) =>
    request<CommitMandateResponse>("/mandate/commit", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  haltLive: (session_id?: string, broker?: string, reason?: string) =>
    request<HaltLiveResponse>("/live/halt", {
      method: "POST",
      body: JSON.stringify({ session_id, broker, reason }),
    }),
  resumeLive: (session_id?: string, broker?: string) =>
    request<HaltLiveResponse>("/live/resume", {
      method: "POST",
      body: JSON.stringify({ session_id, broker }),
    }),
  // Read the persistent runtime status across all authorized brokers (SPEC §7.5).
  // Polled by the RunnerStatus panel; a plain authenticated GET, never a chat message.
  publicListing: (profile_id: string, symbol: string) => request<{
    profile_id: string; query: string;
    instruments: { exchange: string; symbol: string; security_id?: string; exchange_segment?: string;
      instrument_token?: string; exchange_token?: string; native_symbol?: string; series?: string;
      isin?: string; name?: string; currency?: string;
      warning?: boolean; caution?: boolean; active?: boolean; exchange_symbol?: string }[];
  }>("/api/connections/public-listing", { method: "POST", body: JSON.stringify({ profile_id, symbol }) }),
  brokerEvidence: () => request<{ profiles: BrokerEvidenceRow[] }>("/api/connections/evidence"),
  getLiveStatus: (signal?: AbortSignal) => request<LiveStatus>("/live/status", { signal }),
  verifyConnector: (profileId: string) =>
    request<ConnectorVerifyResponse>(`/live/connectors/${encodeURIComponent(profileId)}/verify?force=true`, {
      method: "POST",
    }),
  authorizeLive: (broker: string) =>
    request<LiveAuthorizeResponse>("/live/authorize", {
      method: "POST",
      body: JSON.stringify({ broker }),
    }),
  // Start/stop the persistent runner (SPEC §7.5). Privileged surface actions, not agent tools.
  startLiveRunner: (broker: string) =>
    request<LiveRunnerResponse>("/live/runner/start", {
      method: "POST",
      body: JSON.stringify({ broker }),
    }),
  saveRunnerSettings: (broker: string, settings: LiveDecisionSettings) =>
    request<LiveDecisionBudget>(`/live/runner/settings?broker=${encodeURIComponent(broker)}`, {
      method: "PUT",
      body: JSON.stringify(settings),
    }),
  stopLiveRunner: (broker: string) =>
    request<LiveRunnerResponse>("/live/runner/stop", {
      method: "POST",
      body: JSON.stringify({ broker }),
    }),
};

// --- Scheduled research types ---

export interface VerdictItem {
  symbol: string;
  state: string;
  reason: string;
}

export interface VerdictRecord {
  session_id: string;
  recorded_at: number;
  parse: string;
  outcome: string;
  items: VerdictItem[];
  previous: VerdictRecord | null;
}

export interface ScheduledRun {
  revision: string;
  paused?: boolean;
  execution_result?: string | null;
  run_history?: {
    at: number;
    result: string;
    session_id: string | null;
    tokens: number | null;
    project_attachment_failed?: boolean;
    project_filing?: "pending" | "filed" | "failed" | "cancelled";
    filed_project_id?: string;
    project_revision?: string;
    briefing_observed_at?: number;
    filing_attempts?: number;
    filing_retry_at?: number;
  }[];
  id: string;
  prompt: string;
  title: string;
  source_type: "prompt" | "playbook" | "system";
  playbook_slug: string | null;
  end_at: number | null;
  schedule: string;
  next_run_at: number;
  status: string;
  created_at: number;
  last_run_at: number | null;
  consecutive_failures: number;
  last_error: string | null;
  failure_kind: string | null;
  config: Record<string, unknown>;
  timezone: string | null;
  // Delivery is opt-in per monitor: a null channel means results stay in the
  // app, which is what every monitor created before this did.
  delivery_channel: string | null;
  delivery_target: string | null;
  delivery_format: "html" | "pdf" | null;
  protect_pdf: boolean;
  delivery_target_ref: string | null;
  delivery_target_label: string | null;
  delivery_status: string;
  delivery_error: string | null;
  delivery_updated_at: number | null;
  delivery_attempts: number;
  delivery_provider_message_id: string | null;
  /** Research project every run works in (#2518), and the job's note in it once written. */
  project_id?: string | null;
  project_note_id?: string | null;
  // The latest run's parsed verdict, embedded with its predecessor so the list
  // renders a delta in one query. Null until a completed run records one.
  last_verdict: VerdictRecord | null;
}

export interface CreateScheduledRunRequest {
  id?: string;
  title?: string | null;
  prompt: string;
  schedule: string;
  timezone?: string | null;
  end_at?: number | null;
  config?: Record<string, unknown>;
  delivery_channel?: string | null;
  delivery_target?: string | null;
  delivery_format?: "html" | "pdf" | null;
  protect_pdf?: boolean;
  delivery_target_ref?: string | null;
  project_id?: string | null;
}

export interface UpdateScheduledRunRequest {
  title?: string | null;
  /** question prompt reuses the prompt field declared above */
  schedule?: string;
  timezone?: string | null;
  end_at?: number | null;
  config?: Record<string, unknown> | null;
  delivery_channel?: string | null;
  delivery_target?: string | null;
  delivery_target_ref?: string | null;
  delivery_format?: "html" | "pdf" | null;
  protect_pdf?: boolean;
  /** null removes the project. */
  project_id?: string | null;
}

export interface ScheduledResearchProposalJob {
  project_id?: string | null;
  project_note_id?: string | null;
  id: string;
  title: string;
  state: string;
  source: { kind: string; playbook_slug?: string | null; prompt?: string | null };
  schedule: {
    expression: string;
    timezone: string | null;
    next_run_at: number | null;
    end_at: number | null;
  };
  delivery: {
    channel: string | null;
    target_ref: string | null;
    target_label: string | null;
    format?: "html" | "pdf" | null;
    protect_pdf?: boolean;
    status: string;
  };
}

export interface ScheduledResearchProposal {
  type: "scheduled_research.proposal";
  proposal_id: string;
  operation: "create" | "cancel" | "pause" | "resume" | "check";
  status: "pending" | "committed" | "discarded" | "expired";
  expires_at: number;
  job: ScheduledResearchProposalJob;
  job_id?: string | null;
  committed_job_id?: string | null;
}

// --- Swarm types ---

export interface LLMProviderOption {
  backend?: string;
  automatic_model_list?: boolean;
  model_options?: string[];
  name: string;
  label: string;
  api_key_env?: string | null;
  base_url_env: string;
  default_model: string;
  default_base_url: string;
  base_url_options?: string[];
  api_key_required: boolean;
  auth_type?: string;
  login_command?: string | null;
  /** Reasoning effort levels the provider accepts, besides "" (provider default). */
  reasoning_efforts?: string[];
}

export interface LLMSettings {
  effort_rules?: Record<string, { prefixes: string[]; hosts: string[]; levels: string[] }>;
  provider: string;
  model_name: string;
  base_url: string;
  api_key_env?: string | null;
  api_key_configured: boolean;
  api_key_hint?: string | null;
  api_key_required: boolean;
  temperature: number;
  timeout_seconds: number;
  max_retries: number;
  reasoning_effort: string;
  sse_timeout_seconds: number;
  env_path: string;
  providers: LLMProviderOption[];
  saved_base_urls?: Record<string, string>;
}

export interface UpdateLLMSettingsRequest {
  provider: string;
  model_name: string;
  base_url: string;
  api_key?: string;
  clear_api_key?: boolean;
  temperature: number;
  timeout_seconds: number;
  max_retries: number;
  reasoning_effort?: string;
}

export interface ListLLMModelsRequest {
  provider: string;
  base_url?: string;
  api_key?: string;
  refresh?: boolean;
}

export interface CustomProviderProfile {
  id: string;
  label: string;
  base_url: string;
  model: string;
  api_key_configured: boolean;
  active: boolean;
  last_tested_at?: string | null;
}

export interface CustomProviderTestResponse {
  status: "ok";
  test_id: string;
  response_preview: string;
  latency_ms: number;
}

export interface CustomProviderSaveRequest {
  id: string;
  label: string;
  base_url: string;
  model: string;
  api_key: string;
  test_id: string;
}

export interface LLMModelsResponse {
  provider: string;
  models: string[];
  source: "provider" | "default";
  warning_code?:
    | "oauth_discovery_unsupported"
    | "api_key_required"
    | "model_list_unavailable"
    | null;
  /** Model id -> reasoning effort levels it accepts; empty means none. */
  effort_levels?: Record<string, string[]> | null;
  model_labels?: Record<string, string> | null;
  default_effort_levels?: Record<string, string> | null;
}

export interface SourceOrderEntry {
  market: string;
  env_var: string;
  default_order: string[];
  effective_order: string[];
  override?: string[] | null;
  override_invalid: boolean;
}

export interface SourceOrderUpdate {
  market: string;
  /** New order (permutation of default_order). null/omitted = reset to default. */
  order?: string[] | null;
}

export const gildataFeatures = [
  "fin_query",
  "stock_selection",
  "symbol_search",
  "shannon",
  "market_quotes",
  "fund_nav",
  "macro_series",
  "announcements",
  "broker_reports",
] as const;
export type GildataFeature = typeof gildataFeatures[number];

export interface DataSourceSettings {
  gildata_features?: GildataFeature[];
  tushare_token_configured: boolean;
  tushare_token_hint?: string | null;
  gildata_token_configured: boolean;
  gildata_token_hint?: string | null;
  baostock_supported: boolean;
  baostock_installed: boolean;
  baostock_message: string;
  env_path: string;
  source_orders?: SourceOrderEntry[];
}

export interface UpdateDataSourceSettingsRequest {
  gildata_features?: GildataFeature[];
  tushare_token?: string;
  clear_tushare_token?: boolean;
  gildata_token?: string;
  clear_gildata_token?: boolean;
  source_orders?: SourceOrderUpdate[];
}

export interface DeliveryTargetSuggestion {
  target: string;
  kind?: string;
  label?: string;
}

export interface ChannelAdapterStatus {
  name: string;
  display_name: string;
  configured: boolean;
  enabled: boolean;
  available: boolean;
  loaded: boolean;
  running: boolean;
  error?: string;
  install_hint?: string;
  delivery_target_label?: string;
  delivery_target_kind?: string;
  delivery_target_placeholder?: string;
  delivery_target_input_type?: string;
  delivery_target_suggestions?: DeliveryTargetSuggestion[];
}

export interface ChannelRuntimeStatus {
  running: boolean;
  inbound_queue: number;
  outbound_queue: number;
  session_count: number;
  channels: Record<string, ChannelAdapterStatus>;
}

export interface ChannelRuntimeActionResponse extends ChannelRuntimeStatus {
  status: string;
}

export interface ChannelFieldHint {
  key: string;
  type: "text" | "password" | "bool" | "list";
  secret: boolean;
  required: boolean;
  help_key?: string | null;
  /** Closed set of valid values; the panel renders a <select> when present. */
  choices?: string[];
}

export interface ChannelSecretStatus {
  set: boolean;
  masked: string;
}

export interface ChannelConfigEntry {
  display_name: string;
  available: boolean;
  loaded: boolean;
  install_hint: string;
  error: string;
  supports_test: boolean;
  sdk_available: boolean;
  fields: ChannelFieldHint[];
  values: Record<string, unknown>;
  secrets: Record<string, ChannelSecretStatus>;
  pdf_password_configured?: boolean;
}

export interface ChannelsConfigResponse {
  /** Display-only path (home-relative `~/...` or a bare basename), never absolute. */
  config_path: string;
  writable: boolean;
  runtime_running: boolean;
  channels: Record<string, ChannelConfigEntry>;
}

// Merge-patches one channel section: an absent secret field is kept as-is,
// `clear_<field>: true` removes a stored secret, and an enable transition
// auto-verifies credentials unless `skip_verify` is set.
export type ChannelPutBody = {
  config: Record<string, unknown>;
  skip_verify?: boolean;
} & {
  [clearFlag: `clear_${string}`]: boolean | undefined;
};

export interface ChannelPutResult {
  channel: ChannelConfigEntry;
  applied: "refreshed" | "hot_swapped" | "reset" | "deferred";
  reset_reason?: string;
}

export type ChannelTestBody = {
  smtp_only?: boolean;
  config?: Record<string, unknown>;
} & {
  [clearFlag: `clear_${string}`]: boolean | undefined;
};

export interface ChannelTestResult {
  ok: boolean;
  code: "ok" | "invalid_credentials" | "network" | "unsupported";
  detail?: string;
  sdk_available: boolean;
  tested_saved_config: boolean;
}

// --- Types matching backend API contracts ---

export interface RunListItem {
  report_sha256?: string | null;
  run_id: string;
  status: string;
  created_at: string;
  prompt?: string;
  total_return?: number;
  sharpe?: number;
  codes?: string[];
  start_date?: string;
  end_date?: string;
}

export type ReportSource = "review" | "research" | "backtest" | "desk" | "portfolio" | "agent";
export type ReportPart = "metrics" | "trades" | "equity" | "positions" | "targets" | "pdf" | "markdown" | "analysis";
export interface PublishedReport extends RunListItem {
  source: ReportSource;
  evaluation_start_date?: string;
  observed_period?: [string, string];
  project_id?: string;
  project_revision?: string;
  study_action?: LabAction;
  report_hash_origin?: "saved" | "read_time";
  variant: string;
  version: string;
  parts: ReportPart[];
}
export interface ReportPage {
  items: PublishedReport[];
  total: number;
  errors: ReportSource[];
  statuses: string[];
}

async function reportPart<T>(run: string, part: string, scope?: RunDetailParams, refresh = false) {
  const query = new URLSearchParams(reportQuery(scope));
  if (refresh) query.set("refresh", "1");
  const qs = query.size ? "?" + query : "";
  try {
    return await request<T>(`/runs/${encodeURIComponent(run)}/${part}${qs}`);
  } catch (error) {
    if (scope && error instanceof ApiError && error.status === 409) {
      throw new ApiError(i18n.t("projects.changedEvidence"), error.status, error.code);
    }
    throw error;
  }
}

function reportQuery(params?: RunDetailParams) {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(params ?? {})) if (value != null) q.set(key, value);
  return q.size ? "?" + q : "";
}

export interface RunDetailParams {
  version?: string;
  variant?: string;
  report_sha256?: string;
  chart_payload?: "summary";
  chart_symbol?: string;
}

export interface ObservedBar {
  time: string;
  timestamp?: string;
  code?: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number | null;
}

export interface PriceBar extends ObservedBar {
  volume: number;
}

export interface TradeMarker {
  time: string;
  timestamp?: string;
  code?: string;
  side: "BUY" | "SELL";
  price: number;
  qty?: number;
  reason?: string;
  text?: string;
}

export interface EquitySample {
  time: string;
  equity: string | number | null;
  benchmark_equity?: string | number | null;
}

export interface EquityPoint extends EquitySample {
  equity: string | number;
  drawdown: string | number;
}

/** What a chat run card needs from `GET /runs/{id}/preview`. */
export interface RunPreview {
  pine_exists?: boolean;
  curve_deferred?: boolean;
  metrics: BacktestMetrics | null;
  equity_curve: EquityPoint[];
  /** False for plain chat replies, which own a run directory but no report. */
  report_worthy: boolean;
}

/** Monte Carlo fan-chart payload: percentile envelope + sampled paths over trade order. */
export interface MonteCarloEquityPaths {
  steps: number[];
  initial_capital: number;
  actual: number[];
  band_p5: number[];
  band_p25: number[];
  band_p50: number[];
  band_p75: number[];
  band_p95: number[];
  samples: number[][];
}

export interface ValidationData {
  monte_carlo?: {
    actual_sharpe: number;
    actual_max_dd: number;
    p_value_sharpe: number;
    p_value_max_dd: number;
    simulated_sharpe_mean: number;
    simulated_sharpe_std: number;
    simulated_sharpe_p5: number;
    simulated_sharpe_p95: number;
    n_simulations: number;
    n_trades: number;
    sharpe_samples?: number[];
    equity_paths?: MonteCarloEquityPaths;
  } | { error: string };
  bootstrap?: {
    observed_sharpe: number;
    ci_lower: number;
    ci_upper: number;
    median_sharpe: number;
    prob_positive: number;
    confidence: number;
    n_bootstrap: number;
    sharpe_samples?: number[];
    error?: string;
  };
  walk_forward?: {
    n_windows: number;
    windows: Array<{
      window: number;
      start: string;
      end: string;
      return: number;
      sharpe: number;
      max_dd: number;
      trades: number;
      win_rate: number;
    }>;
    profitable_windows: number;
    consistency_rate: number;
    return_mean: number;
    return_std: number;
    sharpe_mean: number;
    sharpe_std: number;
    error?: string;
  };
}

export interface RiskDrawdownPeriod {
  peak: string | null;
  trough: string | null;
  recovery: string | null;
  depth: number;
  duration_bars: number;
}

export type RiskDrawdownEpisodes = {
  basis: "constant_weight_model";
  duration_unit: "bars";
  recovery_rtol: number;
  limit: number;
} & (
  | { available: true; reason: null; total: number; items: RiskDrawdownPeriod[]; current: RiskDrawdownPeriod | null }
  | { available: false; reason: "missing_return_observations" | "empty_path" | "non_finite_wealth" | "non_positive_wealth"; total: null; items: []; current: null }
);

export interface RiskXRayPayload {
  inputs?: {
    symbols?: string[];
    weights?: Record<string, number>;
    aligned_days?: number;
    return_observations?: number;
    first_date?: string;
    last_date?: string;
  };
  concentration?: { hhi?: number; effective_n?: number; top_weight?: number };
  volatility?: { annualized_vol?: number };
  drawdown?: { max_drawdown?: number; episodes?: RiskDrawdownEpisodes };
  tail_risk?: Record<string, unknown>;
  diversification?: Record<string, unknown>;
  correlation?: Record<string, unknown>;
  skipped?: string[];
  warnings?: string[];
}

export interface RebalanceNotesPayload {
  rebalances?: Array<{
    date: string;
    turnover: number;
    entries?: Array<{ code: string; to: number }>;
    exits?: Array<{ code: string; from: number }>;
    top_moves?: Array<{ code: string; from: number; to: number; delta: number }>;
  }>;
  summary?: {
    target_change_count: number;
    /** Legacy key on runs produced before the #1275 execution-evidence fix. */
    rebalance_count?: number;
    turnover_total: number;
    turnover_mean: number;
    turnover_max: number;
    largest_rebalance_date?: string | null;
    rebalance_executed_bars?: number;
    rebalance_executed_fills?: number;
    rebalance_realized_turnover?: number;
  };
}

export interface FactorIcStats {
  ic_mean?: number | null;
  ic_std?: number | null;
  ir?: number | null;
  ic_positive_ratio?: number | null;
  ic_count?: number | null;
  [key: string]: unknown;
}

export interface FactorResult {
  name: string;
  path: string;
  ic_series: Array<{ date: string; ic: number }>;
  ic_stats?: FactorIcStats;
  group_equity: Array<{ date: string } & Record<string, number | string>>;
  n_groups: number;
  long_short_spread: number | null;
  group_final_equity: Record<string, number>;
  truncated?: {
    ic_series?: boolean;
    ic_stats?: boolean;
    group_equity?: boolean;
  };
}

export interface FactorReportPayload {
  exists: boolean;
  factors: FactorResult[];
  ic_correlation: { labels: string[]; matrix: number[][] } | null;
}

// --- Attribution types (GET /runs/{runId}/attribution) ---

export interface AttributionBenchmarkInfo {
  ticker: string | null;
  mode: "auto_equal_weight" | "auto_market" | "explicit";
}

export interface AttributionRollingPoint {
  date: string;
  beta: number;
  alpha_annualized: number;
}

export interface AttributionCumulativePoint {
  date: string;
  portfolio: number;
  benchmark: number;
  /** Portfolio-minus-benchmark cumulative return; plotted as the active line. */
  active: number;
}

export interface AttributionFactor {
  beta: number;
  alpha_per_period: number;
  alpha_annualized: number;
  alpha_t_stat: number;
  r_squared: number;
  n_obs: number;
  rolling_window: number;
  rolling: AttributionRollingPoint[] | null;
  cumulative: AttributionCumulativePoint[];
}

export interface AttributionSectorEntry {
  sector: string;
  portfolio_weight: number;
  benchmark_weight: number;
  portfolio_return: number;
  benchmark_return: number;
  allocation: number;
  selection: number;
  interaction: number;
  total: number;
}

export interface AttributionBrinson {
  mode: "symbol" | "asset_class" | "invested_cash";
  portfolio_return: number;
  benchmark_return: number;
  active_return: number;
  allocation: number;
  selection: number;
  interaction: number;
  sectors: AttributionSectorEntry[];
}

export interface AttributionResponse {
  exists: boolean;
  benchmark: AttributionBenchmarkInfo | null;
  factor: AttributionFactor | null;
  brinson: AttributionBrinson | null;
  notes: string[];
}

/**
 * One provider-reported LLM usage event inside `llm_usage.per_iteration`.
 * Field names mirror the on-disk artifact written by `agent/src/agent/llm_usage.py`.
 * The two `cache_*` keys appear only once the provider reports a cache event for
 * that call, so they are optional — never fabricated.
 */
export interface LlmUsageCall {
  iter: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cache_read_tokens?: number;
  cache_creation_tokens?: number;
}

/**
 * Run-scoped LLM usage summary returned by `GET /runs/{id}` (`RunResponse.llm_usage`,
 * optional on the backend and `null`/absent when the run recorded no usage events).
 */
export interface LlmUsage {
  provider: string;
  model: string;
  totals: {
    input_tokens: number;
    output_tokens: number;
    total_tokens: number;
    calls: number;
    /** Present only after a provider cache event, like the per-iteration keys. */
    cache_read_tokens?: number;
    cache_creation_tokens?: number;
  };
  per_iteration: LlmUsageCall[];
  updated_at: string;
}

export interface RunData {
  status: string;
  run_id: string;
  prompt?: string;
  elapsed_seconds?: number;
  run_directory?: string;
  run_stage?: string;
  run_context?: Record<string, unknown>;

  metrics?: BacktestMetrics;
  artifacts?: ArtifactInfo[];
  run_card?: RunCard;
  /** Provider-reported AgentLoop usage summary; null/absent when the run recorded no usage events. */
  llm_usage?: LlmUsage | null;
  risk_xray?: RiskXRayPayload;
  rebalance_notes?: RebalanceNotesPayload;
  validation?: ValidationData;
  has_factor_artifacts?: boolean;

  chart_symbols?: string[];
  price_series?: Record<string, PriceBar[]>;
  indicator_series?: Record<string, Record<string, IndicatorPoint[]>>;
  trade_markers?: TradeMarker[];
  equity_curve?: EquityPoint[];
  trade_log?: Array<Record<string, string>>;
  /** Full equity.csv rows (timestamp/equity/drawdown as strings); not capped like equity_curve. */
  artifacts_equity_csv?: Array<Record<string, string>>;
  artifacts_metrics_csv?: Array<Record<string, string>>;
  artifacts_trades_csv?: Array<Record<string, string>>;
  /** Filled portfolio weights per date (rows: {timestamp, <symbol>: weight-string}). */
  artifacts_positions_csv?: Array<Record<string, string>>;
  /** Requested target weights per date, same row shape as artifacts_positions_csv. */
  artifacts_target_positions_csv?: Array<Record<string, string>>;
  run_logs?: Array<{ source?: string; line_number?: number; message?: string }>;
}

// --- Positions sector-map types (GET /runs/{runId}/positions/sectors) ---

/** Asset classes reported by the backend sector-map endpoint. */
export type SectorAssetClass =
  | "a_share"
  | "us_equity"
  | "hk_equity"
  | "india_equity"
  | "kr_equity"
  | "jp_equity"
  | "ca_equity"
  | "ar_equity"
  | "br_equity"
  | "uk_equity"
  | "taiwan_equity"
  | "vietnam_equity"
  | "europe_equity"
  | "index"
  | "crypto"
  | "futures"
  | "forex";

export interface SectorInfo {
  asset_class: SectorAssetClass;
  /** Resolved industry name, or null when unresolved / not applicable. */
  industry: string | null;
  /** Provenance of `industry` (e.g. "eastmoney"), null when unresolved. */
  industry_source: string | null;
}

export interface SectorMapResponse {
  ok: boolean;
  run_id?: string;
  resolved_at?: string;
  cached?: boolean;
  symbols: Record<string, SectorInfo>;
  unresolved?: string[];
  /** Total symbol columns in positions.csv (may exceed `symbol_limit`). */
  total_symbols?: number;
  /** Max symbols that receive a network industry lookup per resolve. */
  symbol_limit?: number;
  /** Present when the run has no positions artifact. */
  note?: string;
}

/**
 * Fetch the resolved sector map for one run's positions artifact.
 * Uses the same auth-header + error-envelope conventions as every other
 * fetcher in this module (via the shared `request` helper).
 */
export function fetchRunSectorMap(runId: string, refresh?: boolean, scope?: RunDetailParams): Promise<SectorMapResponse> {
  return reportPart<SectorMapResponse>(runId, "positions/sectors", scope, refresh);
}

export interface RunCardToolTrace {
  tool: "backtest" | "load_data" | "generate_signals";
  started_at: string;
  ended_at: string;
  status: "ok" | "error" | "cancelled";
  args_hash: string;
  result_hash: string;
}

export interface RunCardCitation {
  metric: string;
  artifact_id: string;
  column: string;
  /** One-based data row, excluding the CSV header. */
  row: number;
  sha256: string;
}

export interface AlphaPortfolio {
  ids: string[];
  execution: {
    currency: string;
    fees: number;
    slippage: number;
    fill_ratio: number | null;
    policy: { max_participation: number };
  };
}

export interface RunCard {
  annualisation?: {bars_per_year: number | null};
  alpha_portfolio?: AlphaPortfolio;
  schema_version?: string;
  generated_at?: string;
  run_dir?: string;
  backtest?: Record<string, unknown>;
  reproducibility?: Record<string, unknown>;
  data_sources?: string[];
  metrics?: Record<string, unknown>;
  // Carried alongside `metrics`, which is scalar-only: dict/list-shaped metrics
  // (e.g. which sleeve a plan rejection dropped) reach the card here.
  structured_metrics?: Record<string, unknown>;
  validation?: unknown;
  warnings?: string[];
  artifacts?: RunCardArtifact[];
  tool_traces?: RunCardToolTrace[];
  citations?: RunCardCitation[];
  [key: string]: unknown;
}

export interface RunCardArtifact {
  path: string;
  size_bytes: number;
  sha256: string;
}

export interface BacktestMetrics {
  final_value: number;
  total_return: number | null;
  annual_return: number | null;
  max_drawdown: number | null;
  sharpe: number | null;
  win_rate: number;
  trade_count: number;
  [key: string]: number | null;
}


export interface IndicatorPoint {
  time: string;
  value: number;
}

export interface ArtifactInfo {
  name: string;
  path: string;
  type: string;
  size: number;
  exists: boolean;
}

export interface PineScriptResult {
  exists: boolean;
  content: string | null;
}

export interface SessionItem {
  pinned_at?: string | null;
  session_id: string;
  title?: string;
  status?: string;
  created_at?: string;
  updated_at?: string;
  last_attempt_id?: string;
  forked_from_session_id?: string | null;
  forked_from_turn_id?: string | null;
}

export type ModelChoice = { provider: string; model: string; reasoning_effort: string };
export interface LLMReadiness {
  ready: boolean;
  provider: string;
  model: string;
  source: "saved_settings" | "process_environment" | "session" | "server_default";
  reason: "missing_provider" | "missing_model" | "missing_key" | "missing_login" | "unavailable" | null;
}

export interface SessionModelSelection {
  session_id: string;
  source: "session" | "inherited";
  provider: string | null;
  model: string | null;
  reasoning_effort: string | null;
  error: string | null;
  turn_running: boolean;
  applies_from: "next_turn";
}

// --- Goal types ---

export type GoalStatus =
  | "active"
  | "paused"
  | "waiting_user"
  | "needs_refresh"
  | "insufficient_evidence"
  | "compliance_blocked"
  | "blocked"
  | "budget_limited"
  | "usage_limited"
  | "complete"
  | "cancelled"
  | "superseded";

export type GoalRiskTier =
  | "research_general"
  | "market_specific_short_term"
  | "personalized_advice_or_position_sizing";

export interface GoalRecord {
  goal_id: string;
  session_id: string;
  status: GoalStatus;
  objective: string;
  ui_summary: string;
  source: string;
  protocol: string;
  risk_tier: GoalRiskTier;
  token_budget?: number | null;
  tokens_used: number;
  turn_budget?: number | null;
  turns_used: number;
  time_budget_seconds?: number | null;
  time_used_seconds: number;
  budget_wrapup_sent: boolean;
  created_at: string;
  updated_at: string;
  completed_at?: string | null;
  recap?: string | null;
}

export interface GoalClaim {
  claim_id: string;
  goal_id: string;
  session_id: string;
  claim_type: string;
  text: string;
  status: string;
  created_at: string;
  updated_at: string;
}

export interface GoalCriterion {
  criterion_id: string;
  goal_id: string;
  session_id: string;
  text: string;
  required: boolean;
  status: string;
  freshness_requirement?: string | null;
  protocol_step?: string | null;
  created_at: string;
  updated_at: string;
}

export interface GoalEvidence {
  evidence_id: string;
  goal_id: string;
  session_id: string;
  text: string;
  criterion_id?: string | null;
  claim_id?: string | null;
  evidence_type: string;
  tool_call_id?: string | null;
  run_id?: string | null;
  source_provider?: string | null;
  source_type?: string | null;
  source_uri?: string | null;
  symbol_universe: string[];
  benchmark: string[];
  timeframe?: string | null;
  method?: string | null;
  assumptions: Record<string, unknown>;
  artifact_path?: string | null;
  artifact_hash?: string | null;
  retrieved_at: string;
  data_as_of?: string | null;
  freshness_status: string;
  verification_status: string;
  confidence?: string | null;
  caveat?: string | null;
  contradicts_claim_ids: string[];
  created_at: string;
}

export interface GoalSnapshot {
  goal: GoalRecord;
  claims: GoalClaim[];
  criteria: GoalCriterion[];
  evidence: GoalEvidence[];
  evidence_count: number;
}

export interface CreateGoalRequest {
  objective: string;
  criteria?: string[];
  ui_summary?: string;
  protocol?: string;
  risk_tier?: GoalRiskTier;
  token_budget?: number;
  turn_budget?: number;
  time_budget_seconds?: number;
}

export interface UpdateGoalRequest {
  goal_id: string;
  expected_goal_id: string;
  objective?: string;
  ui_summary?: string;
}

export interface UpdateGoalResponse {
  goal: GoalRecord;
  snapshot: GoalSnapshot;
}

export interface GoalAuditRowRequest {
  criterion_id: string;
  result: string;
  evidence_ids?: string[];
  notes?: string;
}

export interface UpdateGoalStatusRequest {
  goal_id: string;
  expected_goal_id: string;
  status: GoalStatus;
  audit?: GoalAuditRowRequest[];
  recap?: string | null;
}

export interface UpdateGoalStatusResponse {
  goal: GoalRecord;
  snapshot: GoalSnapshot;
}

// --- Alpha Zoo types ---

export interface AlphaListParams {
  zoo?: string;
  theme?: string;
  universe?: string;
  limit?: number;
}

export interface AlphaSummary {
  id: string;
  zoo: string;
  theme: string[];
  universe: string[];
  nickname?: string;
  decay_horizon?: number | null;
  min_warmup_bars?: number | null;
  requires_sector?: boolean;
}

export interface AlphaListResponse {
  status: string;
  alphas: AlphaSummary[];
  total: number;
  returned: number;
  truncated: boolean;
}

export interface AlphaDetail {
  id: string;
  zoo: string;
  module_path?: string;
  meta: Record<string, unknown>;
}

export interface AlphaDetailResponse {
  status: string;
  alpha: AlphaDetail;
  source_code: string;
}

export interface AlphaBenchRequest {
  costs?: { capital: number; borrow_rate: number };
  request_id?: string;
  zoo: string;
  universe: string;
  period: string;
  top?: number;
  alpha_id?: string;
}

export interface AlphaReadiness {
  universes: Record<string, { ready: boolean; reason: "public_data" | "tushare_ready" | "tushare_token_missing" | "tushare_dependency_missing" | "single_asset"; description?: string; metadata_tag: string }>;
  zoo_counts: Record<string, number>;
}

export interface AlphaProgress { n_done: number; n_total: number; current_alpha_id?: string; stage?: "loading_data" | "preparing_returns" | "computing" }
export interface AlphaJobSnapshot<T> { job_id: string; status: "queued" | "running" | "done" | "error"; progress: AlphaProgress; result: T | null; error: string | null }

export interface AlphaBenchTopRow {
  id: string;
  ic_mean: number;
  ir: number;
  theme: string[];
  formula_latex: string;
  category: "alive" | "reversed" | "dead";
}

export interface AlphaDataMeta {
  cost_replay?: {
    alpha_id: string;
    gross_return: number;
    net_return: number;
    capped_orders: number;
    locates?: Array<Record<string,string | number | boolean | null>>;
  };
  fetched_instruments?: number;
  requested_instruments?: number;
  missing_instruments?: string[];
  survivorship_bias?: boolean;
  degraded?: boolean;
}

export interface AlphaBenchResult {
  n_alphas_tested?: number;
  meta?: AlphaDataMeta;
  alive: number;
  reversed: number;
  dead: number;
  skipped?: number;
  top5_by_ir: AlphaBenchTopRow[];
  dead_examples: AlphaBenchTopRow[];
  by_theme: Record<string, { alive: number; reversed: number; dead: number }>;
}

export interface AlphaCompareRequest {
  request_id?: string;
  alpha_ids: string[];
  universe: string;
  period: string;
  /** One of: ir | ic_mean | ic_positive_ratio | ic_count (default ir). */
  sort?: string;
}

export interface AlphaCompareRow {
  rank: number;
  id: string;
  zoo: string;
  ic_mean: number;
  ic_std: number;
  ir: number;
  ic_positive_ratio: number;
  ic_count: number;
  /** `delta_<sort>_vs_best` — gap to the top-ranked alpha on the active metric. */
  [deltaKey: string]: number | string;
}

export interface AlphaCompareSkip {
  id: string;
  reason: string;
}

export interface AlphaCompareResult {
  meta?: AlphaDataMeta;
  universe: string;
  period: string;
  sort: string;
  n_compared: number;
  n_skipped: number;
  winner: string;
  ranking: AlphaCompareRow[];
  skipped: AlphaCompareSkip[];
}

// --- Connector runtime channel types ---

/** One mandate profile inside a `mandate.proposal` event (SPEC Consent §1). */
export interface MandateProfile {
  ordinal: number;
  label: string;
  /** Concrete ticker list, or a structural universe descriptor (e.g. "tech_sector"). */
  universe: string[] | string;
  max_order_usd: number;
  account_funding_usd?: number;
  max_total_exposure_usd?: number;
  daily_trade_cap: number;
  /** "none" for cash-only, otherwise a leverage descriptor/multiple. */
  leverage: string | number;
  instruments: string[];
  notes?: string;
}

/** Account block of a `mandate.proposal` event. */
export interface MandateProposalAccount {
  broker: string;
  type: string;
  funded_by: string;
}

/** Payload of the `mandate.proposal` SSE event (SPEC Consent §1). */
export interface MandateProposal {
  type?: string;
  proposal_id: string;
  session_id?: string;
  intent_normalized?: string;
  account?: MandateProposalAccount;
  ceilings_ref?: string;
  profiles: MandateProfile[];
  funding_note?: string;
  halt_note?: string;
  /** Present only when this proposal was triggered by a mandate breach (SPEC Consent §3). */
  reauth_for?: { breach_id?: string } | null;
}

/** Payload of the `mandate.committed` SSE event (SPEC Consent §1 COMMIT). */
export interface MandateCommitted {
  proposal_id?: string;
  mandate_id?: string;
  consent_record_id?: string;
  selected_ordinal?: number;
  broker?: string;
  /** Resolved limits, surfaced for the compact active-mandate badge. */
  max_order_usd?: number;
  daily_trade_cap?: number;
  expires_at?: string;
}

/** Payload of the `live.halted` SSE event (SPEC Consent §4). */
export interface LiveHalted {
  broker?: string | null;
  tripped_at?: string;
  by?: string;
  reason?: string;
}

/** Payload of the `live.action` SSE event (SPEC Consent §5 audit notify). */
export interface LiveAction {
  audit_id?: string;
  ts?: string;
  kind: string;
  intent_normalized?: string;
  outcome?: string;
  broker?: string;
  remote_tool?: string;
  error?: string | null;
}

export interface CommitMandateRequest {
  broker: string;
  proposal_id: string;
  selected_ordinal: number;
  /** Present only on the adjust path (SPEC Consent §3); null otherwise. */
  adjustments?: Record<string, unknown> | null;
  /** Explicit affirmative consent; the surface sets it on the user's click. */
  consent_ack: boolean;
  session_id?: string;
  account_ref?: string;
  lifetime_days?: number;
}

export interface CommitMandateResponse {
  mandate_id: string;
  consent_record_id: string;
  selected_ordinal?: number;
  broker?: string;
  max_order_usd?: number;
  daily_trade_cap?: number;
  expires_at?: string;
}

export interface HaltLiveResponse {
  halted: boolean;
  broker?: string | null;
  reason: string;
  sentinel: string;
}

export interface LiveAuthorizeResponse {
  broker: string;
  connector_profile: string;
  oauth_token_present: boolean;
  instruction: string;
  note?: string;
}

/** Mandate limits surfaced inside a `GET /live/status` broker entry (SPEC §7.5). */
export interface LiveMandateLimits {
  max_order_notional_usd?: number;
  max_total_exposure_usd?: number;
  max_leverage?: number;
  max_trades_per_day?: number;
  allowed_instruments?: string[];
  allowed_symbols?: string[];
  account_funding_usd?: number;
  [key: string]: unknown;
}

/** Active mandate block of a `GET /live/status` broker entry. */
export interface LiveMandateStatus {
  broker?: string;
  mandate_id?: string;
  account_ref?: string;
  created_at?: string;
  limits?: LiveMandateLimits;
  /** ISO timestamp the mandate auto-expires (SPEC §7.5 #7 proactive expiry). */
  expires_at?: string;
  expires_in_seconds?: number | null;
  expired?: boolean;
}

/** Runner liveness block of a `GET /live/status` broker entry (SPEC §7.5 #3). */
export interface LiveRunnerLiveness {
  broker?: string;
  alive: boolean;
  /** Unix epoch seconds of the last heartbeat tick; null if the runner never started. */
  last_tick?: number | string | null;
  last_tick_age_seconds?: number | null;
}

interface BrokerConnectionStatus {
  profile_id?: string | null;
  transport?: string | null;
  connection_state?: string | null;
  configured?: boolean | null;
  credential_source?: string | null;
  sdk_installed?: boolean | null;
  last_checked_at?: string | null;
  environment_identity?: string | null;
  readonly?: boolean | null;
  capabilities?: string[] | null;
  error_code?: string | null;
  error?: string | null;
}

export interface LiveBrokerAuthStatus extends BrokerConnectionStatus {
  broker: string;
  oauth_token_present: boolean;
  is_live_broker: boolean;
}

export interface ConnectorVerifyResponse extends BrokerConnectionStatus {
  status?: string;
  [key: string]: unknown;
}

/** One broker entry in the `GET /live/status` response. */
export interface LiveBrokerStatus {
  auth: LiveBrokerAuthStatus;
  mandate?: LiveMandateStatus | null;
  runner: LiveRunnerLiveness;
  halted: boolean;
  decision_budget?: LiveDecisionBudget | null;
}

export interface LiveDecisionSettings {
  interval_seconds: number;
  daily_at: string | null;
  timezone: string;
  max_daily_turns: number;
  max_daily_tokens: number;
  max_daily_cost_usd: number | null;
  input_usd_per_million: number | null;
  output_usd_per_million: number | null;
}

export interface LiveDecisionBudget {
  settings?: LiveDecisionSettings;
  usage?: { day: string; turns: number; tokens: number; estimated_cost_usd: number | null; unaccounted_turns: number };
  projected_daily_cost_usd?: number | null;
  error?: string;
}

/** Response of `GET /live/status` (SPEC §7.5 runner status panel + C2). */
export interface LiveStatus {
  brokers: LiveBrokerStatus[];
  global_halted: boolean;
}

/** Response of `POST /live/runner/start|stop`. */
export interface LiveRunnerResponse {
  broker: string;
  started?: boolean;
  already_running?: boolean;
  stopped?: boolean;
  was_running?: boolean;
}

/** A turn that started (HTTP 200). */
export interface SentMessage {
  message_id: string;
  attempt_id: string;
}

/** A message accepted while a turn runs; it joins that turn or starts the next (HTTP 202). */
export interface QueuedMessage {
  status: "queued";
  input_id: string;
  attempt_id: string | null;
  position: number;
}

export type SendMessageResult = SentMessage | QueuedMessage;

export function isQueuedMessage(result: SendMessageResult): result is QueuedMessage {
  return (result as QueuedMessage).status === "queued";
}

/** A message waiting to join a session's conversation. */
export interface PendingInputView {
  input_id: string;
  content: string;
  queued_at?: number | string;
  queued_during?: string | null;
  status: "queued" | "delivering";
}

export interface CancelSessionResult {
  status: string;
  pending_inputs?: PendingInputView[];
}

/** Item types the thread endpoint and item events show a client. */
export type ThreadItemType =
  | "turn_start"
  | "user"
  | "assistant"
  | "tool_result"
  | "plan"
  | "question"
  | "compaction"
  | "turn_end";

/** Client view of one recorded thread item (`display_item` on the server). */
export interface BackgroundTask {
  task_id: string;
  tool: string;
  status: "running" | "cancelling";
  started_at: number;
}

export interface ThreadDisplayItem {
  observed_prices?: import("@/types/agent").ObservedPrices[];
  origin?: "background";
  seq: number;
  /** Epoch seconds. */
  ts: number;
  turn_id: string;
  type: ThreadItemType;
  /** turn_start */
  prompt?: unknown;
  model?: string | null;
  provider?: string | null;
  /** user / assistant / tool_result */
  content?: unknown;
  /** assistant */
  phase?: "commentary" | "final" | null;
  reasoning_content?: string | null;
  tool_calls?: Array<{ id?: string | null; name?: string | null; arguments?: Record<string, string> }>;
  /** tool_result */
  tool_call_id?: string;
  name?: string;
  status?: string | null;
  elapsed_ms?: number | null;
  artifact?: { filename?: string; download_url?: string } | null;
  written_output?: WrittenOutput;
  images?: Array<{ path: string; mime_type?: string; alt?: string; download_url?: string }>;
  plan_id?: string;
  steps?: Array<{ step: string; status: string }>;
  question_id?: string;
  options?: string[];
  allow_free_text?: boolean;
  /** compaction */
  summary?: string | null;
  replaces_through_seq?: number;
  /** Display-only facts retained by session migration. */
  display?: { run_id?: string; metrics?: Record<string, number>; started_at?: number; reasoning_effort?: string };
  /** tool_result of `project_write` that changed the session's project (#2518). */
  project_change?: {
    from?: string | null;
    to?: string | null;
    pinned?: boolean;
    reason?: string;
    name?: string | null;
    message?: string;
  } | null;
  /** turn_end */
  usage?: Record<string, unknown> | null;
  error?: string | null;
  run_dir?: string | null;
}

export interface ThreadPage {
  session_id: string;
  items: ThreadDisplayItem[];
  has_more: boolean;
  /** Highest seq in the thread; the event stream continues live from it. */
  cursor: number;
}

export interface PaperPosition { symbol: string; qty: number; avg_cost: number | string }
export interface PaperSummary {
  interval?: "1D" | "5m";
  shadow?:number;
  id: string; label: string; base_currency: string; mode: "manual" | "strategy";
  cursor_utc: string; hidden: number; legacy_market: string | null;
}
export interface DividendReceivable {
  total: number;
  rate_date: string | null;
  legs: { currency: string; amount: number; value: number; rate: number }[];
}
export interface PaperPoint {
  dividend_receivable?: DividendReceivable;
  date: string; nav_base: string | null; cash_base: string | null; provisional: number;
  gap?: "pending" | "invalid";
  hindsight: number; isolation_level: string | null;
}
export interface PaperAccount extends PaperSummary {
  binding_id?: string | null;
  daily?: {
    status: "waiting" | "settled" | "pending" | "catching_up" | "incident";
    checked: string;
    day: string | null;
    reason?: string | null;
    diagnosis?: string;
    agent_error?: boolean;
    last_success?: string | null;
  };
  comparison?:Comparison|null;
  fx_orders?:{id:string;from_ccy:string;to_ccy:string;from_amount:string;to_amount:string|null;status:string}[];
  cash: Record<string, string>; positions: PaperPosition[]; nav: PaperPoint[]; drawdowns?: Record<string, number>;
  report: {
    periods?: ReturnPeriod[];
    total_return: number | null;
    max_drawdown: number | null;
    gap?: { date: string; reason: "pending" | "invalid" | "excluded" | "nonpositive_base" };
  };
  orders: {id: string; symbol: string; side: string; qty: number; status: string; reason_code?: string}[];
  fills: {id: string; currency?: string | null; fill_instant?: string; session_date: string; symbol: string; side: string; qty: number; price: string; fee: string}[];
  events: {id: number; instant: string; code: string; detail: Record<string,unknown>}[];
  binding_terms?: {status:"pending" | "unverified"} | {
    status:"verified"; first_session:string; market:string; schedule:string; price_basis:string;
    slippage_bps:number; rates:Record<string,string>; report_sha256:string|null; execution_sha256:string;
  };
  versions: {binding_id: string; sha256: string; stored_at_utc: string}[];
}
export interface PaperPreview {
  version: string; symbols: string[];
  differences: {market: "us" | "hk" | "cn_a"; backtest_slippage: number; paper_slippage?: number; whole_shares: boolean};
}
export const paperApi = {
  list: async (hidden = false) => {
    const rows = new Map<string, PaperSummary>();
    const size = 500;
    for (let offset = 0; ; offset += size) {
      const page = await request<PaperSummary[]>(
        `/api/paper-accounts?include_hidden=${hidden}&limit=${size}&offset=${offset}`,
      );
      for (const row of page) {
        if (rows.has(row.id)) throw new Error(i18n.t("paper.accountUnavailable"));
        rows.set(row.id, row);
      }
      if (page.length < size) return Array.from(rows.values());
    }
  },
  get: (id: string) => request<PaperAccount>(`/api/paper-accounts/${encodeURIComponent(id)}`),
  preview: (id: string, pin?: string) => request<PaperPreview>(`/api/paper-strategy?run_id=${encodeURIComponent(id)}${pin ? "&report_sha256=" + encodeURIComponent(pin) : ""}`),
  write: (body: Record<string,unknown>) =>
    request<{id?: string; status?: string; reason?: string; market?: string; binding_id?: string | null; versions?: PaperAccount["versions"]}>("/api/paper-accounts",
      { method: "POST", body: JSON.stringify(body) }, 35000),
};

export interface PersonalVersion {
  error?: "journal_evidence_unavailable"
  opening?:{cash:string;nav:number;holdings:Record<string,number>;costs?:Record<string,string>}
  version: string; source_id: string; through: string; market: string; run_id: string | null
  quarters: {quarter:string; passed:boolean; reason?:string; matched?:number; actual?:number; p?:number; f1?:number}[]
  model: null | { hold:number; stop:number; weight:number; train_end:string; benchmark:string;
    leaves:{id:number; conditions:[string,boolean,number][]; positives:number;total:number}[] }
}
interface ShadowDividends {
  earned: number; journal: number; paid: number; outstanding: number
}
interface ShadowCoverage {
  real: { gross: number; matched: number; ratio: number | null }
  paper: { gross: number; matched: number; ratio: number | null }
  buy_effect: number | null
  sell_effect: number | null
}
export interface ShadowSessionGap {
  execution_coverage?: ShadowCoverage
  dividends?: ShadowDividends
  deviations: NonNullable<Comparison["deviations"]>
  executions: NonNullable<Comparison["executions"]>
  opening_gap: number; gap: number; change: number; position_change: number
  fees_saved: number; price_effect: number | null; matched_sides: number; unmatched_cash: number
  dividend_effect: number; fractional_cash: number; unexplained: number
}
export interface Comparison {
  first_divergence?: {date?:string;stage:string;candidates?:string[];constraints?:string[];decision?:string;version_sha256?:string;reason?:string};
  first_late_decision?: string;
  opening_basis?: "portfolio_snapshot" | "journal" | "unknown";
  activity_source?: "journal";
  journal_version?: string
  evidence_break?: { date: string; check: "transfer" | "decision" | "execution" | "close" };
  source_id:string;version:string;anchor:string; real_through:string; paper_through:string|null
  through:string|null; stopped:boolean; reason:string|null; difference_pp:number|null
  real_periods?: ReturnPeriod[]
  paper_periods?: ReturnPeriod[]
  curve:{date:string;real:number|null;paper:number|null;session_gap?:ShadowSessionGap}[]
  latest_gap?: ShadowSessionGap
  risk?:Record<"real"|"paper",{max_drawdown:number}>
  attribution?: {
    currency: string; gap: number; fees_saved: number; unexplained: number;
    matched_sides?: number; price_effect?: number | null;
    dividends?: ShadowDividends
    execution_coverage?: ShadowCoverage
    unmatched_cash?: number; closing_positions?: number; dividend_effect?: number; fractional_cash?: number;
  }
  activity?:{real:number;paper:number}
  exposure?:{real:number|null;paper:number|null}
  segments?: { version?: string; effective?: string; anchor?: string; opening_journal_version?: string; portfolio_captured_at?: string }[]
  executions?:Record<"real_only"|"paper_only"|"different_sides"|"different_units"|"same_units", number>
  deviations?:{real_only:number;paper_only:number;same_day:number}
}
export type ReturnPeriod = { start: string; end: string; sessions: number } & (
  | { funded: false }
  | { funded: true; twr: number; max_drawdown: number }
);

export interface PersonalResult {
  report_sha256?: string
  account_id?:string;version?:string;run_id?:string;start?:string;end?:string
  execution?:string; sessions?:number;benchmark?:string;metrics?:{below_minimum?:number;minimum_by_symbol?:Record<string,number>;total_return:number;max_drawdown:number;gross_turnover:number;fees:number;total_trades:number}
  variants?:{hold:number;metrics:{total_return:number}}[]
  periods?:{quarter:string;return:number;market_return:number}[]
  windows?: {
    test_start: string; test_end: string
    real_return: number | null; paper_return: number | null
    real_periods?: ReturnPeriod[]; paper_periods?: ReturnPeriod[]
  }[]
}
export const personalApi = {
  list: () => request<PersonalVersion[]>("/api/personal-strategies"),
  execute: (body: Record<string,unknown>) => request<PersonalResult>("/api/personal-strategies",
    {method:"POST",body:JSON.stringify(body)},310000)
}


type CombinedAmounts = {
  equity_gap?: Omit<NonNullable<Comparison["attribution"]>, "currency" | "closing_positions"> & {
    opening_gap: number;
    position_change: number;
    fx_effect: number;
  };
} & Record<"real" | "paper", {
  opening: number;
  transfers: number;
  local_pnl: number;
  fx_effect: number;
  closing: number;
}>;

export interface CombinedComparison {
  conflict?: { market: string; symbol: string; date: string };
  accounts?: {
    account_id: string;
    currency: string;
    anchor: string;
    through: string | null;
    stopped: boolean;
    reason: string | null;
    evidence_break?: Comparison["evidence_break"];
    opening_basis?: Comparison["opening_basis"];
    reporting?: CombinedAmounts;
    native?: CombinedAmounts;
  }[];
  attribution?: CombinedAmounts & {
    opening_fx_date: string | null;
    by_currency: Record<string, CombinedAmounts>;
  };
  currency: string;
  anchor: string | null;
  through: string | null;
  reason: string | null;
  difference_pp: number | null;
  real_nav?: number;
  paper_nav?: number;
  real_periods?: ReturnPeriod[];
  paper_periods?: ReturnPeriod[];
  curve: {date:string;real:number|null;paper:number|null;fx_date:string|null}[];
}
export const combineShadows = (account_ids: string[],base_currency:string) =>
  request<CombinedComparison>("/api/personal-strategies", {
    method: "POST",body:JSON.stringify({action:"combine",account_ids,base_currency})
  },310000);
