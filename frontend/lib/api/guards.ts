import type { CurrentUser, IngestionResponse, LoginResponse, MemoryQueryResponse } from "./types";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isLoginResponse(value: unknown): value is LoginResponse {
  return isRecord(value)
    && typeof value.access_token === "string"
    && value.token_type === "bearer"
    && typeof value.expires_in === "number"
    && value.expires_in > 0;
}

export function isCurrentUser(value: unknown): value is CurrentUser {
  return isRecord(value)
    && typeof value.user_id === "string"
    && typeof value.email === "string"
    && typeof value.tenant_id === "string"
    && typeof value.tenant_slug === "string"
    && ["owner", "admin", "member", "reviewer"].includes(String(value.role));
}

export function isIngestionResponse(value: unknown): value is IngestionResponse {
  return isRecord(value)
    && typeof value.ingestion_id === "string"
    && typeof value.episode_id === "string"
    && ["received", "queued", "processing", "completed", "failed"].includes(String(value.status))
    && typeof value.created === "boolean";
}

export function isMemoryQueryResponse(value: unknown): value is MemoryQueryResponse {
  return isRecord(value)
    && ["ANSWER", "QUALIFIED_ANSWER", "CLARIFY", "ABSTAIN"].includes(String(value.status))
    && (typeof value.answer === "string" || value.answer === null)
    && typeof value.reason === "string"
    && Array.isArray(value.claims)
    && Array.isArray(value.evidence)
    && Array.isArray(value.conflicts)
    && isRecord(value.retrieval_completeness);
}
