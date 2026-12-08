# MemoryMesh frontend integration reference

This reference was derived from the checked-in FastAPI route declarations and
Pydantic schemas, then cross-checked against the running OpenAPI document at
`http://localhost:8001/openapi.json` once the backend became available. The
OpenAPI document reported title `MemoryMesh`, the Bearer `HTTPBearer` security
scheme, and the routes listed below. Recheck this map against the deployment
backend before release. No backend endpoint or schema was changed for the
frontend.

## Authentication and tenant context

- `POST /api/v1/auth/login` is public. Request: `{ "email", "password",
  "tenant_slug" }`. Response: `{ "access_token", "token_type": "bearer",
  "expires_in" }`.
- `GET /api/v1/auth/me` requires `Authorization: Bearer <access_token>` and
  returns `user_id`, `email`, `tenant_id`, `tenant_slug`, and `role`.
- The frontend keeps the short-lived access token in `sessionStorage` for this
  tab, sends it as a Bearer token, and clears it on `401`. There is no refresh
  token or cookie-based session endpoint in the current contract.
- Tenant selection is resolved by the backend from the authenticated
  membership. The frontend never sends `tenant_id` as a query/body override.
- In development only, backend configuration may allow an unauthenticated
  demo-tenant bypass. This frontend still uses the login flow and does not rely
  on the bypass.
- Most route errors use FastAPI's `{ "detail": ... }` body. Common statuses are
  `401` (missing/expired token), `403` (role/tenant permission), `404` (not
  found), `409` (state/idempotency conflict), and `422` (validation). Auth
  configuration/history maintenance may return `503`; extraction may return
  `502` for provider/output failure.

The backend does not currently configure CORS. The frontend uses a Next.js
same-origin server proxy at `/backend-api/*` to the server-only
`MEMORYMESH_API_BASE_URL`, so browser requests do not require a backend change
or cross-origin credentials.

## Supported routes used by the frontend

The API also exposes public operational probes: `GET /`, `GET /live` and
`GET /health/live` are liveness endpoints; `GET /ready`, `GET /health/ready`,
and `GET /health` require the database to be connected and at the current
Alembic head. These health routes do not need tenant authentication.

