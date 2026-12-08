
# MemoryMesh — Implementation Status

Last updated: December 8, 2026

This document records the implementation snapshot and its evidence. The release
deployment and closure-pass acceptance state is maintained in
[`FINAL_SYSTEM_STATUS.md`](FINAL_SYSTEM_STATUS.md); consult that report for the
latest test, migration, deployment, and outstanding acceptance results.

## 1. Completed infrastructure

### Backend

- FastAPI application initialized.
- Root endpoint implemented.
- Database health endpoint implemented.
- Environment-based configuration using Pydantic Settings.
- SQLAlchemy database engine configured.
- PostgreSQL connection verified.
- Signed JWT authentication and tenant membership/role checks.
- PostgreSQL outbox worker with leases, retries and durable failure status.
- Liveness, readiness and health endpoints.
- Production configuration fails closed when the JWT signing secret is missing, a placeholder, or shorter than 32 bytes.
- Request IDs and structured JSON request/worker logs; readiness checks the expected Alembic head.
- Runtime container dependencies are pinned separately from development and test dependencies.

### Database

- PostgreSQL 17 configured.
- SQLAlchemy models implemented.
- Initial Alembic migration created and successfully applied.
- Ten application tables created.
- UUID primary keys and timestamp mixins implemented.
- JSONB fields used for flexible metadata.

### Database tables

| Table | Implemented purpose |
|---|---|
| tenants | Tenant records |
| episodes | Original memory/source records |
| entities | Normalized entities |
| claims | Structured claims and validity periods |
| evidence | Claim-to-source provenance |
| conflict_cases | Conflict records |
| conflict_case_claims | Conflict-to-claim associations |
| memory_decisions | Recorded resolution decisions |
| audit_events | Auditable system actions |
| outbox_events | Transactional event records |

## 2. Integrity and reliability

The following database behaviors have been verified:

- Cross-tenant claim/entity relationships are rejected.
- Cross-tenant evidence relationships are rejected.
- Cross-tenant conflict and decision relationships are rejected.
- Claim confidence and validity-period constraints work.
- Conflict status and severity constraints work.
- Decision type and confidence constraints work.
- Invalid outbox statuses and negative attempt counts are rejected.
- Outbox lifecycle transitions were manually verified.
- Database transactions correctly roll back test data.

Composite tenant-scoped foreign keys enforce relationship integrity. They do not automatically enforce tenant isolation on SELECT queries. Application-level tenant filtering is still required.

## 3. Temporal data foundation

Claims currently support:

- `valid_from`
- `valid_to`
- `recorded_at`

Claim, conflict-case and decision versions record tenant revisions and logical system-time
intervals. Extraction and reviewed conflict operations write these snapshots atomically;
snapshots are immutable, tenant-scoped, hashed and constrained against overlapping revision
intervals. Evidence-to-claim-version attribution is persisted.

Historical retrieval is available through `POST /api/v1/memories/query` with `known_as_of`
or `known_as_of_revision`. It reads claim, conflict, decision, audit and evidence-attribution
snapshots from one repeatable-read snapshot and reports legacy coverage gaps or integrity
failures. Timestamp cutoffs resolve to the highest tenant revision whose logical timestamp is
at or before the cutoff; the exact revision cursor is authoritative when timestamps tie.
Legacy claims without versions are not represented as historically complete. `recorded_at`
and logical timestamps do not establish exact external commit visibility.

## 4. Performance review

A controlled local benchmark was conducted using synthetic datasets containing:

- 30,000 entities
- 30,000 claims
- 30,000 outbox events
- Three tenants

Query plans and indexes were inspected.

Selected local measurements:

| Query | Observed execution time |
|---|---:|
| Entity lookup | 0.022 ms |
| Direct-ID current claim lookup | 0.015 ms |
| Claims by predicate/status | 0.984 ms |
| Pending outbox retrieval | 0.024 ms |

