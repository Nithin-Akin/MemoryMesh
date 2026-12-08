export type Role = "owner" | "admin" | "member" | "reviewer";
export type EntityType = "person" | "organization" | "place" | "concept" | "other";
export type ClaimStatus =
  | "pending"
  | "accepted"
  | "rejected"
  | "superseded"
  | "disputed"
  | "merged"
  | "retracted";

export interface CurrentUser {
  user_id: string;
  email: string;
  tenant_id: string;
  tenant_slug: string;
  role: Role;
}

export interface LoginResponse {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
}

export interface Page<T> {
  items: T[];
  limit: number;
  offset: number;
  total: number;
}

export interface AuditEvent {
  audit_event_id: string;
  tenant_revision: number | null;
  actor: string;
  action: string;
  resource_type: string;
  resource_id: string | null;
  description: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface Claim {
  claim_id: string;
  subject_entity_id: string;
  subject_entity_name: string;
  predicate: string;
  object_value: string | null;
  object_data: unknown;
  object_entity_id: string | null;
  object_entity_name: string | null;
  status: ClaimStatus;
  confidence: number | null;
  valid_from: string | null;
  valid_to: string | null;
  valid_from_state?: "known" | "unknown" | "unbounded" | null;
  valid_to_state?: "known" | "unknown" | "unbounded" | null;
  scope: Record<string, unknown> | null;
  scope_normalization_version?: string | null;
  scope_state: "unknown" | "global" | "scoped";
}

export interface Evidence {
  evidence_id: string;
  claim_id: string;
  canonical_claim_id?: string | null;
  episode_id: string;
  evidence_type: "supporting" | "contradicting" | "contextual";
  quote: string | null;
  confidence: number | null;
}

export interface MemoryDecision {
  decision_id: string;
  audit_event_id: string | null;
  decision_type: "accept" | "reject" | "supersede" | "defer" | "dismiss";
  selected_claim_id: string | null;
  rationale: string;
  decision_method: string;
  decided_by: string;
  confidence: number | null;
  evidence_ids: string[];
  superseded_claim_ids: string[];
  case_status_after: "open" | "under_review" | "resolved" | "dismissed";
  decided_at: string;
  created_at: string;
}

export interface ConflictSummary {
  conflict_id: string;
  conflict_type: string;
  status: "open" | "under_review" | "resolved" | "dismissed";
  severity: "low" | "medium" | "high";
  description: string | null;
  created_at: string;
  updated_at: string;
}

export interface ConflictDetails extends ConflictSummary {
  case_version_no: number;
  claims: Claim[];
  evidence: Evidence[];
  decisions: MemoryDecision[];
}

export interface EntityItem {
  entity_id: string;
  name: string;
  entity_type: EntityType;
  claim_count: number;
}

export interface EntityDetails extends EntityItem {
  claims: Claim[];
  evidence: Evidence[];
}

export interface EntityTimelineItem {
  claim_id: string;
  claim_version_id: string;
  version_no: number;
  system_revision_from: number;
  system_revision_to: number | null;
  system_valid_from: string;
  system_valid_to: string | null;
  predicate: string;
  object_value: string | null;
  object_data: unknown;
  object_entity_id: string | null;
  object_entity_name: string | null;
  status: ClaimStatus;
  valid_from: string | null;
  valid_to: string | null;
  scope: Record<string, unknown> | null;
}

export interface EntityTimelinePage extends Page<EntityTimelineItem> {
  entity_id: string;
  historical_coverage: "versioned_records_only";
}

export interface MemoryDetails {
  claim: Claim;
  evidence: Evidence[];
  conflict_ids: string[];
  historical_version_count: number;
}

export interface IngestionResponse {
  ingestion_id: string;
  episode_id: string;
  status: "received" | "queued" | "processing" | "completed" | "failed";
  created: boolean;
}

export interface IngestionDetail extends IngestionResponse {
  source_type: string;
  source_ref: string | null;
  content: string;
  occurred_at: string | null;
  recorded_at: string;
}

export interface ExtractionResponse {
  episode_id: string;
  status: "completed" | "already_completed";
  claim_count: number;
  claim_ids: string[];
}

export interface MemoryQueryResponse {
  status: "ANSWER" | "QUALIFIED_ANSWER" | "CLARIFY" | "ABSTAIN";
  answer: string | null;
  reason: string;
  claims: Claim[];
  evidence: Evidence[];
  conflicts: Array<{
    conflict_id: string;
    conflict_type: string;
    status: ConflictSummary["status"];
    severity: ConflictSummary["severity"];
    description: string | null;
    claim_ids: string[];
    decisions: MemoryDecision[];
  }>;
  entity_matches: Array<{ entity_id: string; name: string; entity_type: EntityType }>;
  reconciliation_outcomes: Array<{
    audit_event_id: string;
    outcome: string;
    claim_ids: string[];
    evidence_ids: string[];
    reason: string | null;
    temporal_comparison: string | null;
    conflict_case_id: string | null;
  }>;
  retrieval_completeness: Record<string, boolean>;
  known_as_of: string | null;
  known_as_of_revision: number | null;
  resolved_system_timestamp: string | null;
  historical_coverage_complete: boolean;
}

export interface ClaimTimelineItem {
  claim: Claim;
  version_no: number;
  system_revision_from: number;
  system_revision_to: number | null;
  system_valid_from: string;
  system_valid_to: string | null;
  change_operation_id: string;
  snapshot_hash: string;
  evidence: Evidence[];
}

export interface ClaimTimelineResponse {
  claim_id: string;
  historical_coverage: "versioned_records_only";
  items: ClaimTimelineItem[];
  limit: number;
  offset: number;
  total: number;
}