| Method and path | Request / query | Response and notes |
|---|---|---|
| `GET /api/v1/memories` | `subject_entity_id`, `predicate`, `status`, `limit` (1–100), `offset` | `items` of claim details plus `total`, `limit`, `offset`; ordered by claim creation descending. Used for archive counts/list. |
| `GET /api/v1/memories/{claim_id}` | Claim UUID | `claim`, `evidence`, `conflict_ids`, `historical_version_count`. |
| `POST /api/v1/memories/query` | `query` (required, max 2000), optional `entity_name`, `entity_type`, `predicate`, timezone-aware `as_of_valid_time`, `known_as_of`, `known_as_of_revision`, `scope`, and `limit` (1–50) | Deterministic policy response: `status` (`ANSWER`, `QUALIFIED_ANSWER`, `CLARIFY`, `ABSTAIN`), nullable `answer`, `reason`, `claims`, `evidence`, `conflicts`, entity matches, reconciliation outcomes, completeness/truncation flags, and historical metadata. `/api/v1/memories/search` and `/api/v1/memory/query` are route aliases. |
| `POST /api/v1/ingestions` | `content` (required, max 100000), optional `source_type`, `source_ref`, timezone-aware `occurred_at`, `metadata`, `idempotency_key` | HTTP `202`; `ingestion_id`, `episode_id`, `status`, `created`. A queued/accepted response does not mean extraction completed. |
| `GET /api/v1/ingestions/{ingestion_id}` | Episode UUID | Ingestion status plus original `content`, source fields, `occurred_at`, and `recorded_at`. Used to poll processing and inspect original source text. |
| `POST /api/v1/ingestions/{episode_id}/extract` | No body | Calls the configured provider synchronously; returns `episode_id`, `status` (`completed` or `already_completed`), `claim_count`, and `claim_ids`. Normal ingestion uses the worker queue; the UI calls this only after a failed job when the user explicitly selects “Retry extraction now.” |
| `POST /api/v1/memories/structured` | `content`, 1–100 structured `claims` (subject name/type, predicate, exactly one scalar object or object entity, optional aware valid-time values/scope/confidence, and exact `supporting_quote`), required `idempotency_key`; optional source fields | HTTP `201`; episode/ingestion IDs, `claim_ids`, `created`, and `replayed`. Deterministic caller-supplied claims; no provider call. |
| `GET /api/v1/entities` | Optional exact normalized `name`, `entity_type`, `limit` (1–100), `offset` | `items` with entity ID/name/type/claim count and pagination total. |
| `GET /api/v1/entities/{entity_id}` | Entity UUID | Entity summary with `claims` and their `evidence`. |
| `GET /api/v1/entities/{entity_id}/timeline` | Entity UUID, `limit` (1–100), `offset` | Version records with claim/status, valid-time fields, tenant revision and logical system-time bounds. Reports `historical_coverage: versioned_records_only`; unavailable baselines are not fabricated. |
| `GET /api/v1/claims/{claim_id}/timeline` | Claim UUID, `limit`, `offset` | Versioned claim records and evidence attribution. |
| `GET /api/v1/conflicts` | Optional `status`, `conflict_type`, `limit` (1–100), `offset` | Paginated case summaries. |
| `GET /api/v1/conflicts/{conflict_id}` | Conflict UUID | Case summary, associated claims, evidence, and decisions. |
| `POST /api/v1/conflicts/{conflict_id}/resolve` | `Idempotency-Key`; body: decision type (`accept`, `reject`, `supersede`, `defer`), selected claim where required, rationale, optional evidence IDs | Reviewer decision response. Owner/admin/reviewer only. A reviewer selection is not independent factual verification. |
| `POST /api/v1/conflicts/{conflict_id}/dismiss` | `Idempotency-Key`; body: rationale, optional evidence IDs | Administrative dismissal response. Owner/admin/reviewer only; does not resolve the factual disagreement. |
| `POST /api/v1/conflicts/from-audit/{audit_event_id}` | Audit event UUID; no body | Materializes an eligible audit-only reconciliation pair into a conflict case. Owner/admin/reviewer only. |
| `GET /api/v1/audit` | Optional action/resource filters; `limit` (1–100), `offset` | Paginated tenant audit events. Owner/admin/reviewer only. |
| `POST /api/v1/claims/{claim_id}/retract` and `POST /api/v1/memories/{claim_id}/retract` | `Idempotency-Key`; optional expected version, reason code, rationale, optional supporting evidence IDs | Retraction response with retracted status, tenant revision and timestamp. Authenticated tenant members; preserves claim history. |
| `POST /api/v1/claims/merge` | `Idempotency-Key`; 2–20 unique `claim_ids` and a reason | Merge operation result with canonical claim ID, claim IDs, tenant revision and replay status. Owner/admin/reviewer only. |
| `POST /api/v1/claims/merge/{operation_id}/reverse` | `Idempotency-Key`; reason | Reversal operation result. Owner/admin/reviewer only. |
| `GET /api/v1/tenants/members` | `limit` (1–100), `offset` | Paginated memberships for the authenticated tenant. Owner/admin only. |
| `POST /api/v1/tenants/members` | Email, password, role | Creates a tenant member (HTTP `201`). Owner/admin; admins cannot grant owner/admin. |
| `POST /api/v1/tenants/memberships` | Existing account email, role | Adds an existing user to this tenant (HTTP `201`). Owner/admin. |
| `PATCH /api/v1/tenants/members/{user_id}` | Role and `is_active` | Updates a tenant membership. Owner/admin; last active owner protection applies. |

## Contract boundaries and unavailable capabilities

- There is no episode collection/list endpoint. The archive shows the latest
  claims returned by `GET /api/v1/memories`, not a fabricated recent-ingestions
  feed. Its totals are the actual claim/entity/open-and-under-review case totals
  returned by the corresponding endpoints.
- There is no standalone evidence endpoint. Evidence is read through memory,
  entity, query, and conflict responses. The source episode can be fetched by its
  `episode_id` using `GET /api/v1/ingestions/{id}`.
- There is no graph/relationship endpoint. The index only displays explicit
  entity references already present on claims.
- There is no general cross-entity chronology endpoint. The UI uses the entity
  timeline route and labels its valid-time and system-revision fields
  separately. A logical system timestamp is not presented as exact commit time.
- Memory query supports transaction-time selectors, but this first UI exposes
  valid-time date filtering only. It does not imply full historical coverage.
- API response schemas currently return claims and evidence with bounded lists;
  retrieval completeness flags are displayed when the policy reports omissions.

## API client and route usage

The client sends JSON requests through `/backend-api` and attaches the Bearer
token from session storage. The proxy destination is configured by
`MEMORYMESH_API_BASE_URL` (default `http://localhost:8001`). Auth/session
expiration, validation errors, permission failures, provider failures, and
processing states are represented from the actual HTTP status and response
fields rather than local mock data.