These are local synthetic benchmark results, not production performance guarantees.

Existing indexes should not be redesigned without measured evidence.

### Evaluation framework

`backend/scripts/evaluate_scenarios.py` validates and runs 72 deterministic,
synthetic, labelled cases against the reconciliation and pure answer policies.
It reports answer accuracy, unsupported-answer rate, conflict detection, scope
and valid-time correctness, abstention quality, provenance completeness, and
whether qualified conflict answers report both sides. It compares simple
append-only and latest-write-wins baselines.

`backend/scripts/evaluate_full.py --output evaluation/reports/run.json` extends
that report with 24 PostgreSQL-backed scenarios: six each for tenant isolation,
historical replay by exact tenant revision, duplicate merge and retraction.
The complete 96-scenario run was verified on a fresh disposable PostgreSQL
database. All reported policy and database category metrics were 1.0, tenant
isolation failures were 0, and unsupported-answer rate was 0.0. On the 72
policy scenarios, append-only baseline accuracy was 0.0833 and latest-write-
wins baseline accuracy was 0.1667.

These are synthetic labelled scenarios, not an external or production
benchmark, and do not establish semantic truth or commit-time wall-clock
reconstruction. The PostgreSQL cases exercise the actual database services;
the baseline comparison applies only to the 72 policy scenarios.

## 5. Automated testing

The pytest suite runs against a fresh disposable PostgreSQL database. The
December 8 revalidation passed **374 tests**. It covers migrations
from empty, immutable history integrity, scope reconciliation, authentication
(including production-secret checks, OpenAPI bearer security, membership
authorization and last-owner protection), request-size limits, readiness
against migration head, structured logging, retraction, outbox retries and
lease renewal, natural-language and structured HTTP-to-PostgreSQL ingestion,
extraction/reconciliation, current and historical query policy, historical
conflict/decision replay, claim and entity timelines, audit listing, canonical
claim merge/reversal, temporal evidence attribution, the deterministic
96-scenario evaluation, and fenced legacy-history baseline creation/recovery
including in-flight writer drain. No pytest warnings were reported in the
December 8 374-test run. Automated tests use fake extractors or mocked HTTP;
they do not make live Gemini API calls.

### Separate live integration verification

Separately from the automated suite, live Gemini + PostgreSQL integration smoke testing succeeded. It verified extraction persistence, evidence verification, audit-event creation, and cleanup. A separate live extraction idempotency check also succeeded: repeating extraction did not create duplicate claims or duplicate extraction-completion audit events. These smoke checks are additional integration evidence, not automated pytest coverage or a guarantee of production behavior.

## 6. Implemented and not yet implemented

### Memory ingestion

- Natural-language episode ingestion API is implemented at `POST /api/v1/ingestions`.
- Original content is persisted in `episodes`; `GET /api/v1/ingestions/{id}` returns it within the configured tenant.
- Tenant context is derived from active authenticated membership. Development mode alone retains the configured demo-tenant bypass; clients cannot choose a tenant in the request body.
- `backend/scripts/seed_demo_tenant.py` creates that configured tenant idempotently; it refuses to silently reactivate a suspended tenant.
- Optional idempotency keys are unique per tenant. Repeating a key with identical input returns the existing episode; reusing it for different input returns `409`.
- Episode occurrence time is optional and timezone-aware when supplied.
- Ingestion creates an `extract_episode` outbox event in the same transaction as the source episode and audit event.
- Migration `8c12a4d9e6f1` adds idempotent ingestion without changing the initial migration.

### Structured extraction

