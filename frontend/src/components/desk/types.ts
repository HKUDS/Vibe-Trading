export interface DeskNeed {
  need_id: string;
  data_surface: string;
  tool_name?: string | null;
  required?: boolean;
}

export interface DeskPort {
  name: string;
  schema: string;
  multiple?: boolean;
}

interface CardFields {
  methods?: string[] | null;
  input_ports?: DeskPort[] | null;
  output_fields?: DeskPort[] | null;
  data_requirements?: DeskNeed[] | null;
}

export interface DeskCard extends CardFields {
  role_id: string;
  revision: number;
  name_en: string;
  name_zh: string;
  group: string;
  modes: (CardFields & { name: string })[];
}

export interface DeskRoleLibrary {
  cards: DeskCard[];
  lenses: string[];
  max_debate_rounds: number;
}

export interface DeskCatalog {
  templates: string[];
  definitions: string[];
  migration_report?: string;
}

export interface DeskVariable {
  name: string;
  value_type: string;
  required?: boolean;
  default?: string | number | boolean | null;
}

export interface DeskPlan {
  definition_id: string;
  revision: number;
  schema_version: number;
  as_of: string | null;
  variables: DeskVariable[];
  data_requirements: DeskNeed[];
  budget: { tokens: number | null; requests: number | null; seconds: number | null };
}

export type DeskKind = "collect" | "role" | "debate" | "review" | "chair" | "report";

export interface DeskStepLabel {
  kind: DeskKind;
  name_en?: string;
  name_zh?: string;
}

export interface DeskPosition { x: number; y: number }

export interface DeskExecution {
  model_name?: string;
  max_iterations?: number;
  timeout_seconds?: number;
  max_retries?: number;
}

export interface DeskHandoff {
  source: string;
  path: string;
  copy_to: string;
  execution: boolean;
}

export interface DeskNode {
  node_id: string;
  kind: DeskKind;
  role_ref?: { role_id: string; revision: number } | null;
  execution?: DeskExecution;
  handoffs?: DeskHandoff[];
  evidence_handoffs?: { source: string; kinds: string[] }[];
  tool_allowlist?: string[];
  skill_allowlist?: string[];
  mode?: string | null;
  position?: DeskPosition | null;
  inputs?: DeskPort[];
  additional_inputs?: DeskPort[];
  outputs?: DeskPort[];
  lenses?: { ref: string; skill?: string }[];
  parameters?: { rounds?: number | null };
}

export interface DeskBinding {
  output_port: string;
  input_port: string;
  required?: boolean;
}

export interface DeskEdge {
  source: string;
  target: string;
  binding?: DeskBinding | null;
}

export interface DeskPlaybookOptions {
  deliver_by?: string;
  synthesis_only?: boolean;
  supplied_only?: boolean;
  adaptive?: boolean;
  locked?: string[];
  stages?: string[][];
  required?: Record<string, boolean>;
  blind_pairs?: [bull: string, bear: string][];
  pair_rounds?: Record<string, number>;
  report_sections?: (string | { title: string; role: "decision" })[];
  goal?: string;
}

export interface DeskDefinition {
  definition_id: string;
  display_name?: string | null;
  revision: number;
  schema_version: number;
  nodes: DeskNode[];
  edges: DeskEdge[];
  variables?: DeskVariable[];
  as_of?: string | null;
  playbook?: DeskPlaybookOptions;
}

export interface DeskRunSummary {
  id: string;
  definition_id: string;
  revision?: number;
  display_name?: string;
  status: string;
  created_at: string;
  lead?: DeskLeadRun;
}

export interface DeskLeadRun {
  deliver_by?: string;
  synthesis_only?: boolean;
  supplied_only?: boolean;
  workflow_changes?: {
    action: "invite" | "consult" | "revise";
    caller: string;
    step_id: string;
    role: string;
    consulted?: string | null;
    brief?: boolean;
    independent?: boolean;
    after: string[];
  }[];
  run_id: string;
  title: string;
  status: "pending" | "running" | "complete" | "partial" | "failed";
  summary: string;
  error: string | null;
  unverified_count: number;
  evidence_ids: string[];
  missing_steps: string[];
  required_progress?: { completed: number; total: number };
  subtasks: {
    attempt_id: string;
    step_id: string;
    role_id: string;
    status: "running" | "complete" | "partial" | "failed";
    tokens_used: number | null;
    elapsed_seconds: number | null;
  }[];
  usage: {
    tokens_used?: number | null;
    token_budget?: number | null;
    requests?: number | null;
    unavailable_requests?: number | null;
  };
  report_markdown?: string | null;
}

export interface DeskEvidenceRecord {
  evidence_id: string;
  subject: string;
  field: string | null;
  source: string;
  locator: string;
  value: unknown;
  unit: string | null;
  currency: string | null;
  adjustment: string | null;
  observed_at: string | null;
  available_at: string | null;
  retrieved_at: string;
}

export interface DeskEvidence {
  node_id: string;
  snapshot: { snapshot_id: string; version: number; evidence_ids: string[] };
  projection: { records: DeskEvidenceRecord[]; as_of: string; projection_hash: string };
}

type Side = "bull" | "bear";

export interface DeskDebate {
  node_id: string;
  rounds: {
    number: number;
    snapshot_id: string;
    claims: { claim_id: string; side: Side; text: string; evidence_ids: string[]; reversal_condition: string }[];
    rebuttals: {
      target_claim_id: string;
      side: Side;
      stance: "support" | "challenge" | "concede" | "insufficient";
      text: string;
      evidence_ids: string[];
    }[];
  }[];
  unresolved: { reason: string; claim_id: string | null; side: Side | null }[];
}