- `POST /api/v1/ingestions/{episode_id}/extract` extracts claims from a stored episode.
- Gemini calls are isolated behind the `ClaimExtractor` interface and use existing `httpx` and Gemini settings; no new runtime dependency was added.
- The Gemini adapter accepts only a completed `STOP` response, rejects safety blocks, missing response fields and malformed JSON, and enforces 4096 output tokens and a 1 MiB response-body limit.
- Trusted extraction instructions use Gemini's system-instruction field separately from untrusted episode text.
- Pydantic supports only string, integer, float, and boolean object values; it rejects nested objects/lists, blank or oversized strings, unsupported entity types, missing objects, invalid temporal intervals, and unknown fields. Names and predicates are stripped; dates must be timezone-aware.
- Evidence quotes must occur exactly in the original episode. Subject, predicate, and object text must also occur in the quote as a lexical grounding check.
- Entity names use Unicode NFKC normalization, whitespace collapse, and casefolding. Exact tenant/type/name matches are reused.
- Claims and evidence persist in one transaction. A completion audit event is committed with them; successful empty extraction is recorded too. Transient provider failures retry with exponential backoff; invalid output, unsupported evidence, and permanent HTTP failures are durably failed for review. Concurrent attempts lock the episode row before persistence and only one result is committed.
- If episode content changes while extraction is in progress, persistence rolls back and the API returns `409`.
- Provider name is part of the small `ClaimExtractor` protocol and is recorded with the model and prompt version.
- The entity audit found **zero existing rows** and zero collisions under the selected normalization. Migration `7bd1c04f8e2a` adds a tenant/type/normalized-name unique index and aborts if duplicate exact keys exist at migration time.
- Migration `c41f7a9d2e60` enforces nonempty claim validity intervals when both boundaries are present (`valid_to > valid_from`); unknown boundaries remain allowed.
- Automated tests cover Gemini response failures, scalar schema types, multiple claims, evidence relationships, empty extraction, repeat and concurrent processing, provider failure/retry, malformed output, unsupported evidence, tenant isolation, changed episode content, and preservation of source text.

Limitations: Automated Gemini adapter HTTP is mocked and automated extraction tests use a fake extractor; live Gemini has been exercised separately as described above. Lexical evidence verification confirms quote presence and lexical grounding, but does not establish semantic entailment or factual truth. Scope is persisted with explicit unknown/global/scoped semantics from migration `2a7c5b4e91d0`; there is no separate claim-type field. Confidence uses the existing `confidence` columns and is not calibrated truth.

### Conflict detection and resolution

- A deterministic reconciliation policy compares only same-tenant, same-subject, same-normalized-predicate claims.
- Typed object comparison handles entity references, normalized strings, integers, floats, and booleans. Cross-type and malformed representations are explicitly incomparable; booleans are not treated as integers.
- Validity intervals use half-open `[valid_from, valid_to)` semantics. Conflict or sequential change is assigned only when both claims have timezone-aware, fully bounded intervals. Missing boundaries remain unresolved; `recorded_at` is not used as valid time.
- Outcomes include duplicate, conflict, sequential change, unresolved, incomparable, scope ambiguity, coexistence, not comparable, and skipped rejected claims. No claim wins by confidence or arrival order.
- Proven conflicts mark eligible pending/accepted claims disputed, create an open `ConflictCase`, associate both claims, preserve evidence, and write an `AuditEvent` with rationale, comparisons, claim IDs, and evidence IDs.
- Sequential and unresolved results preserve claim statuses and validity intervals. Rejected claims are excluded; superseded claims remain comparable historically but are never changed to disputed.
- Reconciliation runs inside extraction's PostgreSQL transaction. Stable-order subject-row locks serialize concurrent comparisons. Existing pair audit events prevent duplicate decisions/cases.
- `Claim.object_data` is typed for the scalar JSON values Phase 2 stores. The reconciliation policy uses persisted claim fields; the follow-up migration `c41f7a9d2e60` adds the strict validity-interval constraint.
- Tenant-scoped conflict review is available through `GET /api/v1/conflicts`, `GET /api/v1/conflicts/{id}`, resolve, dismiss, and audit-pair materialization routes. Production writes require authenticated owner/admin/reviewer membership; request bodies cannot select a tenant or actor.
- Accept records a reviewer-selected claim and marks it accepted while preserving alternatives and evidence. Retrieval reports this only as a reviewer-attributed `QUALIFIED_ANSWER`, never an unqualified factual answer. Reject changes only the target claim to rejected and does not choose another. Defer marks the case under review. Dismiss closes the case administratively but leaves conflicting claims unresolved.
- Supersede is allowed only when every incompatible active alternative has a fully known interval ending at or before the replacement's `valid_from`, and the replacement interval is later. It preserves all original intervals and evidence, marks only those earlier claims superseded, and resolves the case.
- Decisions and their audit events are appended in one transaction. Conflict-row locks serialize concurrent decisions. Matching idempotency retries return the original decision; a conflicting retry returns `409`. Audit-only unresolved/incomparable pairs can be explicitly materialized into a `ConflictCase`; retrieval remains read-only.
- Migration `d72b9f4e61a3` adds conflict-decision idempotency keys, tenant/case-scoped uniqueness, selected-claim membership and selected-claim requirement constraints. Upgrade and downgrade/re-upgrade were verified against PostgreSQL.

Limitations: comparison and reviewer decisions do not establish semantic truth. Distinct scalar types are conservatively incomparable. Resolved and dismissed cases are terminal in v1; reopening/revision is not implemented. Development-only unauthenticated requests use a fixed demo reviewer identity; production requires signed JWT membership.

### Retrieval and deterministic answer policy

- A tenant-scoped retrieval service applies exact/keyword, predicate, and valid-time filters; expands evidence, conflict cases, reconciliation outcomes, and decision history; and reports truncation explicitly.
- A pure deterministic Python policy returns `ANSWER`, `QUALIFIED_ANSWER`, `CLARIFY`, or `ABSTAIN`. It does not call an LLM or access the database.
- Open, under-review, deferred, dismissed, and audit-only incompatible claims remain unresolved. A resolved case is honored only when exactly one decision agrees with the case status, selected claim, reviewer identity, and corresponding audit event.
- Valid accept/supersede decisions can produce only a reviewer-attributed qualified response. Rejections do not select a remaining claim. Missing or inconsistent decision history remains conservative.
- Current and historical valid-time retrieval are supported. Superseded claims are returned only for explicit valid-time queries when both interval boundaries are known. Historical queries resolve one tenant revision, verify snapshot hashes and audit links, and return the selected revision/timestamp plus explicit historical-coverage and truncation metadata. `known_as_of` is a logical pre-commit timestamp; it does not represent exact commit-time visibility.

Limitations: Query retrieval is exposed at `POST /api/v1/memories/query` and compatibility paths. Structured memory ingestion is available at `POST /api/v1/memories/structured`; it requires the caller to supply exact supporting quotes and performs deterministic validation and reconciliation without an LLM. Claim and entity timelines expose versioned records only and do not invent baseline history for legacy records. Lexical evidence checks do not establish semantic entailment or factual truth. Truncated retrieval is explicitly represented and prevents an ordinary answer.

### Background processing

- Episodes enqueue extraction work transactionally in PostgreSQL.
- `backend/scripts/run_worker.py` runs a single-event-at-a-time worker using `FOR UPDATE SKIP LOCKED` leasing.
- Expired leases recover after crashes; transient failures retry with exponential backoff and become durably failed after the attempt limit. Permanent output/evidence/provider failures fail immediately for operator review. Audited operator requeues are capped at two per event.
- Extraction remains idempotent, so a crash after extraction commit but before event acknowledgment is safe to retry.
- `GET /api/v1/ingestions/{id}` reports persisted queued, processing, completed, failed, or legacy received state.

Limitations: automated worker behavior is PostgreSQL integration tested with a
fake extractor. The final closure pass verified provider availability with a
low-content health request but has not yet demonstrated a worker-extracted
factual conflict; see `FINAL_SYSTEM_STATUS.md`. A heartbeat renews leases during
long handlers. The worker provides at-least-once delivery, so handler operations
must remain idempotent.

### User interface

The Next.js frontend provides an API-backed archive overview, ingestion, Ask,
entity index, chronology, evidence inspection, and conflict review. The
production Compose frontend service was added during the final closure pass.
Live authenticated browser acceptance remains outstanding; see
`FINAL_SYSTEM_STATUS.md`.

### Deployment security and operational limits

- The Compose API and database ports bind to loopback. Production deployments still need a TLS-terminating ingress/firewall, external backup and restore procedures, secret rotation, and monitoring.
- Login throttling is not implemented in the API; production ingress should enforce rate limits on `POST /api/v1/auth/login` and connection/request limits. Do not expose the service directly to the public internet without those controls.
- Fresh Compose startup, migrations, and service health were verified using a generated disposable project and volume. This does not verify an operator's external ingress, TLS, backup, monitoring, or existing-database deployment.
- Demo tenant seeding and initial owner creation are explicit operator steps. No default production account is created.

## 7. Architecture decisions

The following decisions are intentional:

1. PostgreSQL remains the source of truth, including job coordination.
2. Preserve original episodes and evidence.
3. Keep conflict decisions explicit and auditable.
4. Use deterministic policies for critical conflict operations.
5. Use LLMs for structured extraction and assistance, not as the sole authority for conflict decisions.
6. Enforce tenant isolation in authentication, application queries and composite database relationships.
7. Keep the initial system as a modular monolith.
8. Use PostgreSQL for the initial outbox worker; no Redis or external queue is required.

### Deferred technologies

Do not introduce these without a measurable reason:

- Redis
- Neo4j
- pgvector or external vector databases
- Kubernetes
- Microservices
- Elaborate authentication infrastructure

## 8. Remaining implementation work

Core backend and frontend functionality is implemented. The December 8
submission closure pass created and authenticated the isolated submission
tenant, populated conflict, sequential, compatible, and unsupported-query
scenarios through the authenticated API, and verified a natural-language
episode through the real Gemini-backed worker path. The factual-conflict pair
used structured ingestion rather than Gemini extraction. Authenticated
demo-tenant checks are complete; browser-console inspection remains pending.

The safe legacy-history cutover mechanism and operator commands exist. The
December 7 database inspection found two active tenant history gates with no
baseline revision; legacy states remain outside exact historical replay.
Cutover requires a maintenance window, a table-owning operator connection, and
explicit per-tenant begin/prepare/backfill/validate/unfreeze steps. Existing
unversioned audit events remain a historical coverage limitation. The 72-case
synthetic policy harness compares append-only and latest-write-wins; the full
96-scenario run additionally verifies tenant isolation, exact-revision replay,
duplicate merge, and retraction. The suite is synthetic and not a comprehensive
external benchmark. Canonical duplicate merge/reversal and structured-memory
ingestion are implemented. Memory list/detail, query/search, evidence inspection,
claim timeline, entity timeline, conflict review, audit listing and ingestion/job
status endpoints exist. Production ingress rate limiting, TLS, monitoring, and
off-host tested backup/restore remain operational requirements.

## 9. Current implementation and validation

Current verified Alembic head is `91b5c7e2a640`. The December 8 revalidation
used the existing Compose database container on host port 5433 and passed
readiness without running migrations against its persistent database. The full
374-test PostgreSQL suite used a generated disposable database and cleaned it
up. Frontend tests (10), ESLint, TypeScript, and production build passed. The
API and frontend returned HTTP 200. A tenant-scoped one-shot worker run
processed only the new submission event; the continuous worker remains
stopped. Global outbox counts afterward are 13 processed and 3 failed, with no
pending or processing events. See `FINAL_SYSTEM_STATUS.md` for current live
scenario evidence and remaining demo-session/browser checks.
